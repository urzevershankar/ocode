"""ocode code server: read and edit code, confined to the project folder (OCODE_PROJECT_DIR, else cwd).
Edit tools support dry_run=True so the client can show a diff and ask before anything is written."""
import asyncio
import difflib
import os
import shlex
import signal
import tempfile
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP, Image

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
def view_image(path: str):
    """Look at an image file (png, jpg, webp, gif) in the project folder, such as a character reference or a first
    frame. It is downscaled to at most 1024 px before it is sent. Only works if the chosen model can see images."""
    p, err = _safe(path)
    if p is None:
        return err
    if not p.is_file():
        return f"Not found: {path}"
    if p.suffix.lower() not in IMAGE_EXTS:
        return f"Not an image I can show ({', '.join(sorted(IMAGE_EXTS))} only)"
    if p.stat().st_size > MAX_IMAGE_FILE:
        return "Refused: image is larger than 20 MB"
    try:
        from PIL import Image as PILImage
        with PILImage.open(p) as im:
            im.seek(0)                                   # first frame of a gif
            im.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            import io
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
            return Image(data=buf.getvalue(), format="jpeg")
    except ImportError:
        if p.stat().st_size > 4_000_000:
            return "Refused: image is over 4 MB and Pillow is not installed to shrink it (pip install pillow)"
        return Image(path=str(p))
    except Exception as e:
        return f"Could not read image: {type(e).__name__}: {e}"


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


MAX_DOC_BYTES = 30_000_000
MAX_DOC_CHARS = 30_000


@mcp.tool()
def read_document(path: str, first_page: int = 1, last_page: int = 0) -> str:
    """Read the text of a PDF or Word (.docx) file in the project folder. For PDFs, first_page/last_page (1-based) pick
    a range; last_page=0 means up to 20 pages from first_page. Scanned PDFs without a text layer return nothing.
    Output is capped, so for a long document read it in page ranges and summarise as you go."""
    p, err = _safe(path)
    if p is None:
        return err
    if not p.is_file():
        return f"Not found: {path}"
    if p.stat().st_size > MAX_DOC_BYTES:
        return "Refused: document is larger than 30 MB"
    ext = p.suffix.lower()
    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            rd = PdfReader(str(p))
            if rd.is_encrypted:
                return "Refused: the PDF is password protected"
            n = len(rd.pages)
            a = max(int(first_page), 1)
            b = min(int(last_page) if last_page else a + 19, n)
            if a > n:
                return f"The PDF has only {n} pages"
            parts = [f"--- page {i + 1} ---\n{(rd.pages[i].extract_text() or '').strip()}" for i in range(a - 1, b)]
            head = f"[pages {a}-{b} of {n}]\n"
            if not any((rd.pages[i].extract_text() or "").strip() for i in range(a - 1, b)):
                return head + "No text found. This looks like a scanned PDF (images only); text cannot be extracted without OCR."
        elif ext == ".docx":
            import zipfile
            from xml.etree import ElementTree as ET
            with zipfile.ZipFile(p) as z:
                if "word/document.xml" not in z.namelist():
                    return "Not a valid .docx file"
                if z.getinfo("word/document.xml").file_size > 50_000_000:
                    return "Refused: document body is too large"
                root = ET.fromstring(z.read("word/document.xml"))
            w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            parts = ["".join(t.text or "" for t in para.iter(w + "t")) for para in root.iter(w + "p")]
            head = ""
        else:
            return "Unsupported: read_document handles .pdf and .docx; use read_file for text files"
    except ImportError:
        return "pypdf is not installed for the code server (pip install pypdf)"
    except Exception as e:
        return f"Could not read document: {type(e).__name__}: {e}"
    text = "\n".join(parts)
    cut = f"\n[output cut at {MAX_DOC_CHARS} characters; ask for a later page range]" if len(text) > MAX_DOC_CHARS else ""
    return head + text[:MAX_DOC_CHARS] + cut


MAX_DIFF_LINES = 200
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_IMAGE_FILE = 20_000_000   # source file cap
MAX_IMAGE_SIDE = 1024         # longest side sent to the model: keeps token cost low


def _write_target(path: str) -> tuple[Path | None, str]:
    p, err = _safe(path)
    if p is None:
        return None, err
    if ".ocode" in p.relative_to(ROOT).parts:
        return None, "Refused: .ocode holds ocode's own state"
    if p.is_dir():
        return None, f"Refused: {path} is a folder"
    return p, ""


def _diff(rel: str, old: str, new: str) -> str:
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{rel}", f"b/{rel}", lineterm="", n=3))
    if len(lines) > MAX_DIFF_LINES:
        lines = lines[:MAX_DIFF_LINES] + [f"... diff truncated ({len(lines) - MAX_DIFF_LINES} more lines)"]
    return "\n".join(lines)


