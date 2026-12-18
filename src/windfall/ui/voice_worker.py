"""Background Qt Push-to-Talk voice capture & STT transcription worker (deadlock-free)."""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from ..core.config import WindfallConfig
from ..voice.recorder import MicRecorder
from ..voice.stt import FasterWhisperSTT, STTBackend, get_stt
from ..voice.vad import pcm16_rms


class VoiceCaptureWorker(QObject):
    """Records microphone PCM16 audio on a dedicated QThread without nested thread-pool deadlocks."""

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
        self._custom_recorder_factory = recorder_factory
        self._stt_factory = stt_factory or get_stt
        self._silence_rms = float(silence_rms)
        self._auto_stop_silence_s = float(auto_stop_silence_s)
        self._max_record_s = float(max_record_s)
        self._stop_evt = threading.Event()
        self._sync_q: queue.Queue[bytes | None] = queue.Queue()
        self._custom_rec: Any = None

    def request_stop(self) -> None:
        """Signal recording loop to finish immediately and proceed to transcription."""
        self._stop_evt.set()
        self._sync_q.put(None)
        rec = self._custom_rec
        if rec is not None:
            try:
                rec.stop()
            except Exception:
                pass

    def run(self) -> None:
        try:
            if self._custom_recorder_factory is not None:
                self._run_with_custom_recorder()
            else:
                self._run_native_sounddevice()
        except Exception as exc:
            self.voice_error.emit(str(exc))

    def _transcribe_pcm(self, raw_pcm: bytes, sample_rate: int) -> None:
        if not raw_pcm:
            self.voice_error.emit("No microphone audio captured.")
            return

        self.transcribing_started.emit()
        stt = self._stt_factory(self.config.stt, self.config)
        # Run synchronous faster-whisper directly on this QThread (zero ThreadPoolExecutor)
        if isinstance(stt, FasterWhisperSTT):
            try:
                text = stt.transcribe_sync(raw_pcm, sample_rate).strip()
            except Exception as whisper_exc:
                # Seamless fallback to Gemini STT if the user has a Gemini API key connected
                gem_key = self.config.api_key("gemini")
                if gem_key:
                    gem_stt = get_stt("gemini:gemini-flash-lite-latest", self.config)
                    text = asyncio.run(gem_stt.transcribe(raw_pcm, sample_rate)).strip()
                else:
                    raise whisper_exc
        else:
            text = asyncio.run(stt.transcribe(raw_pcm, sample_rate)).strip()

        if not text:
            self.voice_error.emit("No speech detected — try speaking closer to the microphone.")
            return
        self.transcript_ready.emit(text)

    def _run_native_sounddevice(self) -> None:
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise RuntimeError(
                "sounddevice is not installed. Install with: pip install -e '.[voice]'"
            ) from exc

        sample_rate = 16000
        blocksize = 1600  # 100 ms chunks

        def _cb(indata, _frames, _time_info, _status) -> None:
            if not self._stop_evt.is_set():
                self._sync_q.put(bytes(indata))

        frames: list[bytes] = []
        t0 = time.monotonic()
        heard_speech = False
        silence_since: float | None = None

        with sd.RawInputStream(
            samplerate=sample_rate,
            channels=1,
            dtype="int16",
            blocksize=blocksize,
            callback=_cb,
        ):
            self.listening_started.emit()
            while not self._stop_evt.is_set():
                try:
                    chunk = self._sync_q.get(timeout=0.15)
                except queue.Empty:
                    if (time.monotonic() - t0) >= self._max_record_s:
                        break
                    continue
                if chunk is None:
                    break

                frames.append(chunk)
                rms = pcm16_rms(chunk)
                self.level_changed.emit(min(1.0, rms * 10.0))

                now = time.monotonic()
                if rms >= self._silence_rms:
                    heard_speech = True
                    silence_since = None
                elif heard_speech:
                    if silence_since is None:
                        silence_since = now
                    elif (now - silence_since) >= self._auto_stop_silence_s:
                        break

                if (now - t0) >= self._max_record_s:
                    break

        self._transcribe_pcm(b"".join(frames), sample_rate)

    def _run_with_custom_recorder(self) -> None:
        assert self._custom_recorder_factory is not None
        loop = asyncio.new_event_loop()
        frames: list[bytes] = []
        sample_rate = 16000

        async def _collect() -> None:
            nonlocal sample_rate
            rec = self._custom_recorder_factory()
            self._custom_rec = rec
            rec.start(loop)
            self.listening_started.emit()
            t0 = time.monotonic()
            heard = False
            sil: float | None = None
            try:
                async for pcm, rate in rec.chunks():
                    sample_rate = rate
                    frames.append(pcm)
                    rms = pcm16_rms(pcm)
                    self.level_changed.emit(min(1.0, rms * 10.0))
                    now = time.monotonic()
                    if rms >= self._silence_rms:
                        heard = True
                        sil = None
                    elif heard:
                        if sil is None:
                            sil = now
                        elif (now - sil) >= self._auto_stop_silence_s:
                            break
                    if self._stop_evt.is_set() or (now - t0) >= self._max_record_s:
                        break
            finally:
                try:
                    rec.stop()
                except Exception:
                    pass
                self._custom_rec = None

        try:
            loop.run_until_complete(_collect())
        finally:
            loop.close()

        self._transcribe_pcm(b"".join(frames), sample_rate)
