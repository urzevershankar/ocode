"""Free-to-free model fallback. Never falls back to a paid model."""


def _retryable(e: Exception) -> bool:
    code = getattr(e, "status_code", None)
    return code in (400, 404, 408, 429) or (isinstance(code, int) and code >= 500) \
        or type(e).__name__ in ("APIConnectionError", "APITimeoutError")


def free_candidates(or_, model: str, favorites: list[str], need_tools: bool, is_free) -> list[str]:
    """The selected model first; if it is free, then other free favorites (with tool support if needed)."""
    out = [model]
    if not is_free(model):
        return out
    by_id = {m["id"]: m for m in or_.models()}
    for m in favorites:
        meta = by_id.get(m)
        if m == model or not meta or not is_free(m):
            continue
        if need_tools and "tools" not in (meta.get("supported_parameters") or []):
            continue
        out.append(m)
    return out


def stream_with_fallback(or_, candidates: list[str], messages: list[dict], tools, on_switch):
    """Yields (kind, value, model_used). Tries candidates in order while nothing has streamed yet.
    on_switch(failed, next, error) is called before each retry."""
    last = None
    for i, m in enumerate(candidates):
        started = False
        try:
            for kind, val in or_.stream_chat(m, messages, tools):
                started = True
                yield kind, val, m
            return
        except Exception as e:
            last = e
            if started or i == len(candidates) - 1 or not _retryable(e):
                raise
            on_switch(m, candidates[i + 1], e)
    if last:
        raise last
