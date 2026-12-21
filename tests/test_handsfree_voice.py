from __future__ import annotations

import queue
from types import SimpleNamespace

import pytest

from windfall.core.config import WindfallConfig
from windfall.ui.voice_worker import ContinuousVoiceWorker


class _BlockingSTT:
    name = "blocking:test"

    def __init__(self, worker: ContinuousVoiceWorker, result: str = "stop the task") -> None:
        self.worker = worker
        self.result = result
        self.calls = 0

    async def transcribe(self, pcm: bytes, sample_rate: int, *, language: str = "") -> str:
        self.calls += 1
        self.worker.request_stop()
        return self.result


def test_speech_discarded_when_voice_mode_is_disabled_during_recognition() -> None:
    cfg = WindfallConfig(provider="gemini:gemini-4-helium")
    worker = ContinuousVoiceWorker(cfg)
    blocking_stt = _BlockingSTT(worker)
    worker._stt_factory = lambda _spec, _cfg: blocking_stt

    transcripts: list[str] = []
    discards: list[bool] = []
    worker.transcript_ready.connect(transcripts.append)
    worker.utterance_discarded.connect(lambda: discards.append(True))

    worker._handle_utterance(b"\x00\x01" * 1600, 16000)

    assert transcripts == []
    assert discards == [True]


def test_full_recognition_queue_reports_dropped_utterance() -> None:
    cfg = WindfallConfig(provider="gemini:gemini-4-helium")
    worker = ContinuousVoiceWorker(cfg)
    discards: list[bool] = []
    worker.utterance_discarded.connect(lambda: discards.append(True))

    for idx in range(worker._utt_q.maxsize):
        worker._utt_q.put((f"old-{idx}".encode(), 16000))

    # Mirror the handoff from the capture callback with the queue full.
    try:
        worker._utt_q.put_nowait((b"new", 16000))
    except queue.Full:
        worker._drop_oldest_utterance()
        worker._utt_q.put_nowait((b"new", 16000))

    assert [item[0] for item in list(worker._utt_q.queue)] == [b"old-1", b"new"]
    assert discards == [True]


def test_recognition_watchdog_does_not_claim_listening(monkeypatch) -> None:
    pytest.importorskip("PySide6")
    from windfall.ui import app as app_module

    class FakeButton:
        def __init__(self) -> None:
            self.checked = True

        def isChecked(self) -> bool:
            return self.checked

    class FakeLabel:
        def __init__(self) -> None:
            self._text = "Recognizing..."

        def text(self) -> str:
            return self._text

        def setText(self, value: str) -> None:
            self._text = value

    class FakePopover:
        def __init__(self) -> None:
            self.live_mic_btn = FakeButton()
            self.status_label = FakeLabel()
            self._state = "Thinking"

        def set_agent_state(self, state: str) -> None:
            self._state = state

    class FakeOverlay:
        def __init__(self) -> None:
            self._status = None

        def set_status(self, state: str, text: str) -> None:
            self._status = (state, text)

    dummy = SimpleNamespace(
        _restore_handsfree_listening_ui=lambda: (
            dummy.popover.set_agent_state("Listening"),
            dummy.popover.status_label.setText("Listening — speak anytime, or press Ctrl+D to type."),
            dummy.overlay.set_status("Listening", ""),
        ),
        _recog_watchdog=SimpleNamespace(stop=lambda: None),
        _worker_thread=None,
        speaker=SimpleNamespace(is_speaking=False),
        popover=FakePopover(),
        overlay=FakeOverlay(),
    )

    app_module.WindfallTrayApp._on_recognition_watchdog(dummy)
    assert dummy.popover._state == "Listening"
    assert dummy.popover.status_label.text().startswith("Listening")
    assert dummy.overlay._status == ("Listening", "")
