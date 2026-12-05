"""Session persistence: one JSONL per session in <project>/.ocode/sessions/.
Lines: {"type":"msg", ...message} and {"type":"meta", model, llm, video}; last meta wins."""
import json
from datetime import datetime
from pathlib import Path


class SessionStore:
    def __init__(self, project: Path, api_key: str):
        self.dir = project / ".ocode" / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._key = api_key
        self.path: Path | None = None
        self.saved = 0

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "[redacted]") if self._key else text

    def start_new(self) -> None:
        self.path = self.dir / f"{datetime.now():%Y%m%d-%H%M%S}.jsonl"
        self.saved = 0

    def persist(self, messages: list[dict], model: str, llm: float, video: float) -> None:
        if not messages:
            return
        if self.path is None:
            self.start_new()
        lines = [json.dumps({"type": "msg", **m}, ensure_ascii=False) for m in messages[self.saved:]]
        lines.append(json.dumps({"type": "meta", "model": model, "llm": llm, "video": video}))
        with open(self.path, "a") as f:
            f.write(self._scrub("\n".join(lines)) + "\n")
        self.saved = len(messages)

    def recent(self, limit: int = 10) -> list[tuple[str, str, int]]:
        """(id, first user message snippet, message count), newest first."""
        out = []
        for p in sorted(self.dir.glob("*.jsonl"), reverse=True)[:limit]:
            first, n = "", 0
            for line in p.read_text().splitlines():
                d = json.loads(line)
                if d.get("type") == "msg":
                    n += 1
                    if not first and d.get("role") == "user":
                        first = (d.get("content") or "")[:60]
            out.append((p.stem, first, n))
        return out

    def load(self, session_id: str | None) -> tuple[list[dict], dict] | None:
        """Load a session by id (or the latest if None) and continue appending to it."""
        files = sorted(self.dir.glob("*.jsonl"))
        if session_id:
            files = [p for p in files if p.stem == session_id or p.stem.startswith(session_id)]
        if not files:
            return None
        p = files[-1]
        msgs, meta = [], {}
        for line in p.read_text().splitlines():
            d = json.loads(line)
            t = d.pop("type")
            if t == "msg":
                msgs.append(d)
            else:
                meta = d
        self.path, self.saved = p, len(msgs)
        return msgs, meta
