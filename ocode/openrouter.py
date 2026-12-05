"""OpenRouter access: model catalog, key balance, streaming chat with cost."""
import httpx
from openai import OpenAI

BASE = "https://openrouter.ai/api/v1"


class OpenRouter:
    def __init__(self, api_key: str):
        self._key = api_key
        self.client = OpenAI(base_url=BASE, api_key=api_key)
        self._models: list[dict] | None = None

    def models(self) -> list[dict]:
        if self._models is None:
            r = httpx.get(f"{BASE}/models", timeout=30)
            r.raise_for_status()
            self._models = r.json()["data"]
        return self._models

    def category_models(self, category: str) -> list[dict]:
        """Models in one of OpenRouter's categories (e.g. programming), in OpenRouter's order. Cached."""
        cache = self.__dict__.setdefault("_cats", {})
        if category not in cache:
            try:
                r = httpx.get(f"{BASE}/models", params={"category": category}, timeout=30)
                r.raise_for_status()
                cache[category] = r.json()["data"]
            except Exception:
                cache[category] = []
        return cache[category]

    def model_ids(self) -> set[str]:
        return {m["id"] for m in self.models()}

    def sees_images(self, model_id: str) -> bool:
        m = next((m for m in self.models() if m["id"] == model_id), None)
        return bool(m and "image" in (m.get("architecture", {}).get("input_modalities") or []))

    def video_models(self) -> list[dict]:
        try:
            r = httpx.get(f"{BASE}/videos/models", headers={"Authorization": f"Bearer {self._key}"}, timeout=30)
            r.raise_for_status()
            return r.json().get("data", [])
        except Exception:
            return []

    def key_info(self) -> dict | None:
        try:
            r = httpx.get(f"{BASE}/key", headers={"Authorization": f"Bearer {self._key}"}, timeout=15)
            r.raise_for_status()
            return r.json().get("data")
        except Exception:
            return None

    def stream_chat(self, model: str, messages: list[dict], tools: list[dict] | None = None):
        """Yields ('text', str) chunks, then ('tool_calls', list) if any, then ('usage', cost_usd)."""
        kw = {"tools": tools} if tools else {}
        stream = self.client.chat.completions.create(
            model=model,
            messages=messages,
            stream=True,
            extra_body={"usage": {"include": True}},
            **kw,
        )
        cost = 0.0
        calls: dict[int, dict] = {}
        for chunk in stream:
            if chunk.choices:
                d = chunk.choices[0].delta
                if d.content:
                    yield "text", d.content
                for tc in d.tool_calls or []:
                    c = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    c["id"] = tc.id or c["id"]
                    if tc.function:
                        c["name"] += tc.function.name or ""
                        c["arguments"] += tc.function.arguments or ""
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                c = getattr(usage, "cost", None)
                if c is None and getattr(usage, "model_extra", None):
                    c = usage.model_extra.get("cost")
                cost = float(c or 0.0)
        if calls:
            yield "tool_calls", [calls[i] for i in sorted(calls)]
        yield "usage", cost
