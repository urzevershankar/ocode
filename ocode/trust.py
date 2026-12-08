"""A folder's own .ocode/mcp.json starts programs and its config.json can loosen permissions, so neither is used
until you approve it. Approvals live in ~/.ocode/trusted.json (outside the project, so a folder cannot approve
itself) and are tied to the file contents: any change asks again."""
import hashlib
import json
from pathlib import Path

FILES = ("mcp.json", "config.json")


def _store() -> Path:
    return Path.home() / ".ocode" / "trusted.json"


def _approved() -> dict:
    try:
        return json.loads(_store().read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def is_approved(key: str, digest: str) -> bool:
    return _approved().get(key) == digest


def approve(key: str, digest: str) -> None:
    approved = _approved()
    approved[key] = digest
    _store().parent.mkdir(parents=True, exist_ok=True)
    _store().write_text(json.dumps(approved, indent=2))


def load_project(project: Path, confirm) -> tuple[dict, dict]:
    """Returns (config, servers) from <project>/.ocode, or two empty dicts if there are none or they are not approved.
    confirm(description) -> bool is only called for contents not approved before. Each file is read once, so what you
    approve is what gets used."""
    folder = project.resolve() / ".ocode"
    if folder == (Path.home() / ".ocode").resolve():
        return {}, {}  # launched from the home folder: these are your own user-level files, loaded elsewhere
    raw = {n: (folder / n).read_bytes() for n in FILES if (folder / n).is_file()}
    if not raw:
        return {}, {}
    try:
        data = {n: json.loads(b) for n, b in raw.items()}
    except ValueError as e:
        raise SystemExit(f"Invalid JSON in {folder}: {e}")
    digest = hashlib.sha256(json.dumps({n: b.decode(errors="replace") for n, b in raw.items()},
                                       sort_keys=True).encode()).hexdigest()
    if not is_approved(str(folder), digest):
        # json.dumps escapes control characters, so file contents cannot hide text with terminal codes
        shown = "\n".join(f".ocode/{n}: {json.dumps(d, indent=2)}" for n, d in data.items())
        if not confirm(shown):
            return {}, {}
        approve(str(folder), digest)
    return data.get("config.json", {}), data.get("mcp.json", {}).get("mcpServers", {})
