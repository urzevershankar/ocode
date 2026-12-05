"""Permission tiers, video cost estimation and session budget."""

AUTO_TOOLS = {"list_video_models", "get_video_job", "read_shots", "read_note", "get_output_settings",
              "list_video_jobs", "estimate_podcast_audio", "read_file", "list_files", "grep", "view_image"}  # read-only code tools
EDIT_TOOLS = {"edit_file", "write_file"}  # code changes: diff shown, always asks (even with /allow writes)
PAID_TOOLS = {"generate_video", "podcast_audio"}
PAID_ESTIMATORS = {"podcast_audio": "estimate_podcast_audio"}  # free server tool that prices a call
SMALL_TOOLS = {"web_search"}  # a few cents: auto-run under SMALL_CAP, always counted in the budget
SMALL_CAP = 0.02
VIDEO_DEFAULTS = {"model": "heygen/heygen-video-1", "duration": 10, "resolution": "480p"}


def tier(ns_name: str, overrides: dict | None = None) -> str:
    """'auto' runs silently, 'paid' = cost confirm + budget check, 'edit' = diff + ask, 'write' = ask."""
    short = ns_name.split("__", 1)[-1]
    if overrides and short in overrides:
        return overrides[short]
    if short in AUTO_TOOLS:
        return "auto"
    if short in EDIT_TOOLS:
        return "edit"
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
