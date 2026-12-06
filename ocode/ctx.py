"""Context trimming: keep the prompt under a token budget without touching the saved history.
Order of attack: shorten old tool results, then replace the oldest turns with a digest. The digest is written
by the chat model when a summarizer is given (a fraction of a cent, cached per set of dropped turns), and is the
free mechanical digest when it is not or when the model call fails. Cuts happen only at user-message boundaries so tool-call/result
pairs are never split."""
import hashlib
import json

TOOL_KEEP = 300      # chars of an old tool result kept in step 1
DIGEST_MAX = 2500    # chars for the digest of dropped turns
KEEP_TURNS = 2       # most recent user turns are never touched


RAW_PER_MSG = 700    # chars of each old message shown to the summarizer
RAW_MAX = 14000      # chars sent to the summarizer in total (the newest part wins)
_SUMMARY_CACHE: dict[str, str] = {}
SUMMARY_HEADER = ("[Earlier conversation, summarised to save context. File paths, job ids and decisions are kept; "
                  "ask the user or use read_note if you need more.]\n")

IMAGE_TOKENS = 1500  # flat estimate per attached image (the base64 text would wildly overcount)


def _msg_chars(m: dict) -> int:
    c = m.get("content")
    if isinstance(c, list):
        text = sum(len(json.dumps(p, ensure_ascii=False)) for p in c if p.get("type") != "image_url")
        return text + IMAGE_TOKENS * 4 * sum(1 for p in c if p.get("type") == "image_url")
    return len(json.dumps(m, ensure_ascii=False))


def est_tokens(msgs: list[dict]) -> int:
    return sum(_msg_chars(m) for m in msgs) // 4


def strip_images(msgs: list[dict]) -> None:
    """Replace attached images with a short text note, in place. Saved history and later turns stay small and text-only."""
    for m in msgs:
        if isinstance(m.get("content"), list):
            notes = [p.get("text", "") for p in m["content"] if p.get("type") == "text"]
            m["content"] = " ".join(notes) + " [image was shown earlier in this chat; call view_image again to look again]"


def _turn_starts(msgs: list[dict]) -> list[int]:
    return [i for i, m in enumerate(msgs) if m.get("role") == "user" and not isinstance(m.get("content"), list)]


def _digest(msgs: list[dict]) -> str:
    names = {c["id"]: c["function"]["name"].split("__", 1)[-1]
             for m in msgs for c in m.get("tool_calls", [])}
    lines = []
    for m in msgs:
        r, c = m.get("role"), (m.get("content") if isinstance(m.get("content"), str) else "[image]" ).replace("\n", " ")
        if r == "user" and not c.startswith("[Earlier"):
            lines.append(f"- user: {c[:150]}")
        elif r == "assistant" and c:
            lines.append(f"  assistant: {c[:100]}")
        elif r == "tool":
            lines.append(f"  {names.get(m.get('tool_call_id'), 'tool')} -> {c[:140]}")
        elif r == "user":
            lines.append(c[:DIGEST_MAX])  # an earlier digest, carried forward
    text = "\n".join(lines)
    if len(text) > DIGEST_MAX:
        text = "...\n" + text[-DIGEST_MAX:]
    return "[Earlier conversation condensed to save context. Facts such as file paths and job ids are kept; ask the user or use read_note if you need more.]\n" + text


def transcript(msgs: list[dict]) -> str:
    """Plain text of old messages for a summarizer: each message cut short, the newest part kept if too long."""
    names = {c["id"]: c["function"]["name"].split("__", 1)[-1] for m in msgs for c in m.get("tool_calls", [])}
    lines = []
    for m in msgs:
        c = m.get("content")
        c = (c if isinstance(c, str) else "[image]" if c else "").replace("\n", " ")
        r = m.get("role")
        label = f"tool {names.get(m.get('tool_call_id'), '?')} result" if r == "tool" else r
        if c:
            lines.append(f"{label}: {c[:RAW_PER_MSG]}")
        for tc in m.get("tool_calls", []):
            lines.append(f"assistant called {tc['function']['name'].split('__', 1)[-1]} {tc['function']['arguments'][:200]}")
    text = "\n".join(lines)
    return text[-RAW_MAX:]


def _summary(msgs: list[dict], summarizer) -> str | None:
    raw = transcript(msgs)
    key = hashlib.sha1(raw.encode()).hexdigest()
    if key not in _SUMMARY_CACHE:
        out = summarizer(raw)
        if not out:
            return None
        _SUMMARY_CACHE[key] = out.strip()[:DIGEST_MAX]
    return SUMMARY_HEADER + _SUMMARY_CACHE[key]


def build_view(messages: list[dict], budget: int, fixed: int = 0, summarizer=None) -> tuple[list[dict], int]:
    """Returns (messages to send, number of earlier user turns condensed).
    summarizer: optional callable(text) -> summary or None; None/failure falls back to the mechanical digest."""
    if est_tokens(messages) + fixed <= budget:
        return messages, 0
    starts = _turn_starts(messages)
    cut = starts[-KEEP_TURNS] if len(starts) > KEEP_TURNS else 0
    view = []
    for i, m in enumerate(messages):
        if i < cut and m.get("role") == "tool" and len(m.get("content") or "") > TOOL_KEEP:
            m = {**m, "content": m["content"][:TOOL_KEEP] + " …[trimmed]"}
        view.append(m)
    if est_tokens(view) + fixed <= budget or cut == 0:
        return view, 0
    # drop the fewest oldest turns that make it fit; the recent KEEP_TURNS turns always stay
    placeholder = {"role": "user", "content": "x" * DIGEST_MAX}
    drop_to = cut
    for st in starts:
        if 0 < st <= cut and est_tokens([placeholder] + view[st:]) + fixed <= budget:
            drop_to = st
            break
    dropped = sum(1 for st in starts if st < drop_to)
    digest = (_summary(messages[:drop_to], summarizer) if summarizer else None) or _digest(messages[:drop_to])
    return [{"role": "user", "content": digest}] + view[drop_to:], dropped
