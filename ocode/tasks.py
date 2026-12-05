"""Task-based model picker: OpenRouter's own category lists (its ranking order), with prices and a
per-task cost estimate. Never selects anything itself; the user picks."""

# key: (label, OpenRouter category or None, typical tokens in/out for one task)
TASKS = {
    "chat": ("Quick chat / web search", None, (8_000, 1_000)),
    "coding": ("Coding", "programming", (40_000, 6_000)),
    "creative": ("Video prompts & creative writing", "roleplay", (12_000, 2_000)),
    "analysis": ("Research & analysis", "technology", (20_000, 3_000)),
}


import re

_CODING = re.compile(
    r"\b(code|coding|bug|bugs|debug|refactor|implement|function|class|method|unit tests?|tests?|lint|compile|"
    r"traceback|stack ?trace|exception|repo|repository|commit|pull request|pr|endpoint|api|script|regex|sql|"
    r"python|javascript|typescript|java|golang|rust|html|css)\b|\.(py|js|ts|tsx|jsx|java|go|rs|c|cpp|h|sh|sql|html|css)\b",
    re.I)


def looks_like_coding(text: str) -> bool:
    """Cheap keyword check (no LLM call). A false positive only costs one Enter to keep the current model."""
    return bool(_CODING.search(text))


def _prices(m: dict) -> tuple[float, float]:
    p = m.get("pricing") or {}
    return float(p.get("prompt") or 0) * 1e6, float(p.get("completion") or 0) * 1e6  # USD per M tokens


def candidates(or_, task: str, priority: str, favorites: list[str], limit: int = 8) -> list[dict]:
    """priority: 'cheapest' or 'best' (OpenRouter's order for the category). Only tool-capable models."""
    _, category, (tin, tout) = TASKS[task]
    if category:
        pool = or_.category_models(category)
    else:
        by_id = {m["id"]: m for m in or_.models()}
        pool = [by_id[f] for f in favorites if f in by_id]
    rows = []
    for rank, m in enumerate(pool, 1):
        if "tools" not in (m.get("supported_parameters") or []):
            continue
        pin, pout = _prices(m)
        rows.append({"id": m["id"], "rank": rank if category else None, "in": pin, "out": pout,
                     "cost": (pin * tin + pout * tout) / 1e6, "ctx": m.get("context_length") or 0,
                     "free": m["id"].endswith(":free") or (pin == 0 and pout == 0)})
    if priority == "cheapest":
        rows.sort(key=lambda r: (r["cost"], r["rank"] or 0))
    return rows[:limit]


def describe(r: dict, task: str) -> str:
    tin, tout = TASKS[task][2]
    price = "FREE" if r["free"] else f"in ${r['in']:.2f} / out ${r['out']:.2f} per M  ~${r['cost']:.4f}/task"
    rank = f"#{r['rank']:<2} " if r["rank"] else ""
    ctx = f"{r['ctx'] // 1000}k ctx" if r["ctx"] < 1_000_000 else "1M ctx"
    return f"{rank}{r['id']}   {price}   {ctx}"
