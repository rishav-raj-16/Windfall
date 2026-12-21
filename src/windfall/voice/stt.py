"""Speech-to-text backends: local faster-whisper, loopback whisper.cpp, OpenAI, and FakeSTT."""

from __future__ import annotations

import asyncio
import base64
import struct
import threading
import wave
import weakref
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol, Sequence, runtime_checkable
from urllib.parse import urlsplit

import httpx

from ..core.config import WindfallConfig, check_base_url, is_loopback_host, split_spec
from .vad import normalize_pcm16

_WHISPER_CACHE_LOCK = threading.Lock()
_WHISPER_MODEL_CACHE: dict[tuple[str, str], Any] = {}
_LOOP_STT_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def _get_stt_client(timeout_s: float) -> httpx.AsyncClient:
    """Return an ``httpx.AsyncClient`` pooled strictly within the current running event loop."""
    loop = asyncio.get_running_loop()
    client = _LOOP_STT_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=timeout_s,
            limits=httpx.Limits(max_keepalive_connections=4, max_connections=8, keepalive_expiry=60.0),
        )
        _LOOP_STT_CLIENTS[loop] = client
    return client


async def close_loop_stt_client() -> None:
    """Close and detach any pooled STT client bound to the current event loop."""
    loop = asyncio.get_running_loop()
    client = _LOOP_STT_CLIENTS.pop(loop, None)
    if client is not None and not client.is_closed:
        await client.aclose()


