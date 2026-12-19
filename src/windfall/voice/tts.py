"""Low-latency Windows native SAPI text-to-speech speaker with instant barge-in interruption."""

from __future__ import annotations

import queue
import re
import sys
import threading
import time
from typing import Any, Callable

# SAPI SpeechVoiceSpeakFlags
SPF_ASYNC = 1
SPF_PURGEBEFORESPEAK = 2
SPF_IS_NOT_XML = 16


def clean_speech_text(text: str, *, max_chars: int = 220) -> str:
    """Sanitize agent output into natural concise spoken English."""
    cleaned = re.sub(r"[`*_#<>]+", " ", text or "")
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) > max_chars:
        cut = cleaned[:max_chars].rsplit(" ", 1)[0]
        cleaned = f"{cut}."
    return cleaned


class VoiceSpeaker:
    """Background STA COM SAPI.SpVoice speaker supporting instant interruption and state callbacks."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        rate: int = 1,
        on_speaking_changed: Callable[[bool], None] | None = None,
        synth_backend: Callable[[str], None] | None = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.rate = max(-5, min(5, int(rate)))
        self._on_speaking_changed = on_speaking_changed
        self._synth_backend = synth_backend
        self._cmd_q: queue.Queue[tuple[str, str]] = queue.Queue()
        self._speaking = False
        self._closed = False
        self._thread: threading.Thread | None = None

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def _ensure_thread(self) -> None:
        if self._closed:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._worker_loop, name="windfall-tts", daemon=True)
        self._thread.start()

    def speak(self, text: str) -> None:
        """Speak ``text`` asynchronously, purging any currently playing utterance."""
        if not self.enabled or self._closed:
            return
        spoken = clean_speech_text(text)
        if not spoken:
            return
        self._ensure_thread()
        self._cmd_q.put(("speak", spoken))

    def stop(self) -> None:
        """Immediately cut off active speech (barge-in when user talks or presses Esc)."""
        if self._thread is not None and self._thread.is_alive():
            self._cmd_q.put(("stop", ""))

    def shutdown(self) -> None:
        """Stop speech and exit background COM worker thread."""
        self._closed = True
        if self._thread is not None and self._thread.is_alive():
            self._cmd_q.put(("quit", ""))
            self._thread.join(timeout=1.5)
        self._thread = None

    def _set_speaking(self, active: bool) -> None:
        if self._speaking == active:
            return
        self._speaking = active
        if self._on_speaking_changed is not None:
            try:
                self._on_speaking_changed(active)
            except Exception:
                pass

    def _worker_loop(self) -> None:
        voice: Any = None
        com_init = False
        if self._synth_backend is None and sys.platform == "win32":
            try:
                import comtypes
                import comtypes.client

                comtypes.CoInitialize()
                com_init = True
                voice = comtypes.client.CreateObject("SAPI.SpVoice")
                voice.Rate = self.rate
                voice.Volume = 95
            except Exception:
                voice = None

        try:
            while True:
                try:
                    cmd, payload = self._cmd_q.get(timeout=0.12)
                except queue.Empty:
                    if self._speaking and voice is not None:
                        try:
                            # RunningStatus == 1 means Done, 2 means Currently Speaking
                            if int(voice.Status.RunningState) == 1:
                                self._set_speaking(False)
                        except Exception:
                            self._set_speaking(False)
                    continue

                if cmd == "quit":
                    if voice is not None:
                        try:
                            voice.Speak("", SPF_ASYNC | SPF_PURGEBEFORESPEAK)
                        except Exception:
                            pass
                    self._set_speaking(False)
                    break

                if cmd == "stop":
                    if voice is not None:
                        try:
                            voice.Speak("", SPF_ASYNC | SPF_PURGEBEFORESPEAK)
                        except Exception:
                            pass
                    self._set_speaking(False)
                    continue

                if cmd == "speak":
                    if self._synth_backend is not None:
                        self._set_speaking(True)
                        try:
                            self._synth_backend(payload)
                        finally:
                            self._set_speaking(False)
                    elif voice is not None:
                        try:
                            self._set_speaking(True)
                            voice.Speak(payload, SPF_ASYNC | SPF_PURGEBEFORESPEAK | SPF_IS_NOT_XML)
                        except Exception:
                            self._set_speaking(False)
                    else:
                        # Non-Windows / headless fallback
                        self._set_speaking(True)
                        time.sleep(0.02)
                        self._set_speaking(False)
        finally:
            self._set_speaking(False)
            if com_init:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:
                    pass