def _save(p: Path, text: str) -> None:
    """Atomic write: temp file in the same folder, then replace. Keeps the file mode."""
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".ocode-tmp-")
    try:
        with os.fdopen(fd, "w", newline="") as fh:
            fh.write(text)
        if p.exists():
            os.chmod(tmp, p.stat().st_mode & 0o777)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _read_text(p: Path) -> tuple[str | None, str]:
    if p.stat().st_size > MAX_FILE or not _is_text(p):
        return None, "Refused: file is binary or larger than 1 MB"
    return p.read_bytes().decode("utf-8", errors="replace"), ""


@mcp.tool()
def edit_file(path: str, old_text: str, new_text: str, replace_all: bool = False, dry_run: bool = False) -> str:
    """Replace exact text in an existing file. old_text must match the file exactly (copy it from read_file,
    without the line-number prefix) and be unique unless replace_all is true. Read the file first.
    dry_run=true only returns a diff. The user is shown the diff and must approve before the change is written."""
    p, err = _write_target(path)
    if p is None:
        return err
    if not p.is_file():
        return f"Not found: {path} (use write_file to create a new file)"
    text, err = _read_text(p)
    if text is None:
        return err
    if not old_text:
        return "old_text is empty; to create or replace a whole file use write_file"
    if old_text == new_text:
        return "old_text and new_text are identical; nothing to change"
    n = text.count(old_text)
    if n == 0:
        return "old_text not found. Read the file again and copy the exact text (whitespace matters)."
    if n > 1 and not replace_all:
        return f"old_text matches {n} places. Add more surrounding lines to make it unique, or set replace_all=true."
    new = text.replace(old_text, new_text) if replace_all else text.replace(old_text, new_text, 1)
    rel = str(p.relative_to(ROOT))
    if dry_run:
        return "DIFF:\n" + _diff(rel, text, new)
    _save(p, new)
    return f"Edited {rel} ({n if replace_all else 1} replacement{'s' if replace_all and n != 1 else ''})."


@mcp.tool()
def write_file(path: str, content: str, dry_run: bool = False) -> str:
    """Create a new text file, or replace an existing one completely, inside the project folder.
    Prefer edit_file for changing part of an existing file. dry_run=true only returns a diff.
    The user is shown the diff and must approve before anything is written."""
    p, err = _write_target(path)
    if p is None:
        return err
    if len(content.encode()) > MAX_FILE:
        return "Refused: content larger than 1 MB"
    old = ""
    if p.exists():
        old, err = _read_text(p)
        if old is None:
            return err
    rel = str(p.relative_to(ROOT))
    if dry_run:
        head = "DIFF:\n" + ("" if p.exists() else f"(new file {rel}, {len(content.splitlines())} lines)\n")
        return head + _diff(rel, old, content)
    _save(p, content)
    return f"{'Replaced' if old else 'Wrote'} {rel} ({len(content.splitlines())} lines)."


SHELL_CHARS = set("|&;<>`$(){}*?~\n")
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)
MAX_OUT = 20_000


@mcp.tool()
async def run_command(command: str, timeout: int = 120) -> str:
    """Run ONE command in the project folder and return its exit code and output. No shell: pipes, &&, ;, redirects,
    wildcards and $VARS are not supported, so run one plain command per call (e.g. `python -m pytest -q`, `git status`).
    Safe read-only commands (git status/diff/log, test runners, linters) run at once; anything else asks the user first.
    timeout is in seconds (max 600). Output is capped."""
    if any(ch in SHELL_CHARS for ch in command):
        return "Refused: no shell syntax (pipes, &&, ;, redirects, wildcards, $VARS). Run one plain command per call."
    try:
        argv = shlex.split(command)
    except ValueError as e:
        return f"Refused: cannot parse the command ({e})"
    if not argv:
        return "Refused: empty command"
    if argv[0] in ("sudo", "su", "doas"):
        return "Refused: privileged commands are not allowed"
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}  # never hand API keys to a command
    try:
        # its own process group, so cancelling or timing out also stops whatever the command started
        proc = await asyncio.create_subprocess_exec(*argv, cwd=ROOT, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    start_new_session=True)
    except FileNotFoundError:
        return f"Command not found: {argv[0]}"
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), max(1, min(int(timeout), 600)))
    except asyncio.TimeoutError:
        return f"Timed out after {timeout}s and was stopped."
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    out = stdout.decode(errors="replace") + (("\n[stderr]\n" + stderr.decode(errors="replace")) if stderr else "")
    if len(out) > MAX_OUT:
        out = out[:MAX_OUT // 2] + f"\n... [{len(out) - MAX_OUT} characters cut] ...\n" + out[-MAX_OUT // 2:]
    return f"exit code {proc.returncode}\n{out}".rstrip()


if __name__ == "__main__":
    mcp.run()
