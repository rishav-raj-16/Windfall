"""Async live model discovery and endpoint health probing for cloud and local AI APIs."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import httpx

from ..core.config import DEFAULT_BASE_URLS, WindfallConfig, check_base_url
from ..core.redact import redact

# Fallback suggestions used ONLY when an API does not expose a /models listing endpoint
_FALLBACK_ONLY_MODELS: dict[str, list[str]] = {
    "anthropic": [
        "claude-sonnet-4-20250514",
        "claude-3-7-sonnet-latest",
        "claude-3-5-haiku-latest",
    ],
}

_NON_CHAT_MODEL_TOKENS: tuple[str, ...] = (
    "embed",
    "rerank",
    "moderation",
    "tts",
    "transcribe",
    "whisper",
    "dall-e",
    "imagen",
    "veo",
    "aqa",
)


def _is_usable_chat_model(model_id: str) -> bool:
    low = model_id.strip().lower()
    if not low:
        return False
    return not any(tok in low for tok in _NON_CHAT_MODEL_TOKENS)


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of probing a provider's live model listing endpoint."""

    ok: bool
    vendor: str
    base_url: str
    models: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    error: str | None = None


async def probe_provider_endpoint(
    vendor: str,
    config: WindfallConfig,
    *,
    api_key_override: str | None = None,
    base_url_override: str | None = None,
    allow_lan_http: bool | None = None,
    timeout_s: float = 8.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ProbeResult:
    """Query ``vendor``'s live ``/models`` API and return all discovered chat/vision model IDs."""
    norm = vendor.strip().lower()
    if norm == "fake":
        return ProbeResult(ok=False, vendor="fake", base_url="", error="No live provider selected")

    lan_flag = config.allow_lan_http if allow_lan_http is None else allow_lan_http
    raw_url = (
        base_url_override.strip()
        if base_url_override and base_url_override.strip()
        else (config.base_urls.get(norm) or DEFAULT_BASE_URLS.get(norm, ""))
    )
    try:
        base_url = check_base_url(norm, raw_url, allow_lan_http=lan_flag)
    except ValueError as exc:
        return ProbeResult(ok=False, vendor=norm, base_url=raw_url, error=str(exc))

    override = api_key_override.strip() if api_key_override and api_key_override.strip() else None
    key = override or config.api_key(norm)
    t0 = time.perf_counter()

    headers: dict[str, str] = {}
    url = f"{base_url}/models"

    if norm == "gemini":
        if not key:
            return ProbeResult(
                ok=False,
                vendor=norm,
                base_url=base_url,
                models=[],
                error="Enter and save your Gemini API key first to load models.",
            )
        headers["x-goog-api-key"] = key
        url = f"{base_url}/models?pageSize=200"
    elif norm == "anthropic":
        if not key:
            return ProbeResult(
                ok=False,
                vendor=norm,
                base_url=base_url,
                models=[],
                error="Enter and save your Anthropic API key first to load models.",
            )
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
    elif key:
        headers["authorization"] = f"Bearer {key}"
    elif norm in {"openai", "openrouter", "nvidia"}:
        return ProbeResult(
            ok=False,
            vendor=norm,
            base_url=base_url,
            models=[],
            error=f"Enter and save your {norm.upper()} API key first to load available models.",
        )

    try:
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
            resp = await client.get(url, headers=headers)
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if resp.status_code >= 400:
            if norm == "anthropic" and resp.status_code == 404:
                return ProbeResult(
                    ok=True,
                    vendor=norm,
                    base_url=base_url,
                    models=list(_FALLBACK_ONLY_MODELS["anthropic"]),
                    latency_ms=ms,
                )
            return ProbeResult(
                ok=False,
                vendor=norm,
                base_url=base_url,
                models=[],
                latency_ms=ms,
                error=f"HTTP {resp.status_code} from {base_url}",
            )

        payload = resp.json()
        models: list[str] = []
        seen: set[str] = set()

        if norm == "gemini":
            for item in payload.get("models", []):
                methods = item.get("supportedGenerationMethods") or []
                if methods and "generateContent" not in methods:
                    continue
                name = str(item.get("name", "")).removeprefix("models/").strip()
                if name and "gemini" in name.lower() and _is_usable_chat_model(name) and name not in seen:
                    seen.add(name)
                    models.append(name)
        else:
            raw_items = payload.get("data")
            if not isinstance(raw_items, list):
                raw_items = payload.get("models") if isinstance(payload.get("models"), list) else []
            for item in raw_items:
                mid = str((item.get("id") if isinstance(item, dict) else item) or "").strip()
                if mid and _is_usable_chat_model(mid) and mid not in seen:
                    seen.add(mid)
                    models.append(mid)

        if not models and norm in _FALLBACK_ONLY_MODELS:
            models = list(_FALLBACK_ONLY_MODELS[norm])

        return ProbeResult(ok=True, vendor=norm, base_url=base_url, models=models, latency_ms=ms)
    except Exception as exc:
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return ProbeResult(
            ok=False,
            vendor=norm,
            base_url=base_url,
            models=[],
            latency_ms=ms,
            error=redact(str(exc)),
        )


async def auto_detect_best_provider(
    config: WindfallConfig,
    *,
    timeout_s: float = 1.5,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str] | None:
    """Return ``(provider_spec, friendly_label)`` by probing configured cloud keys or local servers."""
    cloud_order = (
        ("gemini", "gemini-4-helium"),
        ("nvidia", ""),
        ("openai", "gpt-4.1-mini"),
        ("anthropic", "claude-sonnet-4-20250514"),
        ("openrouter", ""),
    )
    for vendor, preferred in cloud_order:
        if config.api_key(vendor):
            res = await probe_provider_endpoint(vendor, config, timeout_s=timeout_s, transport=transport)
            if res.ok and res.models:
                chosen = preferred if (preferred and preferred in res.models) else res.models[0]
                return (f"{vendor}:{chosen}", f"{vendor.title()} · {chosen}")
            if preferred:
                return (f"{vendor}:{preferred}", f"{vendor.title()} · {preferred}")

    lm_task = probe_provider_endpoint("lmstudio", config, timeout_s=timeout_s, transport=transport)
    ol_task = probe_provider_endpoint("ollama", config, timeout_s=timeout_s, transport=transport)
    lm_res, ol_res = await asyncio.gather(lm_task, ol_task)

    if lm_res.ok and lm_res.models:
        m = lm_res.models[0]
        return (f"lmstudio:{m}", f"LM Studio · {m}")
    if ol_res.ok and ol_res.models:
        m = ol_res.models[0]
        return (f"ollama:{m}", f"Ollama · {m}")
    return None
