"""PySide6 Skydive controller: Living Orb Pill, Ghost Cursor Overlay, Spoken TTS, and Hands-Free Voice."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from ..brain.events import AgentEvent, AgentEventBus
from ..brain.loop import BrainConfig, BrainLoop, TaskResult
from ..capture.capturer import ScreenCapturer
from ..core.commands import ActionCommand, describe_command, parse_command
from ..core.config import WindfallConfig, load_config, save_config
from ..core.secrets import set_secret
from ..core.telemetry import ActionTiming
from ..core.types import ElementNode, Mode
from ..decide import get_decider
from ..decide.base import risk_question
from ..os_win.backend import WindowsOSBackend
from ..os_win.dpi import ensure_dpi_aware
from ..os_win.hooks import GlobalInputMonitor
from ..os_win.uia import UIAInspector
from ..os_win.winlist import active_target_window, focus_window
from ..providers import get_provider
from ..providers.gemini import close_loop_gemini_client
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..voice.tts import VoiceSpeaker
from .confirm_pill import ConfirmPill
from .overlay import CompanionOverlay, CompanionState, visual_for_command
from .popover import CommandPopover
from .settings import SettingsDialog
from .voice_worker import ContinuousVoiceWorker, VoiceCaptureWorker

_VOICE_STOP_PHRASES: frozenset[str] = frozenset(
    {"stop", "stop windfall", "cancel", "cancel task", "emergency stop", "halt"}
)


def _find_app_ico() -> Path | None:
    """Locate bundled or repo ``assets/windfall.ico`` if present."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([exe_dir / "assets" / "windfall.ico", exe_dir / "_internal" / "windfall.ico"])
    repo_root = Path(__file__).resolve().parents[3]
    candidates.append(repo_root / "assets" / "windfall.ico")
    for path in candidates:
        if path.is_file():
            return path
    return None


def make_tray_icon(color_hex: str = "#00e5ff") -> QIcon:
    """Load custom ``windfall.ico`` or render a crisp geometric orb badge fallback."""
    ico = _find_app_ico()
    if ico is not None:
        loaded = QIcon(str(ico))
        if not loaded.isNull():
            return loaded
    pix = QPixmap(32, 32)
    pix.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor("#080d1a"))
    painter.setPen(QColor(color_hex))
    painter.drawEllipse(2, 2, 28, 28)
    painter.setBrush(QColor(color_hex))
    painter.drawEllipse(9, 9, 14, 14)
    painter.end()
    return QIcon(pix)


