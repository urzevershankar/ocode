"""Config + secret loading. The key is read from an external file and never stored/printed."""
import json
import os
from pathlib import Path

DEFAULT_SECRETS = Path.home() / ".ocode" / "secrets"
DEFAULTS = {
    "secrets_file": str(DEFAULT_SECRETS),
    "default_model": "qwen/qwen3.7-flash",
    "budget_usd": 5.0,
    "max_steps": 25,  # model calls per message; the budget is checked before each one
    "favorite_models": [
        "qwen/qwen3.7-flash",
        "google/gemini-2.5-flash-lite",
        "google/gemma-4-31b-it:free",
        "google/gemma-4-26b-a4b-it:free",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
    ],
}


def load_config(project_cfg: dict | None = None) -> dict:
    """Defaults, then ~/.ocode/config.json, then the project's config (only passed in once approved, see trust.py)."""
    cfg = dict(DEFAULTS)
    user = Path.home() / ".ocode" / "config.json"
    if user.exists():
        cfg.update(json.loads(user.read_text()))
    cfg.update(project_cfg or {})
    return cfg


def load_api_key(secrets_file: str) -> str:
    """Read OPENROUTER_API_KEY only (never the admin key)."""
    if os.environ.get("OPENROUTER_API_KEY"):
        return os.environ["OPENROUTER_API_KEY"]
    path = Path(secrets_file).expanduser()
    if not path.exists():
        raise SystemExit(f"No API key: set OPENROUTER_API_KEY, or create {path} containing OPENROUTER_API_KEY=... (see HOW_TO_RUN_LOCALLY.md)")
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("OPENROUTER_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit(f"OPENROUTER_API_KEY not found in {path}")
