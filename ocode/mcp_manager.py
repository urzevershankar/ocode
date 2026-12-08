"""Sync facade over async MCP stdio clients. One long-lived task owns all sessions."""
import asyncio
import json
import os
import threading
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CALL_TIMEOUT = timedelta(seconds=720)  # generate_video can block ~9 min


class MCPManager:
    def __init__(self):
        self.sessions: dict[str, ClientSession] = {}
        self.tools: dict[str, tuple[str, object]] = {}  # namespaced name -> (server, tool)
        self.errors: dict[str, str] = {}
        self.resources: list[tuple[str, str, str, str]] = []  # (server, uri, name, description)
        self.prompts: dict[str, tuple[str, object]] = {}      # prompt name -> (server, prompt)
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None

    @staticmethod
    def load_servers(project_servers: dict | None = None) -> dict:
        """~/.ocode/mcp.json, then the project's servers (only passed in once approved; same name overrides)."""
        servers: dict = {}
        user = Path.home() / ".ocode" / "mcp.json"
        if user.exists():
            servers.update(json.loads(user.read_text()).get("mcpServers", {}))
        servers.update(project_servers or {})
        return servers

    def start(self, servers: dict, log_path: Path | None = None, project: Path | None = None):
        self._log_path = log_path
        self._project = project
        asyncio.run_coroutine_threadsafe(self._main(servers), self._loop)
        self._ready.wait(timeout=60)

    async def _main(self, servers: dict):
        self._stop = asyncio.Event()
        async with AsyncExitStack() as stack:
            errlog = stack.enter_context(open(self._log_path or os.devnull, "a"))
            for name, spec in servers.items():
                try:
                    params = StdioServerParameters(
                        command=spec["command"],
                        args=spec.get("args", []),
                        env={**os.environ, **({"OCODE_PROJECT_DIR": str(self._project)} if self._project else {}),
                             **spec.get("env", {})},
                    )
                    r, w = await stack.enter_async_context(stdio_client(params, errlog=errlog))
                    s = await stack.enter_async_context(ClientSession(r, w, read_timeout_seconds=CALL_TIMEOUT))
                    await s.initialize()
                    self.sessions[name] = s
                    for t in (await s.list_tools()).tools:
                        self.tools[f"{name}__{t.name}"] = (name, t)
                    try:  # resources/prompts are optional server capabilities
                        for r in (await s.list_resources()).resources:
                            self.resources.append((name, str(r.uri), r.name or str(r.uri), r.description or ""))
                    except Exception:
                        pass
                    try:
                        for pr in (await s.list_prompts()).prompts:
                            self.prompts[pr.name] = (name, pr)
                    except Exception:
                        pass
                except Exception as e:  # keep going; report in /mcp
                    self.errors[name] = f"{type(e).__name__}: {e}"
            self._ready.set()
            await self._stop.wait()

    def openai_tools(self) -> list[dict]:
        return [
            {"type": "function", "function": {
                "name": ns,
                "description": (t.description or "")[:1000],
                "parameters": t.inputSchema or {"type": "object", "properties": {}},
            }}
            for ns, (_, t) in self.tools.items()
        ]

    def _wait(self, coro):
        """Run a coroutine on the MCP loop and wait; Ctrl-C cancels our side and re-raises.
        (A server-side tool already running is not stopped by this.)"""
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result()
        except KeyboardInterrupt:
            fut.cancel()
            raise

    def read_resource(self, uri: str) -> str:
        server = next((s for s, u, _, _ in self.resources if u == uri), None)
        if server is None:
            return f"[error] unknown resource {uri}"
        res = self._wait(self.sessions[server].read_resource(uri))
        return "\n".join(getattr(c, "text", "") for c in res.contents)

    def get_prompt(self, name: str, args: dict) -> str:
        server, _ = self.prompts[name]
        res = self._wait(self.sessions[server].get_prompt(name, args))
        return "\n".join(m.content.text for m in res.messages if getattr(m.content, "type", "") == "text")

    def call(self, ns_name: str, args: dict) -> str:
        return self.call_rich(ns_name, args)[0]

    def call_rich(self, ns_name: str, args: dict) -> tuple[str, list[tuple[str, str]]]:
        """Returns (text, images) where images are (mime type, base64 data) pairs from image content blocks."""
        server, tool = self.tools[ns_name]
        res = self._wait(self.sessions[server].call_tool(tool.name, args))
        text = "\n".join(c.text for c in res.content if getattr(c, "type", "") == "text")
        images = [(c.mimeType, c.data) for c in res.content if getattr(c, "type", "") == "image"]
        return ("[tool error] " if res.isError else "") + text, images

    def close(self):
        if self._stop:
            self._loop.call_soon_threadsafe(self._stop.set)
