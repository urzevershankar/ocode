"""ocode code server: read-only code tools, confined to the project folder (OCODE_PROJECT_DIR, else cwd)."""
import os
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ROOT = Path(os.environ.get("OCODE_PROJECT_DIR") or os.getcwd()).expanduser().resolve()
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".ocode", ".idea", ".mypy_cache", "dist", "build"}
MAX_FILE = 1_000_000
mcp = FastMCP("code")


def _safe(path: str) -> tuple[Path | None, str]:
    """Resolve inside ROOT only; refuse secrets and key files."""
    p = Path(path).expanduser()
    p = (p if p.is_absolute() else ROOT / p).resolve()
    try:
        rel = p.relative_to(ROOT)
    except ValueError:
        return None, f"Refused: {path} is outside the project folder {ROOT}"
    name = p.name.lower()
    if name == ".env" or name.startswith(".env.") or "secret" in name or name.endswith((".pem", ".key")) \
            or ".git" in rel.parts:
        return None, "Refused: secrets, key files and .git are off limits"
    return p, ""


def _walk():
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS)
        for fn in sorted(fns):
            f = Path(dp) / fn
            if _safe(str(f))[0] is not None:
                yield f


def _is_text(f: Path) -> bool:
    try:
        with open(f, "rb") as fh:
            return b"\0" not in fh.read(2048)
    except OSError:
        return False


@mcp.tool()
def read_file(path: str, offset: int = 1, limit: int = 2000) -> str:
    """Read a text file from the project folder with line numbers. offset = first line (1-based),
    limit = max lines. Always read a file before editing it."""
    p, err = _safe(path)
    if p is None:
        return err
    if not p.is_file():
        return f"Not found: {path}"
    if p.stat().st_size > MAX_FILE or not _is_text(p):
        return "Refused: file is binary or larger than 1 MB"
    lines = p.read_text(errors="replace").splitlines()
    start = max(int(offset), 1) - 1
    chunk = lines[start:start + max(int(limit), 1)]
    out = "\n".join(f"{start + i + 1:>5}\t{l}" for i, l in enumerate(chunk))
    more = f"\n[showing lines {start + 1}-{start + len(chunk)} of {len(lines)}]" if len(chunk) < len(lines) else ""
    return (out or "(empty file)") + more


@mcp.tool()
def list_files(pattern: str = "**/*", max_results: int = 200) -> str:
    """List files in the project folder matching a glob like '**/*.py' or 'src/**/*.ts'.
    Skips .git, virtualenvs, node_modules, caches and secrets."""
    out = []
    for f in _walk():
        rel = f.relative_to(ROOT)
        if rel.match(pattern) or (pattern.startswith("**/") and rel.match(pattern[3:])):
            out.append(str(rel))
            if len(out) >= max_results:
                out.append(f"[stopped at {max_results} results]")
                break
    return "\n".join(out) or "No files match"


@mcp.tool()
def grep(pattern: str, path: str = ".", glob: str | None = None, max_results: int = 100) -> str:
    """Search file contents with a regular expression. path = a file or folder (default: whole project);
    glob optionally limits files, e.g. '*.py'. Returns 'file:line: text'."""
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"Invalid regex: {e}"
    base, err = _safe(path)
    if base is None:
        return err
    files = [base] if base.is_file() else [f for f in _walk() if base in f.parents]
    hits = []
    for f in files:
        if glob and not f.match(glob):
            continue
        if f.stat().st_size > MAX_FILE or not _is_text(f):
            continue
        for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
            if rx.search(line):
                hits.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()[:200]}")
                if len(hits) >= max_results:
                    return "\n".join(hits) + f"\n[stopped at {max_results} results]"
    return "\n".join(hits) or "No matches"


if __name__ == "__main__":
    mcp.run()
