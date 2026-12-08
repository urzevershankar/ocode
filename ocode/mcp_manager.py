"""Sync facade over async MCP clients (stdio and Streamable HTTP). Each server has its own task, so one can fail or
reconnect without touching the others. Requests a server makes of the user (sampling, elicitation) and progress updates
are handed to the main thread, which is waiting inside the call that triggered them."""
import asyncio
import concurrent.futures
import json
import os
import queue
import threading
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

CALL_TIMEOUT = timedelta(seconds=720)  # generate_video can block ~9 min
CONNECT_TIMEOUT = 60
SERVERS_DIR = Path(__file__).resolve().parents[1] / "servers"
BUILTIN_SCRIPTS = {SERVERS_DIR / "media_server.py", SERVERS_DIR / "code_server.py"}
LIST_CHANGED = (types.ToolListChangedNotification, types.ResourceListChangedNotification,
                types.PromptListChangedNotification)


async def _all_pages(list_method, field: str) -> list:
    """Follow nextCursor until the server has no more pages."""
    items, cursor, seen = [], None, set()
    while True:
        page = await (list_method(cursor) if cursor else list_method())
        items.extend(getattr(page, field))
        cursor = page.nextCursor
        if not cursor or cursor in seen:  # a repeated cursor would loop forever
            return items
        seen.add(cursor)


def _name_prompts(found: list) -> dict:
    """prompt name -> (server, prompt); a name offered by several servers becomes server__name for each."""
    names = [pr.name for _, pr in found]
    return {(f"{server}__{pr.name}" if names.count(pr.name) > 1 else pr.name): (server, pr) for server, pr in found}


def _block_text(block) -> str:
    """Text the model should see for one tool result block. Images are handled separately."""
    kind = getattr(block, "type", "")
    if kind == "text":
        return block.text
    if kind == "resource_link":
        return f"[resource link: {block.name} {block.uri}]"
    if kind == "resource":
        res = block.resource
        if getattr(res, "text", None) is not None:
            return f"[resource {res.uri}]\n{res.text}"
        return f"[binary resource {res.uri} ({res.mimeType or 'unknown type'}): ocode cannot show it]"
    if kind == "image":
        return ""
    return f"[{kind or 'unknown'} content ({getattr(block, 'mimeType', 'unknown type')}): ocode cannot show it]"


def _describe(e: BaseException) -> str:
    """The useful error inside anyio's exception groups."""
    while getattr(e, "exceptions", None):
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}"[:300]


