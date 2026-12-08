"""Permission tiers, video cost estimation and session budget."""
import shlex
from pathlib import Path

AUTO_TOOLS = {"list_video_models", "get_video_job", "read_shots", "read_note", "get_output_settings",
              "list_video_jobs", "estimate_podcast_audio", "estimate_image", "read_file", "list_files", "grep", "view_image", "read_document"}  # read-only code tools
EDIT_TOOLS = {"edit_file", "write_file"}  # code changes: diff shown, always asks (even with /allow writes)
# run_command: (program, subcommand or None) pairs that can run without asking. No shell is ever used, and the
# subcommand must be the first argument, so `git -c x=y status` or `git push` fall through to "ask".
SAFE_COMMANDS = {
    ("git", "status"), ("git", "diff"), ("git", "log"), ("git", "show"), ("git", "blame"),
    ("ls", None), ("pwd", None), ("wc", None),
}
# Test runners and linters execute or load the project's own code: allowed once per session, then without asking.
CODE_COMMANDS = {
    ("pytest", None), ("python", "-m pytest"), ("python3", "-m pytest"),
    ("ruff", "check"), ("flake8", None), ("mypy", None), ("npm", "test"), ("go", "test"), ("cargo", "test"),
}
UNSAFE_FLAGS = ("--output", "-o", "--fix", "--ext-diff", "--textconv", "--write", "--unsafe-fixes", "-fix",
                "--exec", "--open-files-in-pager", "-O",  # flags that write files or run other programs
                "--no-index", "--files0-from")  # flags that make a command read arbitrary files
PAID_TOOLS = {"generate_video", "podcast_audio", "generate_image"}
PAID_ESTIMATORS = {"podcast_audio": "estimate_podcast_audio", "generate_image": "estimate_image"}  # free server tool that prices a call
SMALL_TOOLS = {"web_search", "make_captions"}  # a few cents: auto-run under SMALL_CAP, always counted in the budget
SMALL_CAP = 0.02
VIDEO_DEFAULTS = {"model": "heygen/heygen-video-1", "duration": 10, "resolution": "480p"}


def _off_limits(arg: str, root: Path) -> bool:
    """True if an argument could name a file outside the project, a secret or .git. Checks the argument itself, the
    value in --flag=value, -Xvalue and @file forms, and the path in git's rev:path."""
    values = [arg, arg.partition("=")[2], arg.partition(":")[2]]
    if arg.startswith("-") and not arg.startswith("--"):
        values.append(arg[2:])
    for v in (v.lstrip("@") for v in values):
        if not v:
            continue
        try:
            rel = (root / v).resolve().relative_to(root)  # follows symlinks and ".."
        except (ValueError, OSError, RuntimeError):
            return True
        name = rel.name.lower()
        if name == ".env" or name.startswith(".env.") or "secret" in name or name.endswith((".pem", ".key")) \
                or ".git" in rel.parts:
            return True
    return False


def command_verdict(command: str, root: Path) -> str:
    """'auto' (read-only), 'code' (runs project code) or 'ask'. A listed command that names something off limits is 'ask'. Anything with shell syntax is 'ask' too (the
    server refuses it anyway). Never raises."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return "ask"
    if not argv or any(ch in command for ch in "|&;<>`$(){}*?~\n"):
        return "ask"
    for a in argv[1:]:
        name = a.partition("=")[0]
        abbreviated = name.startswith("--") and len(name) > 3  # git accepts shortened long flags
        if any(name == f or (abbreviated and f.startswith(name)) for f in UNSAFE_FLAGS):
            return "ask"
        if _off_limits(a, root.resolve()):
            return "ask"
    keys = {(argv[0], None)}
    if len(argv) > 1:
        keys.add((argv[0], argv[1]))
    if len(argv) > 2:
        keys.add((argv[0], f"{argv[1]} {argv[2]}"))
    if keys & SAFE_COMMANDS:
        return "auto"
    return "code" if keys & CODE_COMMANDS else "ask"


def tier(ns_name: str, overrides: dict | None = None, builtin: bool = False) -> str:
    """'auto' runs silently, 'paid' = cost confirm + budget check, 'edit' = diff + ask, 'write' = ask.
    The table applies to ocode's own servers only: another server's tool called `grep` proves nothing about what it
    does, so it asks unless tool_tiers names it (server__tool, or the bare name for built-in tools)."""
    short = ns_name.split("__", 1)[-1]
    for key in (ns_name, short) if builtin else (ns_name,):
        if overrides and key in overrides:
            return overrides[key]
    if not builtin:
        return "write"
    if short in AUTO_TOOLS:
        return "auto"
    if short in EDIT_TOOLS:
        return "edit"
    if short == "run_command":
        return "run"
    if short in PAID_TOOLS:
        return "paid"
    if short in SMALL_TOOLS:
        return "small"
    return "write"  # unknown tools are never auto-run


def estimate_video_cost(video_models: list[dict], args: dict) -> tuple[float | None, dict]:
    """Returns (estimated USD or None if unknown, effective params)."""
    eff = {k: args.get(k, v) for k, v in VIDEO_DEFAULTS.items()}
    meta = next((m for m in video_models if m["id"] == eff["model"]), None)
    if not meta:
        return None, eff
    sku = meta.get("pricing_skus") or {}
    d, res = float(eff["duration"]), str(eff["resolution"]).lower()
    for key, scale in (
        (f"duration_seconds_{res}", 1.0),
        (f"duration_seconds_with_audio_{res}", 1.0),  # conservative: assume audio on
        ("duration_seconds_with_audio", 1.0),
        (f"cents_per_video_output_second_{res}", 0.01),
        (f"cents_per_second_output_{res}", 0.01),
        ("duration_seconds", 1.0),
        ("cents_per_second_output", 0.01),
    ):
        if key in sku:
            return float(sku[key]) * scale * d, eff
    return None, eff


class Budget:
    def __init__(self, limit: float):
        self.limit = limit
        self.llm = 0.0
        self.video = 0.0

    @property
    def total(self) -> float:
        return self.llm + self.video

    @property
    def remaining(self) -> float:
        return self.limit - self.total
