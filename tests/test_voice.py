"""Tests for EnergyVAD, STT backends, WAV helpers, and VoicePipeline."""

from __future__ import annotations

import math
import struct
from pathlib import Path

import httpx
import pytest

from windfall.core.config import WindfallConfig
from windfall.voice.pipeline import VoicePipeline
from windfall.voice.stt import FakeSTT, OpenAICompatSTT, pcm16_to_wav_bytes, read_wav_pcm16
from windfall.voice.vad import EnergyVAD


def _sine_pcm16(seconds: float, *, rate: int = 16000, amp: int = 8000) -> bytes:
    count = int(seconds * rate)
    samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / rate)) for i in range(count)]
    return struct.pack(f"<{count}h", *samples)


def _silence_pcm16(seconds: float, *, rate: int = 16000) -> bytes:
    return b"\x00\x00" * int(seconds * rate)


def test_energy_vad_segments_speech_and_silence() -> None:
    vad = EnergyVAD(sample_rate=16000, rms_threshold=0.02, silence_end_s=0.3, min_speech_s=0.2)
    events = []
    events.extend(vad.feed(_silence_pcm16(0.2)))
    assert events == []

    events.extend(vad.feed(_sine_pcm16(0.35)))
    kinds = [e.kind for e in events]
    assert "start" in kinds and "speech" in kinds

    end_events = vad.feed(_silence_pcm16(0.4))
    assert any(e.kind == "end" for e in end_events)


async def test_openai_compat_stt_and_loopback_guard() -> None:
    with pytest.raises(ValueError, match="non-loopback"):
        OpenAICompatSTT("http://example.com/v1", local_only=True)

    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in {k.lower() for k in request.headers}
        return httpx.Response(200, json={"text": "open notepad"})

    stt = OpenAICompatSTT(
        "http://127.0.0.1:8178/v1",
        model="base",
        local_only=True,
        transport=httpx.MockTransport(handler),
    )
    txt = await stt.transcribe(_sine_pcm16(0.3), 16000, language="en")
    assert txt == "open notepad"


async def test_voice_pipeline_streams_and_reads_wav(tmp_path: Path) -> None:
    wav_path = tmp_path / "sample.wav"
    pcm = _sine_pcm16(0.4)
    wav_path.write_bytes(pcm16_to_wav_bytes(pcm, 16000))
    loaded_pcm, rate = read_wav_pcm16(wav_path)
    assert rate == 16000 and len(loaded_pcm) == len(pcm)

    stt = FakeSTT(["search for weather"])
    pipeline = VoicePipeline(stt, partial_interval_s=0.05, min_words_for_intent=2)
    finals: list[str] = []
    pipeline.on_final = finals.append

    async def _chunks():
        yield _sine_pcm16(0.35), 16000
        yield _silence_pcm16(0.8), 16000

    events = await pipeline.run(_chunks())
    assert any(e.kind == "final" for e in events)
    assert finals == ["search for weather"]

    txt = await pipeline.transcribe_wav_file(wav_path)
    assert txt == "search for weather"
    assert isinstance(WindfallConfig(), WindfallConfig)
