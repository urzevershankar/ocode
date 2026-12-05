"""Context trimming: keep the prompt under a token budget without touching the saved history.
Order of attack: shorten old tool results, then replace the oldest turns with a mechanical digest
(no LLM call, so it costs nothing). Cuts happen only at user-message boundaries so tool-call/result
pairs are never split."""
import json

TOOL_KEEP = 300      # chars of an old tool result kept in step 1
DIGEST_MAX = 2500    # chars for the digest of dropped turns
KEEP_TURNS = 2       # most recent user turns are never touched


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


def build_view(messages: list[dict], budget: int, fixed: int = 0) -> tuple[list[dict], int]:
    """Returns (messages to send, number of earlier user turns condensed)."""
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
    return [{"role": "user", "content": _digest(messages[:drop_to])}] + view[drop_to:], dropped
