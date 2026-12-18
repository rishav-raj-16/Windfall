"""OpenAI Chat Completions streaming provider using httpx."""

from __future__ import annotations

import base64
import json
from typing import Any, AsyncIterator, Sequence

import httpx

from ..core.types import Frame
from .base import Message, ProviderError, StreamTiming, iter_sse_data


def build_openai_messages(
    messages: Sequence[Message],
    images: Sequence[Frame],
) -> list[dict[str, Any]]:
    """Format Windfall messages + JPEG frames for OpenAI Chat Completions."""
    out: list[dict[str, Any]] = []
    last_user_idx = max((i for i, m in enumerate(messages) if m.role == "user"), default=-1)
    for idx, msg in enumerate(messages):
        if idx == last_user_idx and images:
            content: list[dict[str, Any]] = [{"type": "text", "text": msg.content}]
            for frame in images:
                b64 = base64.b64encode(frame.jpeg).decode("ascii")
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    }
                )
            out.append({"role": msg.role, "content": content})
        else:
            out.append({"role": msg.role, "content": msg.content})
    return out


class OpenAIProvider:
    """Streams text deltas from ``/chat/completions`` with ``stream: true``."""

    supports_images = True
    is_scripted = False

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None,
        base_url: str = "https://api.openai.com/v1",
        vendor_name: str = "openai",
        require_api_key: bool = True,
        extra_headers: dict[str, str] | None = None,
        extra_body: dict[str, Any] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 45.0,
    ) -> None:
        if require_api_key and not api_key:
            raise ProviderError(f"{vendor_name} API key is missing")
        self.model = model
        self.name = f"{vendor_name}:{model}"
        self._vendor_name = vendor_name
        self._require_api_key = require_api_key
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._extra_headers = extra_headers or {}
        self._extra_body = dict(extra_body) if extra_body else {}
        self._transport = transport
        self._timeout_s = timeout_s
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 600,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        url = f"{self._base_url}/chat/completions"
        headers: dict[str, str] = {"content-type": "application/json", **self._extra_headers}
        if self._api_key:
            headers["authorization"] = f"Bearer {self._api_key}"

        active_images: Sequence[Frame] = images if self.supports_images else ()
        retried_text_only = False
        active_extra_body: dict[str, Any] = dict(self._extra_body)

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s,
                transport=self._transport,
            ) as client:
                while True:
                    payload: dict[str, Any] = {
                        "model": self.model,
                        "messages": build_openai_messages(messages, active_images),
                        "max_tokens": int(max_tokens),
                        "temperature": 0.2,
                        "stream": True,
                        **active_extra_body,
                    }
                    async with client.stream("POST", url, headers=headers, json=payload) as resp:
                        self.timing.mark_headers()
                        if resp.status_code >= 400:
                            body = (await resp.aread()).decode("utf-8", errors="replace")[:300]
                            low = body.lower()
                            if (
                                not self._require_api_key
                                and active_images
                                and not retried_text_only
                                and resp.status_code == 400
                                and any(
                                    tok in low
                                    for tok in ("image", "vision", "multimodal", "content", "list")
                                )
                            ):
                                self.supports_images = False
                                active_images = ()
                                retried_text_only = True
                                continue
                            if active_extra_body and resp.status_code in {400, 422}:
                                active_extra_body = {}
                                continue
                            raise ProviderError(f"{self._vendor_name} HTTP {resp.status_code}: {body}")
                        async for raw in iter_sse_data(resp):
                            chunk = json.loads(raw)
                            usage = chunk.get("usage") or {}
                            if "prompt_tokens" in usage:
                                self.timing.input_tokens = int(usage["prompt_tokens"])
                            if "completion_tokens" in usage:
                                self.timing.output_tokens = int(usage["completion_tokens"])
                            for choice in chunk.get("choices") or ():
                                delta = choice.get("delta") or {}
                                text = delta.get("content")
                                if text:
                                    self.timing.mark_token()
                                    yield text
                        break
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self._vendor_name} transport error: {exc}") from exc
        finally:
            self.timing.mark_done()
