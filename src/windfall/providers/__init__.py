"""Provider factory mapping ``vendor:model`` specs to streaming adapters."""

from __future__ import annotations

import httpx

from ..core.config import WindfallConfig, split_spec
from .anthropic import AnthropicProvider
from .base import Message, Provider, ProviderError, StreamTiming
from .fake import FakeProvider
from .gemini import GeminiProvider
from .openai_api import OpenAIProvider
from .openai_compat import LOCAL_OPENAI_VENDORS, OpenAICompatProvider

_VENDOR_ALIASES: dict[str, str] = {
    "google": "gemini",
    "claude": "anthropic",
}


def get_provider(
    spec: str,
    config: WindfallConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Provider:
    """Resolve a ``vendor:model`` string into a configured streaming Provider."""
    if not spec or not spec.strip():
        raise ProviderError(
            "No AI provider configured yet. Connect your Gemini API key (or local model) in Settings."
        )
    raw_vendor, model = split_spec(spec)
    vendor = _VENDOR_ALIASES.get(raw_vendor, raw_vendor)

    if vendor == "fake":
        return FakeProvider(model or "demo")

    if not model:
        raise ProviderError(
            f"Provider spec {spec!r} must include a model name (e.g. 'gemini:gemini-2.5-flash')"
        )

    if vendor == "gemini":
        return GeminiProvider(
            model,
            api_key=config.api_key("gemini") or "",
            base_url=config.base_url("gemini"),
            transport=transport,
        )

    if vendor == "openai":
        return OpenAIProvider(
            model,
            api_key=config.api_key("openai"),
            base_url=config.base_url("openai"),
            transport=transport,
        )

    if vendor == "anthropic":
        return AnthropicProvider(
            model,
            api_key=config.api_key("anthropic") or "",
            base_url=config.base_url("anthropic"),
            transport=transport,
        )

    if vendor in {"openrouter", "nvidia"} or vendor in LOCAL_OPENAI_VENDORS:
        return OpenAICompatProvider(
            vendor,
            model,
            api_key=config.api_key(vendor),
            base_url=config.base_url(vendor),
            transport=transport,
        )

    raise ProviderError(f"Unknown provider vendor {vendor!r} in spec {spec!r}")


__all__ = [
    "AnthropicProvider",
    "FakeProvider",
    "GeminiProvider",
    "Message",
    "OpenAICompatProvider",
    "OpenAIProvider",
    "Provider",
    "ProviderError",
    "StreamTiming",
    "get_provider",
]