def _expand(value):
    """${VAR} in a user-level server entry, so tokens can stay out of the file."""
    if isinstance(value, str):
        return os.path.expandvars(value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    return value


class MCPManager:
    def __init__(self):
        self.sessions: dict[str, ClientSession] = {}
        self.tools: dict[str, tuple[str, object]] = {}  # namespaced name -> (server, tool)
        self.errors: dict[str, str] = {}
        self.resources: list[tuple[str, str, str, str]] = []  # (server, uri, name, description)
        self.prompts: dict[str, tuple[str, object]] = {}      # prompt name -> (server, prompt)
        # set by the client; all three run on the main thread
        self.on_progress = None  # (server, progress, total, message)
        self.on_sampling = None  # (server, params) -> (text, model, stop_reason) or None to refuse
        self.on_elicit = None    # (server, params) -> (action, content or None)
        self._specs: dict = {}
        self._catalog: dict[str, tuple[list, list, list]] = {}  # server -> (tools, resources, prompts)
        self._running: dict[str, tuple[asyncio.Task, asyncio.Event]] = {}
        self._dirty: set[str] = set()
        self._changed = False
        self._ui: queue.Queue = queue.Queue()
        self._waiting = False
        self._log = None
        self._project = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    @staticmethod
    def load_servers(project_servers: dict | None = None) -> dict:
        """~/.ocode/mcp.json, then the project's servers (only passed in once approved; same name overrides).
        ${VAR} is expanded in your own file only: a folder's file must not be able to send your environment anywhere."""
        servers: dict = {}
        user = Path.home() / ".ocode" / "mcp.json"
        if user.exists():
            for name, spec in json.loads(user.read_text()).get("mcpServers", {}).items():
                servers[name] = {**spec, **{k: _expand(spec[k]) for k in ("url", "headers", "env") if k in spec}}
        servers.update(project_servers or {})
        return servers

    def builtin(self, ns_name: str) -> bool:
        """True for tools of ocode's own two servers, the only ones whose tools may run without asking."""
        spec = self._specs.get(ns_name.split("__", 1)[0], {})
        return "url" not in spec and any(Path(a).expanduser().resolve() in BUILTIN_SCRIPTS
                                         for a in spec.get("args", [])[:1])

    def start(self, servers: dict, log_path: Path | None = None, project: Path | None = None):
        self._specs, self._project = servers, project
        self._log = open(log_path or os.devnull, "a")
        for name in servers:
            self._wait(self._connect(name))

    # ---- connections (all on the MCP loop) ----

    async def _connect(self, name: str):
        await self._disconnect(name)
        ready, stop = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(self._serve(name, self._specs[name], ready, stop))
        self._running[name] = (task, stop)
        waiter = asyncio.create_task(ready.wait())
        await asyncio.wait({task, waiter}, timeout=CONNECT_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
        if not ready.is_set():
            self.errors.setdefault(name, f"did not connect within {CONNECT_TIMEOUT}s")
            await self._disconnect(name)

    async def _disconnect(self, name: str):
        task, stop = self._running.pop(name, (None, None))
        if task is None:
            return
        stop.set()
        done, _ = await asyncio.wait({task}, timeout=5)
        if not done:
            task.cancel()
            await asyncio.wait({task}, timeout=5)
        self.sessions.pop(name, None)
        self._catalog.pop(name, None)
        self._rebuild()

    async def _serve(self, name: str, spec: dict, ready: asyncio.Event, stop: asyncio.Event):
        """Owns one connection from open to close (the library requires both in the same task)."""
        self.errors.pop(name, None)
        try:
            if spec.get("url"):
                async with create_mcp_http_client(headers=spec.get("headers")) as http:
                    async with streamable_http_client(spec["url"], http_client=http) as (r, w, _):
                        await self._session(name, r, w, ready, stop, local=False)
            else:
                params = StdioServerParameters(
                    command=spec["command"], args=spec.get("args", []),
                    env={**os.environ, **({"OCODE_PROJECT_DIR": str(self._project)} if self._project else {}),
                         **spec.get("env", {})})
                async with stdio_client(params, errlog=self._log) as (r, w):
                    await self._session(name, r, w, ready, stop, local=True)
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # keep going; report in /mcp
            self.errors[name] = _describe(e)

    async def _session(self, name, read, write, ready, stop, local: bool):
        async def sampling(context, params):
            out = await self._ask_main(self.on_sampling, name, params)
            if out is None:
                return types.ErrorData(code=-1, message="The user declined the sampling request")
            text, model, reason = out
            return types.CreateMessageResult(role="assistant", model=model, stopReason=reason,
                                             content=types.TextContent(type="text", text=text))

        async def elicit(context, params):
            action, content = await self._ask_main(self.on_elicit, name, params) or ("decline", None)
            return types.ElicitResult(action=action, content=content)

        async def roots(context):
            return types.ListRootsResult(roots=[types.Root(uri=self._project.as_uri(), name=self._project.name)])

        async def messages(message):
            if isinstance(message, types.ServerNotification) and isinstance(message.root, LIST_CHANGED):
                self._dirty.add(name)

        async with ClientSession(
                read, write, read_timeout_seconds=CALL_TIMEOUT, message_handler=messages,
                sampling_callback=sampling if self.on_sampling else None,
                elicitation_callback=elicit if self.on_elicit else None,
                list_roots_callback=roots if local and self._project else None) as s:  # remote servers get no local paths
            await s.initialize()
            self.sessions[name] = s
            await self._discover(name)
            ready.set()
            await stop.wait()

    async def _discover(self, name: str):
        s = self.sessions[name]
        tools = await _all_pages(s.list_tools, "tools")
        found = []
        for method, field in ((s.list_resources, "resources"), (s.list_prompts, "prompts")):
            try:  # resources and prompts are optional server capabilities
                found.append(await _all_pages(method, field))
            except Exception:
                found.append([])
        self._catalog[name] = (tools, *found)
        self._rebuild()

    def _rebuild(self):
        cat = [(n, self._catalog[n]) for n in self._specs if n in self._catalog]
        self.tools = {f"{n}__{t.name}": (n, t) for n, (tools, _, _) in cat for t in tools}
        self.resources = [(n, str(r.uri), r.name or str(r.uri), r.description or "")
                          for n, (_, resources, _) in cat for r in resources]
        self.prompts = _name_prompts([(n, p) for n, (_, _, prompts) in cat for p in prompts])
        self._changed = True

    # ---- main thread <-> MCP loop ----

    async def _ask_main(self, handler, *args):
        """Run handler on the main thread and wait for its answer. None if nothing is waiting for a call."""
        if handler is None or not self._waiting:
            return None
        answer: concurrent.futures.Future = concurrent.futures.Future()
        self._ui.put((lambda: handler(*args), answer))
        return await asyncio.wrap_future(answer)

    def _serve_ui(self, timeout: float):
        try:
            job, answer = self._ui.get(timeout=timeout)
        except queue.Empty:
            return
        result = None
        try:
            result = job()
        except Exception:
            pass  # a failed prompt counts as a refusal
        finally:
            if answer is not None:
                answer.set_result(result)

    def _wait(self, coro):
        """Run a coroutine on the MCP loop and wait, answering server requests meanwhile. Ctrl-C re-raises."""
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        self._waiting = True
        try:
            while not fut.done():
                self._serve_ui(0.05)
            return fut.result()
        except KeyboardInterrupt:
            fut.cancel()
            raise
        finally:
            self._waiting = False
            while not self._ui.empty():  # drop leftovers, refusing any question still open
                _, answer = self._ui.get()
                if answer is not None:
                    answer.set_result(None)

    # ---- public calls ----

    def reconnect(self, name: str | None = None) -> list[str]:
        names = [name] if name else list(self._specs)
        for n in names:
            if n in self._specs:
                self._wait(self._connect(n))
        return [n for n in names if n in self._specs]

    def refresh_if_changed(self) -> bool:
        """Re-list servers that said their lists changed. True if tools, resources or prompts may differ."""
        while self._dirty:
            name = self._dirty.pop()
            if name in self.sessions:
                try:
                    self._wait(self._discover(name))
                except Exception as e:
                    self.errors[name] = _describe(e)
        changed, self._changed = self._changed, False
        return changed

    def openai_tools(self) -> list[dict]:
        return [
            {"type": "function", "function": {
                "name": ns,
                "description": (t.description or "")[:1000],
                "parameters": t.inputSchema or {"type": "object", "properties": {}},
            }}
            for ns, (_, t) in self.tools.items()
        ]

    def read_resource(self, uri: str) -> str:
        server = next((s for s, u, _, _ in self.resources if u == uri), None)
        if server is None:
            return f"[error] unknown resource {uri}"
        res = self._wait(self.sessions[server].read_resource(uri))
        return "\n".join(getattr(c, "text", "") for c in res.contents)

    def get_prompt(self, name: str, args: dict) -> str:
        server, prompt = self.prompts[name]
        res = self._wait(self.sessions[server].get_prompt(prompt.name, args))
        return "\n".join(m.content.text for m in res.messages if getattr(m.content, "type", "") == "text")

    def call(self, ns_name: str, args: dict) -> str:
        return self.call_rich(ns_name, args)[0]

    def call_rich(self, ns_name: str, args: dict, cancel: bool = True) -> tuple[str, list[tuple[str, str]]]:
        """Returns (text, images) where images are (mime type, base64 data) pairs from image content blocks.
        cancel: on Ctrl-C also tell the server to stop (off for paid jobs, which should finish and be saved)."""
        server, tool = self.tools[ns_name]
        session = self.sessions[server]
        sent: dict = {}

        async def progress(done, total, message):
            if self.on_progress and self._waiting:
                self._ui.put((lambda: self.on_progress(server, done, total, message), None))

        async def run():
            sent["id"] = session._request_id  # the library has no public way to learn the id it is about to use
            return await session.call_tool(tool.name, args, progress_callback=progress)

        try:
            res = self._wait(run())
        except KeyboardInterrupt:
            if cancel and "id" in sent:
                self._send_cancel(session, sent["id"])
            raise
        except Exception as e:
            return self._failed(server, e), []
        text = "\n".join(s for s in map(_block_text, res.content) if s)
        if not res.content and getattr(res, "structuredContent", None):
            text = json.dumps(res.structuredContent, ensure_ascii=False)
        images = [(c.mimeType, c.data) for c in res.content if getattr(c, "type", "") == "image"]
        return ("[tool error] " if res.isError else "") + text, images

    def _send_cancel(self, session: ClientSession, request_id: int):
        note = types.ClientNotification(types.CancelledNotification(
            params=types.CancelledNotificationParams(requestId=request_id, reason="cancelled by the user")))
        try:
            asyncio.run_coroutine_threadsafe(session.send_notification(note), self._loop).result(timeout=2)
        except Exception:
            pass

    def _failed(self, server: str, error: Exception) -> str:
        """A call raised. If the server is gone, reconnect it, but never repeat the call: it may have had effects."""
        async def alive():
            await asyncio.wait_for(self.sessions[server].send_ping(), 5)

        try:
            self._wait(alive())
            return f"[tool error] {_describe(error)}"
        except Exception:
            self.reconnect(server)
            state = "reconnected" if server in self.sessions else f"could not reconnect ({self.errors.get(server)})"
            return (f"[tool error] the connection to server '{server}' was lost ({_describe(error)}); {state}. "
                    "The call was not repeated: check whether it already took effect before trying again.")

    def close(self):
        for name in list(self._running):
            try:
                self._wait(self._disconnect(name))
            except Exception:
                pass
        if self._log:
            self._log.close()