def pcm16_to_wav_bytes(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw PCM16 little-endian mono bytes in a standard WAV container."""
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm)
    return buf.getvalue()


def _resample_pcm16_mono(pcm: bytes, src_rate: int, dst_rate: int = 16000) -> bytes:
    if src_rate == dst_rate or not pcm:
        return pcm
    count = len(pcm) // 2
    if count == 0:
        return b""
    samples = struct.unpack(f"<{count}h", pcm[: count * 2])
    out_count = max(1, int(round(count * dst_rate / src_rate)))
    ratio = count / out_count
    out_samples = [samples[min(count - 1, int(i * ratio))] for i in range(out_count)]
    return struct.pack(f"<{out_count}h", *out_samples)


def read_wav_pcm16(path: Path) -> tuple[bytes, int]:
    """Load a WAV file and return (pcm16_mono_bytes, sample_rate)."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        raise ValueError(f"Unsupported WAV sample width {sampwidth * 8}-bit; expected 16-bit PCM")
    if channels == 2:
        total = len(raw) // 2
        stereo = struct.unpack(f"<{total}h", raw[: total * 2])
        mono = [int((stereo[i] + stereo[i + 1]) / 2) for i in range(0, len(stereo) - 1, 2)]
        raw = struct.pack(f"<{len(mono)}h", *mono)
    elif channels != 1:
        raise ValueError(f"Unsupported WAV channel count {channels}; expected mono or stereo")
    return raw, int(rate)


@runtime_checkable
class STTBackend(Protocol):
    """Speech-to-text adapter contract."""

    name: str

    async def transcribe(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str: ...


class FasterWhisperSTT:
    """On-device speech-to-text using ``faster-whisper`` over raw float32 NumPy audio."""

    def __init__(self, model_size: str = "base", *, device: str = "cpu") -> None:
        self.model_size = model_size
        # Default to CPU int8 on Windows desktop: sub-0.4s latency on short commands
        # and avoids cross-thread CUDA context destruction freezes inside Qt GUI apps.
        self.device = device
        self.name = f"faster-whisper:{model_size}"

    def _load(self) -> Any:
        key = (self.model_size, self.device)
        with _WHISPER_CACHE_LOCK:
            cached = _WHISPER_MODEL_CACHE.get(key)
            if cached is not None:
                return cached
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError(
                    "faster-whisper is not installed. Install with: pip install -e '.[voice]'"
                ) from exc
            compute_type = "int8" if self.device == "cpu" else "default"
            model = WhisperModel(self.model_size, device=self.device, compute_type=compute_type)
            _WHISPER_MODEL_CACHE[key] = model
            return model

    def transcribe_sync(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str:
        """Synchronously transcribe PCM16 mono bytes without invoking PyAV/av.open."""
        import numpy as np

        usable = len(pcm) - (len(pcm) % 2)
        if usable <= 0:
            return ""
        model = self._load()
        boosted = normalize_pcm16(pcm[:usable])
        pcm16 = _resample_pcm16_mono(boosted, sample_rate, 16000)
        # Pass a 1D float32 NumPy array directly so faster-whisper skips PyAV decode_audio()
        # (avoids PyAV 19 `av.open(..., metadata_errors=...)` incompatibility).
        audio_f32 = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _info = model.transcribe(
            audio_f32,
            language=language or None,
            beam_size=1,
            vad_filter=False,
        )
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    async def transcribe(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str:
        return await asyncio.to_thread(self.transcribe_sync, pcm, sample_rate, language=language)


class GeminiSTT:
    """Fast cloud speech-to-text using the user's configured Google Gemini API key."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "gemini-3.5-flash-lite",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 7.5,
    ) -> None:
        if not api_key:
            raise RuntimeError("Gemini API key is missing for Gemini STT")
        self._api_key = api_key
        self.model = model
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout_s = timeout_s
        self.name = f"gemini-stt:{model}"

    async def transcribe(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str:
        wav_bytes = pcm16_to_wav_bytes(normalize_pcm16(pcm), sample_rate)
        b64 = base64.b64encode(wav_bytes).decode("ascii")
        prompt = (
            "Listen carefully to this microphone recording. "
            "If and ONLY if you hear clear, intelligible human speech spoken by the user, "
            "transcribe those exact words verbatim as plain text (no quotes or commentary). "
            "CRITICAL: Never guess, invent, or autocomplete commands! If the audio is silence, "
            "background noise, clicks, breathing, muffled sound, or unintelligible, output "
            "EXACTLY: [NO_SPEECH]"
        )
        if language:
            prompt += f" Language hint: {language}."
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "audio/wav", "data": b64}},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 160},
        }
        headers = {"x-goog-api-key": self._api_key, "content-type": "application/json"}
        candidates: list[str] = []
        for m in (self.model, "gemini-3.5-flash-lite", "gemini-flash-lite-latest"):
            if m and m not in candidates:
                candidates.append(m)

        custom_client = (
            httpx.AsyncClient(timeout=self._timeout_s, transport=self._transport)
            if self._transport is not None
            else None
        )
        client = custom_client or _get_stt_client(self._timeout_s)
        try:
            last_err: Exception | None = None
            for idx, active_m in enumerate(candidates):
                has_next = (idx + 1) < len(candidates)
                url = f"{self._base_url}/models/{active_m}:generateContent"
                try:
                    resp = await client.post(url, headers=headers, json=payload, timeout=self._timeout_s)
                except httpx.TimeoutException as exc:
                    last_err = exc
                    if has_next:
                        continue
                    raise RuntimeError("Voice recognition timed out — try speaking again.") from exc
                except RuntimeError as exc:
                    if "event loop is closed" in str(exc).lower() and custom_client is None:
                        _LOOP_STT_CLIENTS.pop(asyncio.get_running_loop(), None)
                        client = _get_stt_client(self._timeout_s)
                        resp = await client.post(url, headers=headers, json=payload, timeout=self._timeout_s)
                    else:
                        raise
                if resp.status_code >= 400:
                    if resp.status_code in {404, 429, 503} and has_next:
                        continue
                    raise RuntimeError(f"Gemini STT HTTP {resp.status_code}")
                data = resp.json()
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                raw_text = " ".join(
                    str(p.get("text", "")).strip() for p in parts if p.get("text")
                ).strip()
                if "[no_speech]" in raw_text.lower():
                    return ""
                return raw_text
            if last_err is not None:
                raise last_err
            return ""
        finally:
            if custom_client is not None:
                await custom_client.aclose()


class OpenAICompatSTT:
    """HTTP multipart transcription for local whisper.cpp or OpenAI/Groq Whisper."""

    def __init__(
        self,
        base_url: str,
        *,
        model: str = "whisper-1",
        api_key: str | None = None,
        local_only: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        cleaned = base_url.strip().rstrip("/")
        if local_only:
            host = urlsplit(cleaned).hostname
            if not is_loopback_host(host):
                raise ValueError(
                    f"Local STT refuses non-loopback host {host!r}; use 127.0.0.1 or ::1"
                )
        else:
            cleaned = check_base_url("stt", cleaned)

        self.base_url = cleaned
        self.model = model
        self.api_key = None if local_only else api_key
        self.local_only = local_only
        self.name = f"{'whisper-local' if local_only else 'openai-stt'}:{model}"
        self._transport = transport
        self._timeout_s = timeout_s

    async def transcribe(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str:
        wav_bytes = pcm16_to_wav_bytes(normalize_pcm16(pcm), sample_rate)
        url = f"{self.base_url}/audio/transcriptions"
        headers: dict[str, str] = {}
        if self.api_key and not self.local_only:
            headers["authorization"] = f"Bearer {self.api_key}"

        data: dict[str, str] = {"model": self.model}
        if language:
            data["language"] = language

        async with httpx.AsyncClient(
            timeout=self._timeout_s,
            transport=self._transport,
            follow_redirects=False if self.local_only else True,
            trust_env=not self.local_only,
        ) as client:
            resp = await client.post(
                url,
                headers=headers,
                data=data,
                files={"file": ("audio.wav", wav_bytes, "audio/wav")},
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"STT HTTP {resp.status_code}")
            payload = resp.json()
            return str(payload.get("text") or "").strip()


class FakeSTT:
    """Deterministic scripted STT backend for offline tests and demos."""

    name = "fake:stt"

    def __init__(self, responses: Sequence[str] = ("show me a dry run",)) -> None:
        self._responses = list(responses)
        self._idx = 0

    async def transcribe(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str:
        if not self._responses:
            return ""
        text = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return text


def get_stt(
    spec: str,
    config: WindfallConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> STTBackend:
    """Resolve an STT spec ('fake', 'faster-whisper:base', 'whisper-local', 'openai:whisper-1')."""
    vendor, model = split_spec(spec or "faster-whisper:base")
    if vendor == "fake":
        return FakeSTT([model] if model else ("show me a dry run",))
    if vendor in {"faster-whisper", "local", "whisper"}:
        return FasterWhisperSTT(model or "base")
    if vendor in {"gemini", "google"}:
        return GeminiSTT(
            config.api_key("gemini") or "",
            model=model or "gemini-3.5-flash-lite",
            base_url=config.base_url("gemini"),
            transport=transport,
        )
    if vendor == "whisper-local":
        base = config.base_urls.get("whisper-local", "http://127.0.0.1:8178/v1")
        return OpenAICompatSTT(base, model=model or "base", local_only=True, transport=transport)
    if vendor == "openai":
        return OpenAICompatSTT(
            config.base_url("openai"),
            model=model or "whisper-1",
            api_key=config.api_key("openai"),
            local_only=False,
            transport=transport,
        )
    raise ValueError(f"Unknown STT backend {spec!r}")
