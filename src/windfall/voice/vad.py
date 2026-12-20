"""Pure-Python RMS energy voice activity detector for PCM16 mono audio."""

from __future__ import annotations

import math
from array import array
from dataclasses import dataclass
from typing import Literal

VADKind = Literal["start", "speech", "end"]


@dataclass(frozen=True)
class VADEvent:
    """Segment event emitted by ``EnergyVAD``."""

    kind: VADKind
    pcm: bytes
    rms: float


def pcm16_rms(pcm: bytes) -> float:
    """Compute normalized RMS energy in [0.0, 1.0] for little-endian PCM16 samples."""
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return 0.0
    samples = array("h")
    samples.frombytes(pcm[:usable])
    if not samples:
        return 0.0
    total_sq = sum(s * s for s in samples)
    return math.sqrt(total_sq / len(samples)) / 32768.0


class EnergyVAD:
    """Chunks continuous PCM16 mono audio into speech utterances."""

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        rms_threshold: float = 0.015,
        silence_end_s: float = 0.7,
        min_speech_s: float = 0.25,
        max_speech_s: float = 10.0,
    ) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.rms_threshold = float(rms_threshold)
        self.silence_end_s = float(silence_end_s)
        self.min_speech_s = float(min_speech_s)
        self.max_speech_s = max(1.5, float(max_speech_s))
        self._noise_floor = 0.0
        self._in_speech = False
        self._speech_buf = bytearray()
        self._speech_samples = 0
        self._silence_samples = 0

    def feed(self, pcm: bytes) -> list[VADEvent]:
        """Process one PCM16 chunk and return any VADEvents triggered."""
        usable = len(pcm) - (len(pcm) % 2)
        if usable <= 0:
            return []
        chunk = pcm[:usable]
        num_samples = usable // 2
        rms = pcm16_rms(chunk)
        events: list[VADEvent] = []
        eff_threshold = max(self.rms_threshold, min(0.085, self._noise_floor * 2.1))

        if rms >= eff_threshold:
            if not self._in_speech:
                self._in_speech = True
                self._speech_buf.clear()
                self._speech_samples = 0
                self._silence_samples = 0
                events.append(VADEvent("start", b"", rms))
            self._speech_buf.extend(chunk)
            self._speech_samples += num_samples
            self._silence_samples = 0
            events.append(VADEvent("speech", bytes(self._speech_buf), rms))
            if (self._speech_samples / self.sample_rate) >= self.max_speech_s:
                events.extend(self.flush())
            return events

        if not self._in_speech:
            self._noise_floor = (
                rms if self._noise_floor <= 0.0 else (0.92 * self._noise_floor + 0.08 * rms)
            )
            return events

        self._speech_buf.extend(chunk)
        self._silence_samples += num_samples
        total_s = (self._speech_samples + self._silence_samples) / self.sample_rate
        if (self._silence_samples / self.sample_rate) >= self.silence_end_s or total_s >= self.max_speech_s:
            events.extend(self.flush())
        return events

    def reset(self) -> None:
        """Clear any in-progress speech buffer without emitting a VAD event."""
        self._in_speech = False
        self._speech_buf.clear()
        self._speech_samples = 0
        self._silence_samples = 0

    def flush(self) -> list[VADEvent]:
        """Finalize any buffered utterance if it meets ``min_speech_s``."""
        if not self._in_speech:
            return []
        buf = bytes(self._speech_buf)
        speech_s = self._speech_samples / self.sample_rate
        self._in_speech = False
        self._speech_buf.clear()
        self._speech_samples = 0
        self._silence_samples = 0
        if speech_s < self.min_speech_s:
            return []
        return [VADEvent("end", buf, pcm16_rms(buf))]
