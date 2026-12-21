"""Google Gemini streaming provider using httpx (API key passed via header only)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import weakref
from typing import Any, AsyncIterator, Sequence

import httpx

from ..core.types import Frame
from .base import Message, ProviderError, StreamTiming, iter_sse_data

_GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-4-helium",
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
)
_PRIMARY_READ_TIMEOUT_S = 5.0
# Pooled clients are cached PER EVENT LOOP. httpx connections are bound to the loop that
# opened them; each Windfall task runs in a fresh loop, so a single global client would
# reuse sockets from a closed loop and fail intermittently with "Event loop is closed".
_LOOP_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def _get_shared_gemini_client(timeout_s: float) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _LOOP_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=timeout_s,
            limits=httpx.Limits(max_keepalive_connections=6, max_connections=12, keepalive_expiry=60.0),
        )
        _LOOP_CLIENTS[loop] = client
    return client


async def close_loop_gemini_client() -> None:
    """Close and detach any pooled Gemini client bound to the current event loop."""
    loop = asyncio.get_running_loop()
    client = _LOOP_CLIENTS.pop(loop, None)
    if client is not None and not client.is_closed:
        await client.aclose()


def _supports_zero_thinking_budget(model: str) -> bool:
    low = model.lower()
    return ("lite" not in low) and ("hydrogen" not in low) and (
        low.startswith("gemini-4-") or low.startswith("gemini-3-") or low.startswith("gemini-2.5-flash")
    )
_SUGGESTED_MODEL_RE = re.compile(r"models/([A-Za-z0-9._-]+)")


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
        *,
        include_zero_thinking: bool = False,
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

        gen_cfg: dict[str, Any] = {"maxOutputTokens": int(max_tokens), "temperature": 0.2}
        if include_zero_thinking:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_cfg,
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
        headers = {
            "x-goog-api-key": self._api_key,
            "content-type": "application/json",
        }

        candidates = [self.model]
        for fb in _GEMINI_FALLBACK_MODELS:
            if fb not in candidates:
                candidates.append(fb)

        custom_client = (
            httpx.AsyncClient(timeout=self._timeout_s, transport=self._transport)
            if self._transport is not None
            else None
        )
        client = custom_client or _get_shared_gemini_client(self._timeout_s)
        no_thinking_models: set[str] = set()

        try:
            idx = 0
            while idx < len(candidates):
                active_model = candidates[idx]
                has_next = (idx + 1) < len(candidates)
                use_zero_think = (
                    _supports_zero_thinking_budget(active_model)
                    and active_model not in no_thinking_models
                )
                payload = self._build_payload(
                    messages,
                    images,
                    max_tokens,
                    include_zero_thinking=use_zero_think,
                )
                req_timeout = (
                    httpx.Timeout(self._timeout_s, connect=4.5, read=_PRIMARY_READ_TIMEOUT_S)
                    if has_next
                    else httpx.Timeout(self._timeout_s)
                )
                url = f"{self._base_url}/models/{active_model}:streamGenerateContent?alt=sse"
                yielded_any = False
                try:
                    async with client.stream(
                        "POST",
                        url,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                    ) as resp:
                        self.timing.mark_headers()
                        if resp.status_code >= 400:
                            body = (await resp.aread()).decode("utf-8", errors="replace")[:350]
                            if resp.status_code == 400 and use_zero_think:
                                no_thinking_models.add(active_model)
                                continue
                            if resp.status_code == 404:
                                for m_match in _SUGGESTED_MODEL_RE.findall(body):
                                    if m_match != active_model and m_match not in candidates:
                                        candidates.insert(idx + 1, m_match)
                                has_next = (idx + 1) < len(candidates)
                            if resp.status_code in {404, 429, 503} and has_next:
                                if resp.status_code == 404:
                                    self.model = candidates[idx + 1]
                                    self.name = f"gemini:{self.model}"
                                idx += 1
                                continue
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
                                    if part.get("thought"):
                                        continue
                                    text = part.get("text")
                                    if text:
                                        yielded_any = True
                                        self.timing.mark_token()
                                        yield text
                        break
                except httpx.TimeoutException:
                    if has_next and not yielded_any:
                        idx += 1
                        continue
                    raise
                except RuntimeError as exc:
                    closed_err = "event loop is closed" in str(exc).lower()
                    if closed_err and not yielded_any and custom_client is None:
                        _LOOP_CLIENTS.pop(asyncio.get_running_loop(), None)
                        client = _get_shared_gemini_client(self._timeout_s)
                        continue
                    raise
        except httpx.HTTPError as exc:
            raise ProviderError(f"Gemini transport error: {exc}") from exc
        finally:
            if custom_client is not None:
                await custom_client.aclose()
            self.timing.mark_done()
