"""Per-project context that survives new chats, both stored under <project>/.ocode/ (git-ignored):
- Ledger: files that tools produced (videos, audio, subtitles, notes), recorded automatically. No LLM, no cost.
- Memory: short facts and decisions the user approved, one per line in memory.md. A memory file that ocode did not write
  itself (downloaded with the folder, or edited by hand) is not used until you review it.
Both are put in the system prompt so a fresh chat knows what exists and what was decided."""
import hashlib
import json
import re
import time
from pathlib import Path

from .trust import approve, is_approved

MEMORY_CAP = 2000   # characters in memory.md
FACT_MAX = 300      # characters per fact
LEDGER_SHOWN = 15   # newest files listed in the prompt

# Never store anything that looks like a credential (memory is sent to the model every turn).
_SECRET = re.compile(r"sk-[A-Za-z0-9_-]{12,}|github_pat_|ghp_[A-Za-z0-9]{10,}|AIza[0-9A-Za-z_-]{20,}|"
                     r"pass(?:word|wd)|api[ _-]?key|secret key|private key", re.I)

_EXT = r"(?:mp4|mov|mkv|webm|mp3|wav|srt|vtt|md|txt|json)"
# an absolute path (spaces and brackets allowed) that ends in a known extension
_PATH = re.compile(r"(?:(?<=\s)|^|(?<=:))(/[A-Za-z0-9_~.][^\n]*?\." + _EXT + r")(?=[\s,;)\]]|$)")


def _valid_row(d) -> bool:
    return (isinstance(d, dict) and all(isinstance(d.get(k), str) for k in ("ts", "tool", "path"))
            and bool(re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", d["ts"]))
            and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,60}", d["tool"])) and d["path"].isprintable())


class Memory:
    def __init__(self, project: Path):
        self.path = project / ".ocode" / "memory.md"

    def _read(self) -> bytes:
        return self.path.read_bytes() if self.path.exists() else b""

    def _trusted(self, data: bytes) -> bool:
        return not data or is_approved(str(self.path.resolve()), hashlib.sha256(data).hexdigest())

    def _write(self, data: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(data)
        approve(str(self.path.resolve()), hashlib.sha256(data).hexdigest())

    @staticmethod
    def _parse(data: bytes) -> list[str]:
        return [l[2:].strip() for l in data.decode(errors="replace").splitlines() if l.startswith("- ")]

    def blocked(self) -> bool:
        return not self._trusted(self._read())

    def facts(self) -> list[str]:
        """Only approved content is ever returned. Read once, so what is checked is what is used."""
        data = self._read()
        return self._parse(data) if self._trusted(data) else []

    def review(self, confirm) -> bool:
        """Ask about an unapproved memory file. confirm(facts) -> bool. True if memory is usable afterwards."""
        data = self._read()
        if self._trusted(data):
            return True
        if not confirm(self._parse(data)):
            return False
        approve(str(self.path.resolve()), hashlib.sha256(data).hexdigest())
        return True

    def check(self, fact: str) -> str:
        """'' if the fact may be saved, else the reason it may not."""
        if self.blocked():
            return "the memory file has not been approved; run /memory review first"
        if not fact or len(fact) < 3:
            return "empty fact"
        if len(fact) > FACT_MAX or "\n" in fact:
            return f"keep it to one line under {FACT_MAX} characters"
        if _SECRET.search(fact):
            return "looks like a credential; memory is sent to the model every turn, so secrets are never stored"
        if fact.lower() in (f.lower() for f in self.facts()):
            return "already saved"
        used = sum(len(f) + 3 for f in self.facts())
        if used + len(fact) + 3 > MEMORY_CAP:
            return f"memory is full ({used}/{MEMORY_CAP} characters); remove something with /forget first"
        return ""

    def add(self, fact: str) -> None:
        data = self._read()
        if not self._trusted(data):
            return  # never fold unapproved content into an approved file
        if data and not data.endswith(b"\n"):
            data += b"\n"
        self._write(data + f"- {fact.strip()}\n".encode())

    def remove(self, n: int) -> str | None:
        facts = self.facts()
        if not 1 <= n <= len(facts):
            return None
        gone = facts.pop(n - 1)
        self._write("".join(f"- {x}\n" for x in facts).encode())
        return gone

    def prompt_text(self) -> str:
        return "\n".join(f"- {f}" for f in self.facts())


class Ledger:
    def __init__(self, project: Path):
        self.project = project
        self.path = project / ".ocode" / "artifacts.jsonl"

    def record(self, tool: str, result: str) -> list[str]:
        """Remember every existing file named in a tool's result. Returns the paths recorded."""
        found = []
        for m in _PATH.finditer(result):
            p = Path(m.group(1))
            try:
                if p.is_file():
                    found.append(str(p))
            except OSError:
                continue
        if found:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a") as f:
                for p in dict.fromkeys(found):
                    f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M"), "tool": tool.split("__", 1)[-1],
                                        "path": p}) + "\n")
        return found

    def recent(self, n: int = LEDGER_SHOWN) -> list[dict]:
        """Newest first, one row per path, only files that still exist."""
        if not self.path.exists():
            return []
        latest: dict[str, dict] = {}
        for line in self.path.read_text().splitlines():
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if _valid_row(d):
                latest[d["path"]] = d
        rows = [d for d in latest.values() if Path(d["path"]).is_file()]
        return sorted(rows, key=lambda d: d["ts"], reverse=True)[:n]

    def prompt_text(self) -> str:
        out = []
        for d in self.recent():
            p = Path(d["path"])
            try:
                shown = str(p.relative_to(self.project))
            except ValueError:
                shown = str(p)
            out.append(f"- {shown}  ({d['tool']}, {d['ts']}, {p.stat().st_size / 1e6:.1f} MB)")
        return "\n".join(out)
