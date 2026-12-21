"""Pure-Python RMS energy voice activity detector with pre-roll, hysteresis, and PCM16 auto-gain."""

from __future__ import annotations

import math
from array import array
from collections import deque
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


def normalize_pcm16(pcm: bytes, *, target_peak: float = 0.72, max_gain: float = 10.0) -> bytes:
    """Boost quiet microphone PCM16 speech toward ``target_peak`` without clipping."""
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return b""
    samples = array("h")
    samples.frombytes(pcm[:usable])
    if not samples:
        return b""
    peak = max(abs(s) for s in samples)
    if peak <= 0:
        return pcm[:usable]
    desired = int(32767 * max(0.1, min(0.95, target_peak)))
    gain = desired / float(peak)
    if gain <= 1.15:
        return pcm[:usable]
    gain = min(float(max_gain), gain)
    boosted = array("h", (max(-32767, min(32767, int(round(s * gain)))) for s in samples))
    return boosted.tobytes()


class EnergyVAD:
    """Chunks continuous PCM16 mono audio into natural speech utterances.

    Uses a 300 ms pre-roll ring buffer so initial consonants are never clipped,
    dual-threshold hysteresis so fast intra-sentence syllables never drop out,
    and guarded ambient noise-floor tracking that cannot be poisoned by soft speech.
    """

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        rms_threshold: float = 0.011,
        silence_end_s: float = 0.75,
        min_speech_s: float = 0.22,
        max_speech_s: float = 12.0,
        preroll_chunks: int = 3,
    ) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.rms_threshold = float(rms_threshold)
        self.silence_end_s = float(silence_end_s)
        self.min_speech_s = float(min_speech_s)
        self.max_speech_s = max(1.5, float(max_speech_s))
        self._preroll: deque[bytes] = deque(maxlen=max(0, int(preroll_chunks)))
        self._noise_floor = 0.0
        self._in_speech = False
        self._speech_buf = bytearray()
        self._active_samples = 0
        self._voiced_chunks = 0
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

        # Cap adaptive onset strictly so normal/quiet conversational speech never gets locked out
        onset_cap = max(self.rms_threshold * 1.8, 0.020)
        eff_onset = max(self.rms_threshold, min(onset_cap, self._noise_floor * 2.2))
        eff_sustain = eff_onset * 0.55

        if not self._in_speech:
            if rms >= eff_onset:
                self._in_speech = True
                self._speech_buf.clear()
                for pre in self._preroll:
                    self._speech_buf.extend(pre)
                self._preroll.clear()
                self._speech_buf.extend(chunk)
                self._active_samples = num_samples
                self._voiced_chunks = 1
                self._silence_samples = 0
                events.append(VADEvent("start", b"", rms))
                events.append(VADEvent("speech", bytes(self._speech_buf), rms))
                return events

            self._preroll.append(chunk)
            # Only adapt noise floor on genuinely quiet ambient frames (never on soft human speech)
            if rms < self.rms_threshold * 0.85:
                self._noise_floor = (
                    rms if self._noise_floor <= 0.0 else (0.95 * self._noise_floor + 0.05 * rms)
                )
            return events

        # Currently inside an utterance: use softer sustain hysteresis so fast speech stays connected
        self._speech_buf.extend(chunk)
        if rms >= eff_sustain:
            # Include any brief intra-word consonant dip in the active speech span
            self._active_samples += self._silence_samples + num_samples
            self._voiced_chunks += 1
            self._silence_samples = 0
            events.append(VADEvent("speech", bytes(self._speech_buf), rms))
            if (self._active_samples / self.sample_rate) >= self.max_speech_s:
                events.extend(self.flush())
            return events

        self._silence_samples += num_samples
        total_s = (self._active_samples + self._silence_samples) / self.sample_rate
        if (self._silence_samples / self.sample_rate) >= self.silence_end_s or total_s >= self.max_speech_s:
            events.extend(self.flush())
        return events

    def reset(self) -> None:
        """Clear any in-progress speech buffer without emitting a VAD event."""
        self._in_speech = False
        self._speech_buf.clear()
        self._preroll.clear()
        self._active_samples = 0
        self._voiced_chunks = 0
        self._silence_samples = 0

    def flush(self) -> list[VADEvent]:
        """Finalize any buffered utterance if it meets ``min_speech_s``."""
        if not self._in_speech:
            return []
        buf = bytes(self._speech_buf)
        speech_s = self._active_samples / self.sample_rate
        self._in_speech = False
        self._speech_buf.clear()
        self._active_samples = 0
        self._voiced_chunks = 0
        self._silence_samples = 0
        if speech_s < self.min_speech_s:
            return []
        return [VADEvent("end", buf, pcm16_rms(buf))]
