"""Anthropic Messages streaming provider using httpx."""

from __future__ import annotations

import base64
import json
from typing import Any, AsyncIterator, Sequence

import httpx

from ..core.types import Frame
from .base import Message, ProviderError, StreamTiming, iter_sse_data


class AnthropicProvider:
    """Streams text deltas from Anthropic ``/messages`` SSE endpoint."""

    supports_images = True
    is_scripted = False

    def __init__(
        self,
        model: str,
        *,
        api_key: str,
        base_url: str = "https://api.anthropic.com/v1",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 45.0,
    ) -> None:
        if not api_key:
            raise ProviderError("Anthropic API key is missing (set ANTHROPIC_API_KEY)")
        self.model = model
        self.name = f"anthropic:{model}"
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
        system_text = "\n\n".join(m.content for m in messages if m.role == "system" and m.content.strip())
        conv: list[dict[str, Any]] = []
        non_system = [m for m in messages if m.role != "system"]
        for idx, msg in enumerate(non_system):
            if idx == len(non_system) - 1 and msg.role == "user" and images:
                blocks: list[dict[str, Any]] = []
                for frame in images:
                    blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": base64.b64encode(frame.jpeg).decode("ascii"),
                            },
                        }
                    )
                blocks.append({"type": "text", "text": msg.content})
                conv.append({"role": msg.role, "content": blocks})
            else:
                conv.append({"role": msg.role, "content": msg.content})

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": conv,
            "max_tokens": int(max_tokens),
            "temperature": 0.2,
            "stream": True,
        }
        if system_text:
            payload["system"] = system_text
        return payload

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 600,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        url = f"{self._base_url}/messages"
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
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
                        raise ProviderError(f"Anthropic HTTP {resp.status_code}: {body}")
                    async for raw in iter_sse_data(resp):
                        chunk = json.loads(raw)
                        ev_type = chunk.get("type")
                        if ev_type == "content_block_delta":
                            delta = chunk.get("delta") or {}
                            if delta.get("type") == "text_delta":
                                text = delta.get("text")
                                if text:
                                    self.timing.mark_token()
                                    yield text
                        elif ev_type == "message_delta":
                            usage = chunk.get("usage") or {}
                            if "output_tokens" in usage:
                                self.timing.output_tokens = int(usage["output_tokens"])
        except httpx.HTTPError as exc:
            raise ProviderError(f"Anthropic transport error: {exc}") from exc
        finally:
            self.timing.mark_done()