class BrainTaskWorker(QObject):
    """Runs an async BrainLoop task inside a dedicated QThread and supports live follow-up chaining."""

    step_recorded = Signal(object, str)
    visual_emitted = Signal(object, object)
    status_changed = Signal(str, str)
    confirm_requested = Signal(str, str, int, object, object)
    finished_result = Signal(object)

    def __init__(
        self,
        goal: str,
        mode: Mode,
        config: WindfallConfig,
        killswitch: KillSwitch,
        event_bus: AgentEventBus | None = None,
    ) -> None:
        super().__init__()
        self.goal = goal
        self.mode: Mode = mode
        self.config = config
        self.killswitch = killswitch
        self.event_bus = event_bus or AgentEventBus()
        self._ev_loop: asyncio.AbstractEventLoop | None = None
        self._async_task: asyncio.Task | None = None
        self._brain_lock = threading.Lock()
        self._brain: BrainLoop | None = None
        self._early_followups: list[str] = []

    def add_followup(self, instruction: str) -> bool:
        """Append a live follow-up instruction to the running BrainLoop; returns True if accepted."""
        with self._brain_lock:
            ev = self._ev_loop
            task = self._async_task
            if task is not None and task.done():
                return False
            if self._brain is not None:
                self._brain.add_followup(instruction)
                return True
            if ev is None:
                self._early_followups.append(instruction)
                return True
            return False

    def cancel(self) -> None:
        """Immediately cancel the in-flight asyncio Task / HTTP stream from any thread."""
        ev = self._ev_loop
        task = self._async_task
        if ev is not None and task is not None and not task.done():
            try:
                ev.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def run(self) -> None:
        self.status_changed.emit("Thinking", self.goal[:52])
        self.event_bus.emit(AgentEvent(kind="state", state="Thinking", text=self.goal))

        async def _ask_user(cmd: ActionCommand, verdict: Verdict) -> bool:
            done_evt = threading.Event()
            box: dict[str, bool] = {"approved": False}
            desc = describe_command(cmd)
            self.status_changed.emit("Waiting", desc)
            self.event_bus.emit(AgentEvent(kind="state", state="Waiting", text=desc))
            self.confirm_requested.emit(desc, verdict.reason, verdict.risk, done_evt, box)
            await asyncio.to_thread(done_evt.wait, 35.0)
            self.status_changed.emit("Working", self.goal[:52])
            self.event_bus.emit(AgentEvent(kind="state", state="Working", text=self.goal))
            return bool(box.get("approved", False))

        try:
            provider = get_provider(self.config.provider, self.config)
            decider = get_decider(self.config.decider, self.config)
        except Exception as exc:
            self.event_bus.emit(AgentEvent(kind="error", state="Error", text=str(exc), ok=False))
            self.finished_result.emit(
                TaskResult(status="error", summary="Configuration error", turns=0, error=str(exc))
            )
            return

        async def _eval_risk(cmd: ActionCommand, target: ElementNode | None) -> int:
            desc = f"{cmd.raw}" + (f" target={target.name!r}" if target else "")
            ans = await decider.decide([risk_question()], text=desc)
            if ans and ans[0].score is not None:
                return int(round(ans[0].score))
            return 1

        gate = SafetyGate(
            confirmations=self.config.confirmations,
            risk_threshold=self.config.risk_threshold,
            risk_evaluator=_eval_risk,
            confirm_callback=_ask_user,
        )
        uia = UIAInspector()
        backend = WindowsOSBackend(
            self.killswitch,
            uia=uia,
            smooth_cursor=self.config.smooth_cursor,
        )
        capturer = ScreenCapturer(max_edge=self.config.max_edge, jpeg_quality=self.config.jpeg_quality)

        def _on_step(t: ActionTiming) -> None:
            friendly = t.command
            try:
                parsed = parse_command(t.command)
                if parsed is not None and "element_id" not in parsed.args:
                    friendly = describe_command(parsed)
            except Exception:
                pass
            if t.detail and t.ok:
                friendly = t.detail
            self.status_changed.emit("Working", friendly[:54])
            self.event_bus.emit(
                AgentEvent(kind="step", state="Working", text=friendly, ok=t.ok, via=t.via)
            )
            self.step_recorded.emit(t, friendly)

        def _on_visual(cmd: ActionCommand, target: ElementNode | None, mode: Mode) -> None:
            ann, caption = visual_for_command(cmd, target, mode)
            if ann is not None:
                cx = ann.x + (ann.width // 2 if ann.kind == "box" else 0)
                cy = ann.y + (ann.height // 2 if ann.kind == "box" else 0)
                self.event_bus.emit(
                    AgentEvent(kind="cursor_target", state="Working", text=ann.label, cursor_xy=(cx, cy))
                )
            if ann is not None or caption is not None:
                self.visual_emitted.emit(ann, caption)

        brain = BrainLoop(
            provider=provider,
            backend=backend,
            safety_gate=gate,
            killswitch=self.killswitch,
            capturer=capturer,
            decider=decider,
            uia=uia,
            runs_dir=self.config.runs_dir,
            config=BrainConfig(
                mode=self.mode,
                max_turns=self.config.max_turns,
                max_seconds=self.config.max_seconds,
            ),
            on_step=_on_step,
            on_visual=_on_visual,
        )

        ev_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(ev_loop)
        with self._brain_lock:
            self._ev_loop = ev_loop
            self._brain = brain
            for fu in self._early_followups:
                brain.add_followup(fu)
            self._early_followups.clear()

        self.killswitch.add_listener(lambda _reason: self.cancel())
        try:
            self._async_task = ev_loop.create_task(brain.run(self.goal))
            result = ev_loop.run_until_complete(self._async_task)
        except asyncio.CancelledError:
            result = TaskResult(
                status="stopped",
                summary=self.killswitch.reason or "Stopped by user",
                turns=0,
            )
        except Exception as exc:
            result = TaskResult(status="error", summary="Task failed", turns=0, error=str(exc))
        finally:
            with self._brain_lock:
                self._brain = None
                self._async_task = None
                self._ev_loop = None
            try:
                ev_loop.run_until_complete(close_loop_gemini_client())
            except Exception:
                pass
            ev_loop.close()
            backend.release_all()

        final_state: CompanionState = (
            "Done"
            if result.status == "done"
            else ("Stopped" if result.status == "stopped" else "Error")
        )
        self.event_bus.emit(
            AgentEvent(
                kind="reply",
                state=final_state,
                text=result.error or result.summary,
                ok=(result.status == "done"),
            )
        )
        self.finished_result.emit(result)


class WindfallTrayApp(QObject):
    """Coordinates Skydive Floating Pill, Ghost Cursor Overlay, Spoken TTS, and Hands-Free Voice."""

    killswitch_triggered = Signal(str)
    single_escape_triggered = Signal()
    summon_triggered = Signal()
    tts_speaking_changed = Signal(bool)

    def __init__(self, app: QApplication, config: WindfallConfig) -> None:
        super().__init__()
        self.app = app
        self.config = config
        if self.config.mode == "dry-run":
            self.config.mode = "auto"
        # Safety invariant: never start an application launch with an unexpected hot Hands-Free mic.
        self.config.continuous_voice = False
        self.event_bus = AgentEventBus()
        self._shutting_down = False
        self._active_run_mode: Mode | None = None
        self._confirming_pill = False
        self._tts_cooldown_until: float = 0.0
        self._queued_goals: deque[tuple[str, Mode]] = deque()

        app_icon = make_tray_icon()
        self.app.setWindowIcon(app_icon)

        self.speaker = VoiceSpeaker(
            enabled=self.config.voice_reply,
            on_speaking_changed=self.tts_speaking_changed.emit,
        )
        self.tts_speaking_changed.connect(self._on_tts_speaking_changed)

        self.killswitch = KillSwitch()
        self.killswitch_triggered.connect(self._handle_killswitch)
        self.single_escape_triggered.connect(self._handle_single_escape)
        self.summon_triggered.connect(self.toggle_popover)

        self.killswitch.add_listener(self.killswitch_triggered.emit)
        self.killswitch.add_single_escape_listener(self.single_escape_triggered.emit)

        self.monitor = GlobalInputMonitor(
            self.killswitch,
            on_user_takeover=self._on_raw_user_takeover,
            on_hotkey_summon=self.summon_triggered.emit,
        )
        self.monitor.start()

        screen = app.primaryScreen()
        geo = screen.geometry() if screen is not None else None
        self.overlay = CompanionOverlay(geometry=geo)

        configured = self.config.is_provider_configured()
        self.popover = CommandPopover(
            initial_mode=self.config.mode,
            provider_name=self.config.provider if configured else "",
            is_configured=configured,
            always_on_top=self.config.always_on_top,
            continuous_voice=self.config.continuous_voice,
            voice_reply=self.config.voice_reply,
        )
        self.popover.run_requested.connect(self.submit_goal)
        self.popover.stop_requested.connect(self.stop_task)
        self.popover.settings_requested.connect(self.open_settings)
        self.popover.mic_toggled.connect(self.toggle_voice)
        self.popover.continuous_mic_toggled.connect(self.set_continuous_voice)
        self.popover.voice_reply_toggled.connect(self._on_voice_reply_toggled)
        self.popover.quick_connect_requested.connect(self._on_quick_connect)
        self.popover.hide_requested.connect(self.hide_popover)
        self.popover.quit_requested.connect(self.shutdown)
        self.popover.window_closed.connect(self.shutdown)

        self.tray = QSystemTrayIcon(app_icon, self)
        self.tray.setToolTip("Windfall (Ctrl+Shift+Space)")
        menu = QMenu()
        act_open = QAction("Summon Windfall Pill (Ctrl+Shift+Space)", menu)
        act_open.triggered.connect(self.toggle_popover)
        act_stop = QAction("Emergency Stop (Esc x2)", menu)
        act_stop.triggered.connect(self.stop_task)
        act_settings = QAction("Settings", menu)
        act_settings.triggered.connect(self.open_settings)
        act_quit = QAction("Quit Windfall", menu)
        act_quit.triggered.connect(self.shutdown)
        menu.addAction(act_open)
        menu.addAction(act_stop)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

        self._worker_thread: QThread | None = None
        self._worker: BrainTaskWorker | None = None
        self._voice_thread: QThread | None = None
        self._voice_worker: VoiceCaptureWorker | None = None
        self._cont_voice_thread: QThread | None = None
        self._cont_voice_worker: ContinuousVoiceWorker | None = None
        self._settings_dlg: SettingsDialog | None = None
        self._recog_watchdog = QTimer(self)
        self._recog_watchdog.setSingleShot(True)
        self._recog_watchdog.setInterval(8500)
        self._recog_watchdog.timeout.connect(self._on_recognition_watchdog)

    def _should_ignore_handsfree_audio(self) -> bool:
        """Prevent Hands-Free mic from hearing Windfall's own TTS speaker output or room echo."""
        return self.speaker.is_speaking or (time.monotonic() < self._tts_cooldown_until)

    def _on_tts_speaking_changed(self, speaking: bool) -> None:
        if speaking:
            self.popover.set_agent_state("Speaking")
            self.overlay.set_status("Speaking", "Speaking...")
            self.overlay.show()
        else:
            # Brief 350 ms room-echo tail only after TTS finishes speaking
            self._tts_cooldown_until = time.monotonic() + 0.35
            if not (self._worker_thread and self._worker_thread.isRunning()):
                if self.popover.live_mic_btn.isChecked():
                    self._restore_handsfree_listening_ui(keep_summary=True)
                else:
                    self.popover.set_agent_state("Idle")
                    self.overlay.set_status("Idle", "")
                    self._hide_overlay_if_idle()

    def _on_voice_reply_toggled(self, enabled: bool) -> None:
        self.config.voice_reply = bool(enabled)
        self.speaker.enabled = bool(enabled)
        if not enabled:
            self.speaker.stop()
        try:
            save_config(self.config)
        except Exception:
            pass

    def _on_quick_connect(self, vendor: str, api_key: str, spec: str) -> None:
        try:
            if api_key:
                set_secret(vendor, api_key)
            self.config.provider = spec
            self.config.mode = "auto"
            save_config(self.config)
            self.popover.set_configured_state(self.config.is_provider_configured(), spec)
            self.popover.status_label.setText("Ready — speak anytime, or press Ctrl+D to type.")
        except Exception as exc:
            self.popover.status_label.setText(f"Failed to save credentials: {exc}")

    def _on_raw_user_takeover(self, source: str) -> None:
        if (
            self.config.pause_on_user_input
            and self._active_run_mode in {"auto", "drive"}
            and self._worker_thread is not None
            and self._worker_thread.isRunning()
            and not self._confirming_pill
            and source in {"mouse_down", "keyboard"}
        ):
            self.killswitch.trigger(f"Paused: user took over ({source})")

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.toggle_popover()

    def hide_popover(self) -> None:
        if self.config.is_provider_configured():
            self.popover.set_drawer_open(False)
        self.popover.hide()
        self._hide_overlay_if_idle()

    def toggle_popover(self) -> None:
        if self.popover.isVisible():
            self.hide_popover()
        else:
            self.popover.show()
            self.popover.raise_()
            self.popover.activateWindow()

    def open_settings(self) -> None:
        # Collapse the 410px drawer into the slim 70px top pill so it never covers Settings
        if self.config.is_provider_configured():
            self.popover.set_drawer_open(False)
        if self._settings_dlg is not None and self._settings_dlg.isVisible():
            self._settings_dlg.raise_()
            self._settings_dlg.activateWindow()
            return
        dlg = SettingsDialog(self.config, save_config_fn=save_config, parent=None)
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self.config.always_on_top)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.finished.connect(self._on_settings_finished)
        self._settings_dlg = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_settings_finished(self, _result: int = 0) -> None:
        self._settings_dlg = None
        self.speaker.enabled = self.config.voice_reply
        self.popover.tts_btn.blockSignals(True)
        self.popover.tts_btn.setChecked(self.config.voice_reply)
        self.popover.tts_btn.blockSignals(False)
        self.popover.set_always_on_top(self.config.always_on_top)
        self.popover.set_configured_state(
            self.config.is_provider_configured(),
            self.config.provider,
        )

    def _handle_single_escape(self) -> None:
        self.speaker.stop()
        self.overlay.clear_annotations()
        if not (self._worker_thread and self._worker_thread.isRunning()):
            self.overlay.hide()

    def _handle_killswitch(self, reason: str) -> None:
        self.speaker.stop()
        self._queued_goals.clear()
        if self._worker is not None:
            self._worker.cancel()
        self._active_run_mode = None
        self.overlay.clear_annotations()
        self.overlay.set_status("Stopped", reason)
        self.popover.set_docked(False)
        self.popover.set_agent_state("Stopped")
        self.popover.set_busy(False, f"Stopped: {reason}")
        QTimer.singleShot(1400, self._hide_overlay_if_idle)

    def _hide_overlay_if_idle(self) -> None:
        if (
            not (self._worker_thread and self._worker_thread.isRunning())
            and not (self._voice_thread and self._voice_thread.isRunning())
            and not self.speaker.is_speaking
            and not self.popover.live_mic_btn.isChecked()
            and not self.overlay.annotations
        ):
            self.overlay.hide()

    # --- Continuous Hands-Free & One-Shot Voice ---

    def set_continuous_voice(self, enabled: bool) -> None:
        self.config.continuous_voice = bool(enabled)
        try:
            save_config(self.config)
        except Exception:
            pass

        if not enabled:
            self._stop_continuous_voice()
            if not (self._worker_thread and self._worker_thread.isRunning()):
                self.popover.set_agent_state("Idle")
                self.overlay.set_status("Idle", "")
                self._hide_overlay_if_idle()
                self.popover.status_label.setText("Hands-Free off — click here (Ctrl+D) to type.")
            return

        if self._voice_worker is not None:
            self._voice_worker.request_stop()

        if self._cont_voice_thread is not None and self._cont_voice_thread.isRunning():
            return

        thread = QThread()
        c_worker = ContinuousVoiceWorker(
            self.config,
            should_ignore_audio=self._should_ignore_handsfree_audio,
        )
        c_worker.moveToThread(thread)
        thread.started.connect(c_worker.run)
        c_worker.ready.connect(self._on_cont_voice_ready)
        c_worker.speech_state_changed.connect(self._on_cont_speech_state)
        c_worker.level_changed.connect(self._on_cont_voice_level)
        c_worker.transcript_ready.connect(self._on_handsfree_transcript)
        c_worker.utterance_discarded.connect(self._on_cont_utterance_discarded)
        c_worker.voice_error.connect(self._on_voice_error)
        thread.finished.connect(c_worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_cont_voice_worker)

        self._cont_voice_thread = thread
        self._cont_voice_worker = c_worker
        thread.start()

    def _stop_continuous_voice(self) -> None:
        if self._cont_voice_worker is not None:
            self._cont_voice_worker.request_stop()
        if self._cont_voice_thread is not None and self._cont_voice_thread.isRunning():
            self._cont_voice_thread.quit()
            self._cont_voice_thread.wait(1500)

    def _clear_cont_voice_worker(self) -> None:
        self._cont_voice_thread = None
        self._cont_voice_worker = None

    def _on_cont_voice_ready(self) -> None:
        if not (self._worker_thread and self._worker_thread.isRunning()):
            self.popover.set_agent_state("Listening")
            self.overlay.set_status("Listening", "")
            self.overlay.show()
            self.popover.status_label.setText("Listening — speak anytime, or press Ctrl+D to type.")

    def _on_recognition_watchdog(self) -> None:
        """Self-heal back to Listening if a voice utterance ever takes longer than the STT timeout."""
        self._restore_handsfree_listening_ui()

    def _restore_handsfree_listening_ui(self, *, keep_summary: bool = False) -> None:
        """Reset pill & orb cleanly back to Hands-Free Listening (never stuck on 'Recognizing...')."""
        self._recog_watchdog.stop()
        if (self._worker_thread and self._worker_thread.isRunning()) or self.speaker.is_speaking:
            return
        if self.popover.live_mic_btn.isChecked():
            self.popover.set_agent_state("Listening")
            self.overlay.set_status("Listening", "")
            if not keep_summary or self.popover.status_label.text().startswith("Recognizing"):
                self.popover.status_label.setText("Listening — speak anytime, or press Ctrl+D to type.")

    def _on_cont_utterance_discarded(self) -> None:
        self._restore_handsfree_listening_ui()

    def _on_cont_speech_state(self, speaking: bool) -> None:
        if self._should_ignore_handsfree_audio():
            return
        if speaking:
            self._recog_watchdog.stop()
            if not (self._worker_thread and self._worker_thread.isRunning()):
                self.popover.set_agent_state("Listening")
                self.overlay.set_status("Listening", "")
                self.overlay.show()
                self.popover.status_label.setText("Hearing you...")
        elif not (self._worker_thread and self._worker_thread.isRunning()):
            self.popover.set_agent_state("Thinking")
            self.popover.status_label.setText("Recognizing...")
            self._recog_watchdog.start()

    def _on_cont_voice_level(self, level: float) -> None:
        self.popover.set_audio_level(level)
        self.event_bus.emit(AgentEvent(kind="mic_level", state="Listening", mic_level=level))

    def toggle_voice(self) -> None:
        was_speaking = self.speaker.is_speaking
        self.speaker.stop()
        self._tts_cooldown_until = 0.0
        if self.popover.live_mic_btn.isChecked():
            if was_speaking:
                self._restore_handsfree_listening_ui()
                return
            self.popover.live_mic_btn.setChecked(False)
            return

        if self._voice_thread is not None and self._voice_thread.isRunning():
            if self._voice_worker is not None:
                self._voice_worker.request_stop()
            return

        thread = QThread()
        v_worker = VoiceCaptureWorker(self.config)
        v_worker.moveToThread(thread)
        thread.started.connect(v_worker.run)
        v_worker.listening_started.connect(self._on_voice_listening)
        v_worker.level_changed.connect(self._on_voice_level)
        v_worker.transcribing_started.connect(self._on_voice_transcribing)
        v_worker.transcript_ready.connect(self._on_voice_transcript)
        v_worker.voice_error.connect(self._on_voice_error)
        v_worker.transcript_ready.connect(lambda _t: thread.quit())
        v_worker.voice_error.connect(lambda _e: thread.quit())
        thread.finished.connect(v_worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_voice_worker)

        self._voice_thread = thread
        self._voice_worker = v_worker
        thread.start()

    def _on_voice_listening(self) -> None:
        self.event_bus.emit(AgentEvent(kind="state", state="Listening"))
        self.popover.set_listening(True, "Listening... speak now")
        self.overlay.set_status("Listening", "")
        self.overlay.show()

    def _on_voice_level(self, level: float) -> None:
        self.popover.set_audio_level(level)
        self.event_bus.emit(AgentEvent(kind="mic_level", state="Listening", mic_level=level))

    def _on_voice_transcribing(self) -> None:
        self.popover.set_agent_state("Thinking")
        self.popover.status_label.setText("Recognizing speech...")
        self.overlay.set_status("Thinking", "")

    def _on_handsfree_transcript(self, text: str) -> None:
        """Dispatch validated Hands-Free transcripts seamlessly (including back-to-back commands)."""
        self._recog_watchdog.stop()
        self._on_voice_transcript(text)

    def _on_voice_transcript(self, text: str) -> None:
        self.event_bus.emit(AgentEvent(kind="transcript", state="Thinking", text=text))
        if not self.popover.live_mic_btn.isChecked():
            self.popover.set_listening(False)
        norm = " ".join(text.strip().lower().rstrip(".!?").split())
        if norm in _VOICE_STOP_PHRASES:
            self.popover.append_user_goal(text)
            self.stop_task()
            return
        if self.config.auto_run_voice or self.popover.live_mic_btn.isChecked():
            self.submit_goal(text, self.popover.current_mode())
        else:
            self.popover.set_typing_mode(True)
            self.popover.goal_input.setText(text)
            self._hide_overlay_if_idle()

    def _on_voice_error(self, err: str) -> None:
        self._recog_watchdog.stop()
        self.popover.set_listening(False, f"Voice: {err}")
        if not (self._worker_thread and self._worker_thread.isRunning()):
            if self.popover.live_mic_btn.isChecked():
                QTimer.singleShot(1200, self._restore_handsfree_listening_ui)
            else:
                self.popover.set_agent_state("Error")
                self.overlay.set_status("Error", err[:44])
                QTimer.singleShot(1800, self._hide_overlay_if_idle)

    def _clear_voice_worker(self) -> None:
        self._voice_thread = None
        self._voice_worker = None

    # --- Task Execution & Live Mid-Run Chaining ---

    def submit_goal(self, goal: str, mode_str: str = "auto") -> None:
        """Start a new task or seamlessly chain a follow-up into the currently running task."""
        self.speaker.stop()
        if not self.config.is_provider_configured():
            self.popover.set_configured_state(False)
            return
        mode: Mode = (mode_str or "auto")  # type: ignore[assignment]

        if self._worker_thread is not None and self._worker_thread.isRunning():
            self.popover.append_user_goal(goal, chained=True)
            if self._worker is not None and self._worker.add_followup(goal):
                self.popover.status_label.setText(f"+ Added: {goal[:56]}")
            else:
                self._queued_goals.append((goal, mode))
                self.popover.status_label.setText(f"Queued next: {goal[:56]}")
            return

        self.popover.append_user_goal(goal, chained=False)
        self._launch_worker(goal, mode, self.config)

    def start_task(self, goal: str, mode_str: str = "auto") -> None:
        self.submit_goal(goal, mode_str)

    def _launch_worker(self, goal: str, mode: Mode, cfg: WindfallConfig) -> None:
        if self._worker_thread is not None and self._worker_thread.isRunning():
            return
        self.killswitch.reset()
        self.monitor.reset_mouse_anchor()
        self._active_run_mode = mode
        self.overlay.clear_annotations()

        prev_target = active_target_window(exclude_self=True)
        if cfg.auto_dock_on_run and mode != "dry-run":
            self.popover.set_docked(True)
            if prev_target is not None:
                focus_window(prev_target.hwnd)

        self.popover.set_agent_state("Thinking")
        self.popover.set_busy(True, goal[:64])
        self.overlay.set_status("Thinking", goal[:44])
        self.overlay.show()

        thread = QThread()
        worker = BrainTaskWorker(goal, mode, cfg, self.killswitch, self.event_bus)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.step_recorded.connect(self.popover.append_step_timing)
        worker.visual_emitted.connect(self._on_visual_event)
        worker.status_changed.connect(self._set_overlay_status)
        worker.confirm_requested.connect(self._show_confirm_pill)
        worker.finished_result.connect(self._on_task_finished)
        worker.finished_result.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_worker)

        self._worker_thread = thread
        self._worker = worker
        thread.start()

    def _clear_worker(self) -> None:
        self._worker_thread = None
        self._worker = None
        self._active_run_mode = None
        if self._queued_goals and not self.killswitch.stopped:
            next_goal, next_mode = self._queued_goals.popleft()
            QTimer.singleShot(50, lambda g=next_goal, m=next_mode: self._launch_worker(g, m, self.config))

    def _on_visual_event(self, ann, caption) -> None:
        if not self.overlay.isVisible():
            self.overlay.show()
        if ann is not None:
            self.overlay.add_annotation(ann)
        if caption:
            text = str(caption)
            self.overlay.show_caption(text)
            if self.config.voice_reply:
                self.speaker.speak(text)

    def _set_overlay_status(self, state: str, msg: str) -> None:
        self.popover.set_agent_state(state)
        self.overlay.set_status(state, msg)  # type: ignore[arg-type]

    def _show_confirm_pill(
        self,
        cmd_text: str,
        reason: str,
        risk: int,
        done_evt: threading.Event,
        box: dict,
    ) -> None:
        self._confirming_pill = True
        try:
            if self.config.voice_reply:
                self.speaker.speak(f"Please confirm: {cmd_text}")
            pill = ConfirmPill(cmd_text, reason, risk=risk)
            pill.exec()
            box["approved"] = pill.approved
        finally:
            self._confirming_pill = False
            self.monitor.reset_mouse_anchor()
            done_evt.set()

    def _on_task_finished(self, result: TaskResult) -> None:
        self._active_run_mode = None
        ok = result.status == "done"
        state: CompanionState = (
            "Done" if ok else ("Stopped" if result.status == "stopped" else "Error")
        )
        detail = result.error if result.error else result.summary
        self.overlay.set_status(state, detail[:44])
        self.popover.append_final_outcome(ok, detail)
        self.popover.set_busy(False, detail)

        if ok and self.config.voice_reply and detail:
            self.speaker.speak(detail)
        elif self.popover.live_mic_btn.isChecked() and not self._queued_goals:
            if ok:
                self.popover.set_agent_state("Listening")
            else:
                self.popover.set_agent_state(state)
                QTimer.singleShot(
                    1400,
                    lambda: self._restore_handsfree_listening_ui(keep_summary=True),
                )
        else:
            self.popover.set_agent_state(state)

        if not self.overlay.annotations:
            QTimer.singleShot(1600, self._hide_overlay_if_idle)

    def stop_task(self) -> None:
        self.speaker.stop()
        self._queued_goals.clear()
        if self._voice_worker is not None:
            self._voice_worker.request_stop()
        self.killswitch.trigger("Stopped by user")
        if self._worker is not None:
            self._worker.cancel()
        self.popover.set_busy(False, "Stopped")

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self._queued_goals.clear()
        self.speaker.shutdown()
        self.killswitch.trigger("Closed by user")
        if self._voice_worker is not None:
            self._voice_worker.request_stop()
        self._stop_continuous_voice()
        if self._worker is not None:
            self._worker.cancel()
        self.monitor.stop()
        for th in (self._voice_thread, self._cont_voice_thread, self._worker_thread):
            if th is not None and th.isRunning():
                th.quit()
                th.wait(2000)
        if self._settings_dlg is not None:
            try:
                self._settings_dlg.close()
            except Exception:
                pass
            self._settings_dlg = None
        self.overlay.hide()
        self.overlay.close()
        self.popover.hide()
        self.tray.hide()
        self.app.quit()


def launch_ui(config: WindfallConfig | None = None) -> int:
    """Start the Qt event loop for the Windfall Skydive pill app."""
    ensure_dpi_aware()
    cfg = config or load_config()
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    tray_app = WindfallTrayApp(app, cfg)
    tray_app.popover.show()
    return int(app.exec())
