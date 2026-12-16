"""Voice activity detection, speech-to-text adapters, and push-to-talk pipeline."""

from .pipeline import VoiceEvent, VoicePipeline
from .recorder import MicRecorder, is_mic_available
from .stt import (
    FakeSTT,
    FasterWhisperSTT,
    OpenAICompatSTT,
    STTBackend,
    get_stt,
    pcm16_to_wav_bytes,
    read_wav_pcm16,
)
from .vad import EnergyVAD, VADEvent, pcm16_rms

__all__ = [
    "EnergyVAD",
    "FakeSTT",
    "FasterWhisperSTT",
    "MicRecorder",
    "OpenAICompatSTT",
    "STTBackend",
    "VADEvent",
    "VoiceEvent",
    "VoicePipeline",
    "get_stt",
    "is_mic_available",
    "pcm16_rms",
    "pcm16_to_wav_bytes",
    "read_wav_pcm16",
]
