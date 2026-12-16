"""Background Qt Push-to-Talk voice capture & STT transcription worker."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Callable

from PySide6.QtCore import QObject, Signal

from ..core.config import WindfallConfig
from ..voice.recorder import MicRecorder
from ..voice.stt import STTBackend, get_stt
from ..voice.vad import pcm16_rms


class VoiceCaptureWorker(QObject):
    """Records microphone PCM16 audio until user stop or post-speech silence, then transcribes."""

    listening_started = Signal()
    level_changed = Signal(float)
    transcribing_started = Signal()
    transcript_ready = Signal(str)
    voice_error = Signal(str)

    def __init__(
        self,
        config: WindfallConfig,
        *,
        recorder_factory: Callable[[], MicRecorder] | None = None,
        stt_factory: Callable[[str, WindfallConfig], STTBackend] | None = None,
        silence_rms: float = 0.015,
        auto_stop_silence_s: float = 1.4,
        max_record_s: float = 25.0,
    ) -> None:
        super().__init__()
        self.config = config
        self._recorder_factory = recorder_factory or MicRecorder
        self._stt_factory = stt_factory or get_stt
        self._silence_rms = float(silence_rms)
        self._auto_stop_silence_s = float(auto_stop_silence_s)
        self._max_record_s = float(max_record_s)
        self._stop_evt = threading.Event()
        self._recorder: MicRecorder | None = None

    def request_stop(self) -> None:
        """Stop microphone recording immediately and proceed to STT transcription."""
        self._stop_evt.set()
        rec = self._recorder
        if rec is not None:
            try:
                rec.stop()
            except Exception:
                pass

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._capture_and_transcribe(loop))
        except Exception as exc:
            self.voice_error.emit(str(exc))
        finally:
            loop.close()

    async def _capture_and_transcribe(self, loop: asyncio.AbstractEventLoop) -> None:
        stt = self._stt_factory(self.config.stt, self.config)
        recorder = self._recorder_factory()
        self._recorder = recorder

        recorder.start(loop)
        self.listening_started.emit()

        frames: list[bytes] = []
        sample_rate = recorder.sample_rate
        t0 = time.monotonic()
        heard_speech = False
        silence_since: float | None = None

        try:
            async for pcm, rate in recorder.chunks():
                sample_rate = rate
                frames.append(pcm)
                rms = pcm16_rms(pcm)
                norm_lvl = min(1.0, rms * 10.0)
                self.level_changed.emit(norm_lvl)

                now = time.monotonic()
                if rms >= self._silence_rms:
                    heard_speech = True
                    silence_since = None
                elif heard_speech:
                    if silence_since is None:
                        silence_since = now
                    elif (now - silence_since) >= self._auto_stop_silence_s:
                        break

                if self._stop_evt.is_set() or (now - t0) >= self._max_record_s:
                    break
        finally:
            try:
                recorder.stop()
            except Exception:
                pass
            self._recorder = None

        raw_pcm = b"".join(frames)
        if not raw_pcm:
            self.voice_error.emit("No microphone audio captured.")
            return

        self.transcribing_started.emit()
        text = (await stt.transcribe(raw_pcm, sample_rate)).strip()
        if not text:
            self.voice_error.emit("No speech detected — try speaking closer to the microphone.")
            return
        self.transcript_ready.emit(text)
