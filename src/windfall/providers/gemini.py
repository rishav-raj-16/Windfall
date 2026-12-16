"""Google Gemini streaming provider using httpx (API key passed via header only)."""

from __future__ import annotations

import base64
import json
from typing import Any, AsyncIterator, Sequence

import httpx

from ..core.types import Frame
from .base import Message, ProviderError, StreamTiming, iter_sse_data


class GeminiProvider:
    """Streams text deltas from Gemini ``streamGenerateContent?alt=sse``."""

    supports_images = True
    is_scripted = False

    def __init__(
        self,
        model: str,
        *,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 45.0,
    ) -> None:
        if not api_key:
            raise ProviderError("Gemini API key is missing (set GEMINI_API_KEY or GOOGLE_API_KEY)")
        self.model = model
        self.name = f"gemini:{model}"
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout_s = timeout_s
        self.timing = StreamTiming()

    def _build_payload(
        self,
        messages: Sequence[Message],
        images: Sequence[Frame],
        max_tokens: int,
    ) -> dict[str, Any]:
        system_parts = [m.content for m in messages if m.role == "system" and m.content.strip()]
        contents: list[dict[str, Any]] = []
        non_system = [m for m in messages if m.role != "system"]
        for idx, msg in enumerate(non_system):
            role = "model" if msg.role == "assistant" else "user"
            parts: list[dict[str, Any]] = [{"text": msg.content}]
            if idx == len(non_system) - 1 and role == "user":
                for frame in images:
                    parts.append(
                        {
                            "inline_data": {
                                "mime_type": "image/jpeg",
                                "data": base64.b64encode(frame.jpeg).decode("ascii"),
                            }
                        }
                    )
            contents.append({"role": role, "parts": parts})

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"maxOutputTokens": int(max_tokens), "temperature": 0.2},
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        return payload

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 600,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        url = f"{self._base_url}/models/{self.model}:streamGenerateContent?alt=sse"
        headers = {
            "x-goog-api-key": self._api_key,
            "content-type": "application/json",
        }
        payload = self._build_payload(messages, images, max_tokens)

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s,
                transport=self._transport,
            ) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as resp:
                    self.timing.mark_headers()
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="replace")[:300]
                        raise ProviderError(f"Gemini HTTP {resp.status_code}: {body}")
                    async for raw in iter_sse_data(resp):
                        chunk = json.loads(raw)
                        usage = chunk.get("usageMetadata") or {}
                        if "promptTokenCount" in usage:
                            self.timing.input_tokens = int(usage["promptTokenCount"])
                        if "candidatesTokenCount" in usage:
                            self.timing.output_tokens = int(usage["candidatesTokenCount"])
                        for cand in chunk.get("candidates") or ():
                            content = cand.get("content") or {}
                            for part in content.get("parts") or ():
                                text = part.get("text")
                                if text:
                                    self.timing.mark_token()
                                    yield text
        except httpx.HTTPError as exc:
            raise ProviderError(f"Gemini transport error: {exc}") from exc
        finally:
            self.timing.mark_done()
