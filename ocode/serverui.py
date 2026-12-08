"""What a server may ask of you: a model reply (sampling) or a form to fill in (elicitation). Both are shown first,
both are refused in unattended runs, and sampling counts against the session budget."""
import re

from rich.console import Console

from .keys import GoBack, ask

MAX_SHOWN = 4000
MAX_SAMPLING_TOKENS = 2000


def clean(text) -> str:
    """Server text for the terminal: no control characters, so it cannot hide or rewrite what you are approving."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "?", str(text))


class ServerRequests:
    def __init__(self, console: Console, busy, yn, budget, openrouter, model, price_tag, headless: bool):
        self.console, self.busy, self.yn, self.budget, self.or_ = console, busy, yn, budget, openrouter
        self.model, self.price_tag, self.headless = model, price_tag, headless  # model: callable -> current model id

    def say(self, text: str, style: str | None = None):
        self.console.print(clean(text), markup=False, highlight=False, style=style)

    def _paused(self, fn):
        was_busy = self.busy.active
        self.busy.stop()
        try:
            return fn()
        finally:
            if was_busy:
                self.busy.start(["Waiting for the server"])

    def progress(self, server, done, total, message):
        amount = f"{done / total:.0%}" if total else f"{done:g}"
        self.busy.note(f"{amount} {clean(message or '')[:60]}".strip())

    def sampling(self, server, params):
        """Returns (text, model, stop_reason), or None to refuse."""
        return self._paused(lambda: self._sampling(server, params))

    def _sampling(self, server, params):
        messages = [{"role": "system", "content": params.systemPrompt}] if params.systemPrompt else []
        for m in params.messages:
            blocks = m.content if isinstance(m.content, list) else [m.content]
            if any(getattr(b, "type", "") != "text" for b in blocks):
                self.say(f"refused a request from {server}: only text can be sent to the model for a server", "red")
                return None
            messages.append({"role": m.role, "content": "\n".join(b.text for b in blocks)})
        model, limit = self.model(), min(params.maxTokens, MAX_SAMPLING_TOKENS)
        if self.budget.remaining <= 0:
            self.say(f"refused a request from {server}: session budget exhausted", "red")
            return None
        shown = "\n".join(f"{m['role']}: {m['content']}" for m in messages)
        self.say(f"Server '{server}' asks to use your model. It would send:", "yellow")
        self.say(shown[:MAX_SHOWN] + (f"\n... {len(shown) - MAX_SHOWN} more characters" if len(shown) > MAX_SHOWN else ""))
        if not self.yn(f"  Run on {model} [{self.price_tag(model)[1]}], up to {limit} tokens, billed to you? [y/N] "):
            return None
        # A reasoning model can spend a small limit thinking and return nothing, so ask for reasoning off. Models that
        # cannot turn it off reject that, and are called again without it. The approved token limit stays either way.
        def create(**extra):
            return self.or_.client.chat.completions.create(model=model, messages=messages, max_tokens=limit,
                                                           extra_body={"usage": {"include": True}, **extra})
        try:
            r = create(reasoning={"enabled": False})
        except Exception:
            r = create()
        usage = getattr(r, "usage", None)
        cost = getattr(usage, "cost", None) or (getattr(usage, "model_extra", None) or {}).get("cost") or 0.0
        self.budget.llm += float(cost)
        text = r.choices[0].message.content or ""
        if not text.strip():
            self.say(f"{model} returned no text within {limit} tokens (cost ${float(cost):.4f}); nothing sent to {server}", "red")
            return None
        self.say(f"reply to {server} (cost ${float(cost):.4f}): {text[:400]}", "dim")
        return text, model, "maxTokens" if r.choices[0].finish_reason == "length" else "endTurn"

    def elicit(self, server, params):
        """Returns (action, content)."""
        return self._paused(lambda: self._elicit(server, params))

    def _elicit(self, server, params):
        schema = getattr(params, "requestedSchema", None)
        self.say(f"Server '{server}' asks: {params.message}", "yellow")
        if schema is None or self.headless:
            self.say("declined (" + ("unattended run" if self.headless else "web sign-in requests are not supported") + ")", "dim")
            return "decline", None
        self.say("Your answers go to that server. Never type passwords or API keys here. Esc cancels.", "dim")
        required, answers = set(schema.get("required", [])), {}
        try:
            for name, field in schema.get("properties", {}).items():
                value = self._field(name, field, name in required)
                if value is not None:
                    answers[name] = value
        except (GoBack, KeyboardInterrupt, EOFError):
            return "cancel", None
        if not self.yn(f"  Send these answers to '{server}'? [y/N] "):
            return "decline", None
        return "accept", answers

    def _field(self, name, field, required):
        kind = field.get("type", "string")
        choices = field.get("enum")
        hint = "/".join(map(str, choices)) if choices else {"boolean": "y/n"}.get(kind, kind)
        if field.get("description"):
            self.say(f"  {field['description']}", "dim")
        while True:
            raw = ask(clean(f"  {name} ({hint}){'' if required else ' [optional]'}: ")).strip()
            if not raw:
                if not required:
                    return None
            elif choices:
                match = next((c for c in choices if str(c) == raw), None)
                if match is not None:
                    return match
            elif kind == "boolean":
                if raw.lower() in ("y", "yes", "true", "n", "no", "false"):
                    return raw.lower() in ("y", "yes", "true")
            elif kind in ("integer", "number"):
                try:
                    return int(raw) if kind == "integer" else float(raw)
                except ValueError:
                    pass
            else:
                return raw
            self.say("  not a valid value", "red")
