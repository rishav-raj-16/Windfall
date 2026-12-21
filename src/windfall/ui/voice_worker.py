"""One-shot Push-to-Talk and Continuous Hands-Free voice workers (deadlock-free)."""

from __future__ import annotations

import asyncio
import queue
import re
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from ..core.config import WindfallConfig
from ..voice.recorder import MicRecorder
from ..voice.stt import FasterWhisperSTT, STTBackend, close_loop_stt_client, get_stt
from ..voice.vad import EnergyVAD, pcm16_rms

_HALLUCINATION_PHRASES: frozenset[str] = frozenset(
    {
        "no_speech",
        "nospeech",
        "none",
        "silence",
        "listen",
        "you",
        "thank you",
        "thanks for watching",
        "thank you for watching",
        "bye",
        "uh",
        "um",
        "hmm",
        "oh",
        "ah",
        "subtitles by the amara org community",
    }
)


def is_noise_hallucination(text: str) -> bool:
    """Return True if ``text`` is empty, numeric noise ('00', '1.5%'), or a silence hallucination."""
    raw_low = text.strip().lower()
    if not raw_low or "[no_speech]" in raw_low:
        return True
    cleaned = re.sub(r"[^\w\s]", "", raw_low)
    collapsed = " ".join(cleaned.split())
    if len(collapsed) < 2:
        return True
    # Reject purely numeric / percentage noise transcripts like "00" or "1.5% 2.5%"
    if not re.search(r"[a-zA-Z]{2,}", collapsed):
        return True
    return collapsed in _HALLUCINATION_PHRASES


def _transcribe_bytes_with_fallback(
    raw_pcm: bytes,
    sample_rate: int,
    config: WindfallConfig,
    stt_factory: Callable[[str, WindfallConfig], STTBackend],
    *,
    loop: asyncio.AbstractEventLoop | None = None,
) -> str:
    def _run_coro(coro) -> str:
        if loop is not None and not loop.is_closed():
            return str(loop.run_until_complete(coro))
        temp_loop = asyncio.new_event_loop()
        try:
            res = str(temp_loop.run_until_complete(coro))
            temp_loop.run_until_complete(close_loop_stt_client())
            return res
        finally:
            temp_loop.close()

    stt = stt_factory(config.stt, config)
    if isinstance(stt, FasterWhisperSTT):
        try:
            return stt.transcribe_sync(raw_pcm, sample_rate).strip()
        except Exception as whisper_exc:
            if config.api_key("gemini"):
                gem_stt = get_stt("gemini:gemini-3.5-flash-lite", config)
                return _run_coro(gem_stt.transcribe(raw_pcm, sample_rate)).strip()
            raise whisper_exc
    return _run_coro(stt.transcribe(raw_pcm, sample_rate)).strip()


class VoiceCaptureWorker(QObject):
    """One-shot Push-to-Talk microphone worker."""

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
        silence_rms: float = 0.011,
        auto_stop_silence_s: float = 0.9,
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
        text = _transcribe_bytes_with_fallback(raw_pcm, sample_rate, self.config, self._stt_factory)
        if not text or is_noise_hallucination(text):
            self.voice_error.emit("No clear speech detected — try speaking again.")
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
        blocksize = 1600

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

        if not heard_speech:
            self.voice_error.emit("No clear speech detected — try speaking again.")
            return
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


