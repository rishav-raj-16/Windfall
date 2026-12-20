"""Async model discovery and endpoint health probing for local and cloud providers."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import httpx

from ..core.config import DEFAULT_BASE_URLS, WindfallConfig, check_base_url
from ..core.redact import redact

_CURATED_DEFAULTS: dict[str, list[str]] = {
    "gemini": [
        "gemini-4-helium",
        "gemini-3-flash-preview",
        "gemini-3.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-4-hydrogen",
    ],
    "nvidia": [
        "meta/llama-3.2-90b-vision-instruct",
        "meta/llama-3.2-11b-vision-instruct",
        "nvidia/llama-3.1-nemotron-ultra-253b-v1",
    ],
    "openai": ["gpt-4.1-mini", "gpt-4.1", "gpt-4o"],
    "anthropic": [
        "claude-sonnet-4-20250514",
        "claude-3-7-sonnet-latest",
        "claude-3-5-haiku-latest",
    ],
    "openrouter": [
        "google/gemini-2.5-flash",
        "anthropic/claude-3.7-sonnet",
        "qwen/qwen-2.5-vl-72b-instruct",
    ],
}


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of probing a provider's model listing / health endpoint."""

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
    base_url_override: str | None = None,
    allow_lan_http: bool | None = None,
    timeout_s: float = 6.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ProbeResult:
    """Probe ``vendor`` and return discovered model IDs plus round-trip latency."""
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

    key = config.api_key(norm)
    t0 = time.perf_counter()

    if norm == "anthropic":
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if not key:
            return ProbeResult(
                ok=False,
                vendor=norm,
                base_url=base_url,
                models=list(_CURATED_DEFAULTS["anthropic"]),
                latency_ms=ms,
                error="Save an Anthropic API key in the vault first.",
            )
        return ProbeResult(
            ok=True,
            vendor=norm,
            base_url=base_url,
            models=list(_CURATED_DEFAULTS["anthropic"]),
            latency_ms=ms,
        )

    headers: dict[str, str] = {}
    url = f"{base_url}/models"
    if norm == "gemini":
        if not key:
            return ProbeResult(
                ok=False,
                vendor=norm,
                base_url=base_url,
                models=list(_CURATED_DEFAULTS["gemini"]),
                error="Save a Gemini API key in the vault first.",
            )
        headers["x-goog-api-key"] = key
    elif key:
        headers["authorization"] = f"Bearer {key}"
    elif norm in {"openai", "openrouter", "nvidia"}:
        return ProbeResult(
            ok=False,
            vendor=norm,
            base_url=base_url,
            models=list(_CURATED_DEFAULTS.get(norm, [])),
            error=f"Save an API key for {norm} in the vault first.",
        )

    try:
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
            resp = await client.get(url, headers=headers)
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if resp.status_code >= 400:
            return ProbeResult(
                ok=False,
                vendor=norm,
                base_url=base_url,
                models=list(_CURATED_DEFAULTS.get(norm, [])),
                latency_ms=ms,
                error=f"HTTP {resp.status_code} from {base_url}",
            )
        payload = resp.json()
        models: list[str] = []
        if norm == "gemini":
            for item in payload.get("models", []):
                name = str(item.get("name", "")).removeprefix("models/")
                if name and ("gemini" in name):
                    models.append(name)
        else:
            for item in payload.get("data", []):
                mid = str(item.get("id", "")).strip()
                if mid and "embed" not in mid.lower():
                    models.append(mid)
        if not models:
            models = list(_CURATED_DEFAULTS.get(norm, []))
        return ProbeResult(ok=True, vendor=norm, base_url=base_url, models=models[:80], latency_ms=ms)
    except Exception as exc:
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return ProbeResult(
            ok=False,
            vendor=norm,
            base_url=base_url,
            models=list(_CURATED_DEFAULTS.get(norm, [])),
            latency_ms=ms,
            error=redact(str(exc)),
        )


async def auto_detect_best_provider(
    config: WindfallConfig,
    *,
    timeout_s: float = 0.85,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str] | None:
    """Return ``(provider_spec, friendly_label)`` prioritizing stored cloud API keys, then local servers."""
    for vendor, default_models in _CURATED_DEFAULTS.items():
        if config.api_key(vendor):
            m = default_models[0]
            return (f"{vendor}:{m}", f"{vendor.title()} · {m}")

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
