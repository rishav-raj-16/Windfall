"""Speech-to-text backends: local faster-whisper, loopback whisper.cpp, OpenAI, and FakeSTT."""

from __future__ import annotations

import asyncio
import struct
import wave
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol, Sequence, runtime_checkable
from urllib.parse import urlsplit

import httpx

from ..core.config import WindfallConfig, check_base_url, is_loopback_host, split_spec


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
    """On-device speech-to-text using optional ``faster-whisper``."""

    def __init__(self, model_size: str = "base", *, device: str = "auto") -> None:
        self.model_size = model_size
        self.device = device
        self.name = f"faster-whisper:{model_size}"
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "faster-whisper is not installed. Install with: pip install -e '.[voice]'"
            ) from exc
        self._model = WhisperModel(self.model_size, device=self.device)
        return self._model

    def _transcribe_sync(self, pcm: bytes, sample_rate: int, language: str) -> str:
        model = self._load()
        pcm16 = _resample_pcm16_mono(pcm, sample_rate, 16000)
        wav_buf = BytesIO(pcm16_to_wav_bytes(pcm16, 16000))
        segments, _info = model.transcribe(wav_buf, language=language or None)
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    async def transcribe(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str:
        return await asyncio.to_thread(self._transcribe_sync, pcm, sample_rate, language)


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
        wav_bytes = pcm16_to_wav_bytes(pcm, sample_rate)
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