class ContinuousVoiceWorker(QObject):
    """Hands-free always-listening VAD + decoupled non-blocking STT loop."""

    ready = Signal()
    speech_state_changed = Signal(bool)
    level_changed = Signal(float)
    transcript_ready = Signal(str)
    utterance_discarded = Signal()
    voice_error = Signal(str)

    def __init__(
        self,
        config: WindfallConfig,
        *,
        stt_factory: Callable[[str, WindfallConfig], STTBackend] | None = None,
        should_ignore_audio: Callable[[], bool] | None = None,
        rms_threshold: float = 0.011,
        silence_end_s: float = 0.75,
    ) -> None:
        super().__init__()
        self.config = config
        self._stt_factory = stt_factory or get_stt
        self._should_ignore_audio = should_ignore_audio
        self._rms_threshold = float(rms_threshold)
        self._silence_end_s = float(silence_end_s)
        self._stop_evt = threading.Event()
        self._sync_q: queue.Queue[bytes | None] = queue.Queue()
        self._utt_q: queue.Queue[tuple[bytes, int] | None] = queue.Queue(maxsize=2)

    def _drop_oldest_utterance(self) -> bool:
        """Discard the stalest pending utterance and notify the UI."""
        try:
            self._utt_q.get_nowait()
        except queue.Empty:
            return False
        self.voice_error.emit("I heard you, but I was still catching up — please say that again.")
        self.utterance_discarded.emit()
        return True

    def request_stop(self) -> None:
        """Terminate continuous listening cleanly."""
        self._stop_evt.set()
        self._sync_q.put(None)
        try:
            self._utt_q.put_nowait(None)
        except queue.Full:
            pass

    def _stt_consumer_loop(self) -> None:
        """Background thread with a persistent event loop so STT never closes sockets mid-session."""
        stt_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(stt_loop)
        try:
            while not self._stop_evt.is_set():
                try:
                    item = self._utt_q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if item is None or self._stop_evt.is_set():
                    break
                pcm, sample_rate = item
                self._handle_utterance(pcm, sample_rate, loop=stt_loop)
        finally:
            try:
                stt_loop.run_until_complete(close_loop_stt_client())
            except Exception:
                pass
            stt_loop.close()

    def run(self) -> None:
        try:
            import sounddevice as sd
        except ImportError as exc:
            self.voice_error.emit(
                f"sounddevice is not installed ({exc}). Run: pip install -e '.[voice]'"
            )
            return

        sample_rate = 16000
        vad = EnergyVAD(
            sample_rate=sample_rate,
            rms_threshold=self._rms_threshold,
            silence_end_s=self._silence_end_s,
            min_speech_s=0.22,
            max_speech_s=12.0,
        )

        stt_thread = threading.Thread(
            target=self._stt_consumer_loop,
            name="windfall-handsfree-stt",
            daemon=True,
        )
        stt_thread.start()

        def _cb(indata, _frames, _time_info, _status) -> None:
            if self._stop_evt.is_set():
                return
            # Drop audio at capture time while Windfall's own TTS voice is speaking
            if self._should_ignore_audio is not None and self._should_ignore_audio():
                return
            self._sync_q.put(bytes(indata))

        try:
            with sd.RawInputStream(
                samplerate=sample_rate,
                channels=1,
                dtype="int16",
                blocksize=1600,
                callback=_cb,
            ):
                self.ready.emit()
                while not self._stop_evt.is_set():
                    try:
                        chunk = self._sync_q.get(timeout=0.2)
                    except queue.Empty:
                        if self._should_ignore_audio is not None and self._should_ignore_audio():
                            vad.reset()
                            self.level_changed.emit(0.0)
                        continue
                    if chunk is None or self._stop_evt.is_set():
                        break

                    if self._should_ignore_audio is not None and self._should_ignore_audio():
                        vad.reset()
                        self.level_changed.emit(0.0)
                        continue

                    rms = pcm16_rms(chunk)
                    self.level_changed.emit(min(1.0, rms * 10.0))

                    for ev in vad.feed(chunk):
                        if ev.kind == "start":
                            self.speech_state_changed.emit(True)
                        elif ev.kind == "end":
                            self.speech_state_changed.emit(False)
                            try:
                                self._utt_q.put_nowait((ev.pcm, sample_rate))
                            except queue.Full:
                                # Drop the stalest pending utterance if network STT is still busy
                                if self._drop_oldest_utterance():
                                    try:
                                        self._utt_q.put_nowait((ev.pcm, sample_rate))
                                    except queue.Full:
                                        self.utterance_discarded.emit()
                                else:
                                    self.utterance_discarded.emit()
        except Exception as exc:
            self.voice_error.emit(str(exc))
        finally:
            self._stop_evt.set()
            try:
                self._utt_q.put_nowait(None)
            except queue.Full:
                pass
            stt_thread.join(timeout=1.0)

    def _handle_utterance(
        self,
        pcm: bytes,
        sample_rate: int,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        if not pcm or self._stop_evt.is_set():
            self.utterance_discarded.emit()
            return
        if self._should_ignore_audio is not None and self._should_ignore_audio():
            self.utterance_discarded.emit()
            return
        try:
            text = _transcribe_bytes_with_fallback(
                pcm,
                sample_rate,
                self.config,
                self._stt_factory,
                loop=loop,
            )
        except Exception as exc:
            self.voice_error.emit(str(exc))
            self.utterance_discarded.emit()
            return
        if self._stop_evt.is_set():
            self.utterance_discarded.emit()
            return
        if text and not is_noise_hallucination(text):
            self.transcript_ready.emit(text)
        else:
            self.utterance_discarded.emit()
