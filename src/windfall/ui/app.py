"""PySide6 desktop controller connecting AgentEventBus, BrainLoop, Overlay, Voice, and Hooks."""

from __future__ import annotations

import asyncio
import threading

from PySide6.QtCore import QObject, QThread, QTimer, Signal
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
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from .confirm_pill import ConfirmPill
from .overlay import CompanionOverlay, CompanionState, visual_for_command
from .popover import CommandPopover
from .settings import SettingsDialog
from .voice_worker import VoiceCaptureWorker


def make_tray_icon(color_hex: str = "#38bdf8") -> QIcon:
    """Render a crisp geometric tray badge icon without external binary assets."""
    pix = QPixmap(32, 32)
    pix.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor("#0b1120"))
    painter.setPen(QColor(color_hex))
    painter.drawEllipse(2, 2, 28, 28)
    painter.setBrush(QColor(color_hex))
    painter.drawEllipse(10, 10, 12, 12)
    painter.end()
    return QIcon(pix)


class BrainTaskWorker(QObject):
    """Runs an async BrainLoop task inside a dedicated QThread and emits AgentEvents."""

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
        self.status_changed.emit("Thinking", self.goal[:44])
        self.event_bus.emit(AgentEvent(kind="state", state="Thinking", text=self.goal))

        async def _ask_user(cmd: ActionCommand, verdict: Verdict) -> bool:
            done_evt = threading.Event()
            box: dict[str, bool] = {"approved": False}
            desc = describe_command(cmd)
            self.status_changed.emit("Waiting", desc)
            self.event_bus.emit(AgentEvent(kind="state", state="Waiting", text=desc))
            self.confirm_requested.emit(desc, verdict.reason, verdict.risk, done_evt, box)
            await asyncio.to_thread(done_evt.wait, 35.0)
            self.status_changed.emit("Working", self.goal[:44])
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
            self.status_changed.emit("Working", friendly[:44])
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
        self._ev_loop = ev_loop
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
            self._async_task = None
            self._ev_loop = None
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
    """Coordinates system tray, clean assistant window, live overlay, voice PTT, and global hooks."""

    killswitch_triggered = Signal(str)
    single_escape_triggered = Signal()
    summon_triggered = Signal()

    def __init__(self, app: QApplication, config: WindfallConfig) -> None:
        super().__init__()
        self.app = app
        self.config = config
        if self.config.mode == "dry-run":
            self.config.mode = "auto"
        self.event_bus = AgentEventBus()
        self._shutting_down = False
        self._active_run_mode: Mode | None = None
        self._confirming_pill = False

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
        )
        self.popover.run_requested.connect(self.start_task)
        self.popover.stop_requested.connect(self.stop_task)
        self.popover.settings_requested.connect(self.open_settings)
        self.popover.mic_toggled.connect(self.toggle_voice)
        self.popover.quick_connect_requested.connect(self._on_quick_connect)
        self.popover.window_closed.connect(self.shutdown)

        self.tray = QSystemTrayIcon(make_tray_icon(), self)
        self.tray.setToolTip("Windfall (Ctrl+Shift+Space)")
        menu = QMenu()
        act_open = QAction("Open Windfall (Ctrl+Shift+Space)", menu)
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

    def _on_quick_connect(self, vendor: str, api_key: str, spec: str) -> None:
        try:
            if api_key:
                set_secret(vendor, api_key)
            self.config.provider = spec
            self.config.mode = "auto"
            save_config(self.config)
            self.popover.set_configured_state(self.config.is_provider_configured(), spec)
            self.popover.status_label.setText(f"Connected to {spec} — type or speak any task!")
        except Exception as exc:
            self.popover.status_label.setText(f"Failed to save credentials: {exc}")

    def _on_raw_user_takeover(self, source: str) -> None:
        if (
            self._active_run_mode in {"auto", "drive"}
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

    def toggle_popover(self) -> None:
        if self.popover.isVisible() and self.popover.isActiveWindow():
            self.popover.hide()
        else:
            self.popover.show()
            self.popover.raise_()
            self.popover.activateWindow()
            self.popover.goal_input.setFocus()

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.config, save_config_fn=save_config, parent=self.popover)
        dlg.exec()
        self.popover.set_configured_state(
            self.config.is_provider_configured(),
            self.config.provider,
        )

    def _handle_single_escape(self) -> None:
        self.overlay.clear_annotations()
        if not (self._worker_thread and self._worker_thread.isRunning()):
            self.overlay.hide()

    def _handle_killswitch(self, reason: str) -> None:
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
            and not self.overlay.annotations
        ):
            self.overlay.hide()

    # --- Voice Push-to-Talk ---

    def toggle_voice(self) -> None:
        if self._voice_thread is not None and self._voice_thread.isRunning():
            if self._voice_worker is not None:
                self._voice_worker.request_stop()
            return
        if self._worker_thread is not None and self._worker_thread.isRunning():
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
        self.popover.set_listening(
            True,
            "Listening... speak now (click Done or pause speaking to run)",
        )
        self.overlay.set_status("Listening", "Listening...")
        self.overlay.show()

    def _on_voice_level(self, level: float) -> None:
        self.event_bus.emit(AgentEvent(kind="mic_level", state="Listening", mic_level=level))
        bars = "▮" * max(1, int(round(level * 8)))
        self.popover.status_label.setText(f"Listening {bars}  (click Done or pause to send)")

    def _on_voice_transcribing(self) -> None:
        self.popover.set_agent_state("Thinking")
        self.popover.status_label.setText(
            "Transcribing speech (first Whisper model load may take ~15s)..."
        )
        self.overlay.set_status("Thinking", "Transcribing voice...")

    def _on_voice_transcript(self, text: str) -> None:
        self.event_bus.emit(AgentEvent(kind="transcript", state="Thinking", text=text))
        self.popover.set_listening(False)
        if self.config.auto_run_voice:
            self.popover.append_user_goal(text)
            self.start_task(text, self.popover.current_mode())
        else:
            self.popover.goal_input.setText(text)
            self.popover.status_label.setText(f"Heard: {text!r} — press Enter or Send.")
            self._hide_overlay_if_idle()

    def _on_voice_error(self, err: str) -> None:
        self.popover.set_listening(False, f"Voice error: {err}")
        self.popover.set_agent_state("Error")
        self.overlay.set_status("Error", err[:44])
        QTimer.singleShot(1800, self._hide_overlay_if_idle)

    def _clear_voice_worker(self) -> None:
        self._voice_thread = None
        self._voice_worker = None

    # --- Task Execution ---

    def start_task(self, goal: str, mode_str: str = "auto") -> None:
        if not self.config.is_provider_configured():
            self.popover.set_configured_state(False)
            return
        mode: Mode = (mode_str or "auto")  # type: ignore[assignment]
        self._launch_worker(goal, mode, self.config)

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
        self.popover.set_busy(True, f"Working ({cfg.provider})...")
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

    def _on_visual_event(self, ann, caption) -> None:
        if not self.overlay.isVisible():
            self.overlay.show()
        if ann is not None:
            self.overlay.add_annotation(ann)
        if caption:
            self.overlay.show_caption(str(caption))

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
            pill = ConfirmPill(cmd_text, reason, risk=risk)
            pill.exec()
            box["approved"] = pill.approved
        finally:
            self._confirming_pill = False
            self.monitor.reset_mouse_anchor()
            done_evt.set()

    def _on_task_finished(self, result: TaskResult) -> None:
        self._active_run_mode = None
        self.popover.set_docked(False)
        ok = result.status == "done"
        state: CompanionState = (
            "Done" if ok else ("Stopped" if result.status == "stopped" else "Error")
        )
        self.popover.set_agent_state(state)
        detail = result.error if result.error else result.summary
        self.overlay.set_status(state, detail[:44])
        self.popover.append_final_outcome(ok, detail)
        self.popover.set_busy(False, "Ready" if ok else f"{result.status.upper()}: {detail}")

        if not self.overlay.annotations:
            QTimer.singleShot(1400, self._hide_overlay_if_idle)

    def stop_task(self) -> None:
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
        self.killswitch.trigger("Closed by user")
        if self._voice_worker is not None:
            self._voice_worker.request_stop()
        if self._worker is not None:
            self._worker.cancel()
        self.monitor.stop()
        for th in (self._voice_thread, self._worker_thread):
            if th is not None and th.isRunning():
                th.quit()
                th.wait(2000)
        self.overlay.hide()
        self.overlay.close()
        self.popover.hide()
        self.tray.hide()
        self.app.quit()


def launch_ui(config: WindfallConfig | None = None) -> int:
    """Start the Qt event loop for the Windfall desktop app."""
    ensure_dpi_aware()
    cfg = config or load_config()
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    tray_app = WindfallTrayApp(app, cfg)
    tray_app.popover.show()
    return int(app.exec())
