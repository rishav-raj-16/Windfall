"""PySide6 desktop orchestrator integrating BrainLoop, Overlay, Voice, Telemetry, and Hooks."""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from ..brain.loop import BrainConfig, BrainLoop, TaskResult
from ..capture.capturer import ScreenCapturer
from ..core.commands import ActionCommand, describe_command, parse_command
from ..core.config import WindfallConfig, load_config, save_config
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
from ..providers.discovery import auto_detect_best_provider
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from .confirm_pill import ConfirmPill
from .overlay import CompanionOverlay, CompanionState, visual_for_command
from .popover import CommandPopover
from .settings import SettingsDialog
from .telemetry_dialog import TelemetryDialog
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


class _StartupDetectWorker(QObject):
    detected = Signal(str, str)

    def __init__(self, config: WindfallConfig) -> None:
        super().__init__()
        self.config = config

    def run(self) -> None:
        try:
            found = asyncio.run(auto_detect_best_provider(self.config))
        except Exception:
            found = None
        if found is not None:
            self.detected.emit(found[0], found[1])


class BrainTaskWorker(QObject):
    """Runs an async BrainLoop task inside a dedicated QThread with instant task cancellation."""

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
    ) -> None:
        super().__init__()
        self.goal = goal
        self.mode: Mode = mode
        self.config = config
        self.killswitch = killswitch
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

        async def _ask_user(cmd: ActionCommand, verdict: Verdict) -> bool:
            done_evt = threading.Event()
            box: dict[str, bool] = {"approved": False}
            self.status_changed.emit("Waiting", describe_command(cmd))
            self.confirm_requested.emit(describe_command(cmd), verdict.reason, verdict.risk, done_evt, box)
            await asyncio.to_thread(done_evt.wait, 35.0)
            self.status_changed.emit("Working", self.goal[:44])
            return bool(box.get("approved", False))

        try:
            provider = get_provider(self.config.provider, self.config)
            decider = get_decider(self.config.decider, self.config)
        except Exception as exc:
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
        backend = WindowsOSBackend(self.killswitch, uia=uia)
        capturer = ScreenCapturer(max_edge=self.config.max_edge, jpeg_quality=self.config.jpeg_quality)

        def _on_step(t: ActionTiming) -> None:
            friendly = t.command
            try:
                parsed = parse_command(t.command)
                if parsed is not None and "element_id" not in parsed.args:
                    friendly = describe_command(parsed)
            except Exception:
                pass
            if t.detail and t.via in {"open", "uia-invoke", "uia-value", "uia-toggle"}:
                friendly = t.detail
            self.status_changed.emit("Working", friendly[:44])
            self.step_recorded.emit(t, friendly)

        def _on_visual(cmd: ActionCommand, target: ElementNode | None, mode: Mode) -> None:
            ann, caption = visual_for_command(cmd, target, mode)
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
        self.finished_result.emit(result)


class WindfallTrayApp(QObject):
    """Coordinates system tray, Command Center, live overlay, voice PTT, and global hooks."""

    killswitch_triggered = Signal(str)
    single_escape_triggered = Signal()
    summon_triggered = Signal()

    def __init__(self, app: QApplication, config: WindfallConfig) -> None:
        super().__init__()
        self.app = app
        self.config = config
        self._shutting_down = False
        self._active_run_mode: Mode | None = None
        self._confirming_pill = False
        self._run_files: list[Path] = []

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

        self.popover = CommandPopover(
            initial_mode=config.mode,
            provider_name=config.provider,
            auto_run_voice=config.auto_run_voice,
        )
        self.popover.run_requested.connect(self.start_task)
        self.popover.demo_requested.connect(self.run_demo)
        self.popover.tour_requested.connect(self.run_visual_tour)
        self.popover.stop_requested.connect(self.stop_task)
        self.popover.mode_changed.connect(self._on_mode_changed)
        self.popover.settings_requested.connect(self.open_settings)
        self.popover.hud_toggled.connect(self._on_hud_toggled)
        self.popover.mic_toggled.connect(self.toggle_voice)
        self.popover.auto_run_voice_toggled.connect(self._on_auto_run_voice_toggled)
        self.popover.telemetry_requested.connect(self.open_telemetry)
        self.popover.connect_detected_requested.connect(self._connect_detected_provider)
        self.popover.window_closed.connect(self.shutdown)

        self.tray = QSystemTrayIcon(make_tray_icon(), self)
        self.tray.setToolTip("Windfall Desktop Agent (Ctrl+Shift+Space)")
        menu = QMenu()
        act_open = QAction("Open Windfall (Ctrl+Shift+Space)", menu)
        act_open.triggered.connect(self.toggle_popover)
        act_tour = QAction("Run Visual Product Tour", menu)
        act_tour.triggered.connect(self.run_visual_tour)
        act_stop = QAction("Emergency Stop (Esc x2)", menu)
        act_stop.triggered.connect(self.stop_task)
        act_settings = QAction("Settings & Model Setup", menu)
        act_settings.triggered.connect(self.open_settings)
        act_quit = QAction("Quit Windfall", menu)
        act_quit.triggered.connect(self.shutdown)
        menu.addAction(act_open)
        menu.addAction(act_tour)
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
        self._detect_thread: QThread | None = None
        self._detect_worker: _StartupDetectWorker | None = None

        self._preload_recent_runs()
        if self.config.provider.startswith("fake:"):
            QTimer.singleShot(250, self._start_auto_detect)

    def _preload_recent_runs(self) -> None:
        if self.config.runs_dir and self.config.runs_dir.is_dir():
            files = sorted(
                self.config.runs_dir.glob("*.jsonl"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:15]
            for f in reversed(files):
                self._run_files.insert(0, f)
                self.popover.add_history(f"Recorded run · {f.name}")

    def _start_auto_detect(self) -> None:
        thread = QThread()
        worker = _StartupDetectWorker(self.config)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.detected.connect(self.popover.show_detected_model)
        worker.detected.connect(lambda _s, _l: thread.quit())
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._detect_thread = thread
        self._detect_worker = worker
        thread.start()

    def _connect_detected_provider(self, spec: str) -> None:
        self.config.provider = spec
        if self.config.mode == "dry-run":
            self.config.mode = "background"
            self.popover.mode_combo.setCurrentText("background")
        self._persist_config_safe()
        self.popover.set_provider_label(spec)
        self.popover.status_label.setText(
            f"Connected to {spec} in Background mode — ready to control apps live!"
        )

    def _persist_config_safe(self) -> None:
        try:
            save_config(self.config)
        except Exception:
            pass

    def _on_mode_changed(self, mode_str: str) -> None:
        self.config.mode = mode_str  # type: ignore[assignment]
        self._persist_config_safe()

    def _on_auto_run_voice_toggled(self, checked: bool) -> None:
        self.config.auto_run_voice = checked
        self._persist_config_safe()

    def _on_raw_user_takeover(self, source: str) -> None:
        if (
            self._active_run_mode == "drive"
            and self._worker_thread is not None
            and self._worker_thread.isRunning()
            and not self._confirming_pill
        ):
            self.killswitch.trigger(f"Paused: user took over ({source})")

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.toggle_popover()

    def _on_hud_toggled(self, visible: bool) -> None:
        if visible:
            self.overlay.show()
        elif not (self._worker_thread and self._worker_thread.isRunning()):
            self.overlay.hide()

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
        self.popover.set_provider_label(self.config.provider)

    def open_telemetry(self, row_index: int = 0) -> None:
        if not self._run_files:
            self.popover.status_label.setText(
                "Run a task or click 'Try Demo' first to inspect 6-clock telemetry."
            )
            return
        idx = max(0, min(len(self._run_files) - 1, int(row_index)))
        dlg = TelemetryDialog(self._run_files[idx], parent=self.popover)
        dlg.exec()

    def _handle_single_escape(self) -> None:
        self.overlay.clear_annotations()
        if (
            not (self._worker_thread and self._worker_thread.isRunning())
            and not self.popover.hud_cb.isChecked()
        ):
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
        if not self.popover.hud_cb.isChecked():
            QTimer.singleShot(1400, self._hide_overlay_if_idle)

    def _hide_overlay_if_idle(self) -> None:
        if (
            not (self._worker_thread and self._worker_thread.isRunning())
            and not (self._voice_thread and self._voice_thread.isRunning())
            and not self.popover.hud_cb.isChecked()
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
        self.popover.set_listening(
            True,
            "Listening... speak your command (press Send or Ctrl+Space when done)",
        )
        self.overlay.set_status("Listening", "Speak your command...")
        self.overlay.show()

    def _on_voice_level(self, level: float) -> None:
        bars = "▮" * max(1, int(round(level * 8)))
        self.popover.status_label.setText(f"Listening {bars}  (click Send or pause to transcribe)")

    def _on_voice_transcribing(self) -> None:
        self.popover.set_agent_state("Thinking")
        self.popover.status_label.setText(f"Transcribing speech via {self.config.stt}...")
        self.overlay.set_status("Thinking", "Transcribing voice...")

    def _on_voice_transcript(self, text: str) -> None:
        self.popover.set_listening(False)
        self.popover.goal_input.setText(text)
        if self.config.auto_run_voice:
            self.popover.steps_list.clear()
            self.start_task(text, self.popover.current_mode())
        else:
            self.popover.status_label.setText(f"Transcribed: {text!r} — press Run or Enter to execute.")
            self._hide_overlay_if_idle()

    def _on_voice_error(self, err: str) -> None:
        self.popover.set_listening(False, f"Voice error: {err}")
        self.popover.set_agent_state("Error")
        self.overlay.set_status("Error", err[:44])
        QTimer.singleShot(1800, self._hide_overlay_if_idle)

    def _clear_voice_worker(self) -> None:
        self._voice_thread = None
        self._voice_worker = None

    # --- Autonomous Task Execution ---

    def run_demo(self) -> None:
        demo_cfg = dataclasses.replace(self.config, provider="fake:demo", decider="heuristic")
        self._launch_worker("show me a dry run", "dry-run", demo_cfg)

    def run_visual_tour(self) -> None:
        tour_cfg = dataclasses.replace(self.config, provider="fake:tour", decider="heuristic")
        self._launch_worker("Interactive Windfall Visual Product Tour", "guide", tour_cfg)

    def start_task(self, goal: str, mode_str: str) -> None:
        mode: Mode = mode_str  # type: ignore[assignment]
        if self.config.provider.startswith("fake:") and mode in {"drive", "background"}:
            self.popover.status_label.setText(
                "Offline Demo cannot run live actions — connect LM Studio or an API key in Settings first!"
            )
            self.open_settings()
            if self.config.provider.startswith("fake:"):
                return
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
        self.popover.set_busy(True, f"Running ({mode}) · {cfg.provider}...")
        self.overlay.set_status("Thinking", goal[:44])
        self.overlay.show()

        thread = QThread()
        worker = BrainTaskWorker(goal, mode, cfg, self.killswitch)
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
        state: CompanionState = (
            "Done"
            if result.status == "done"
            else ("Stopped" if result.status == "stopped" else "Error")
        )
        self.popover.set_agent_state(state)
        self.overlay.set_status(state, result.summary[:44])
        detail = result.error if result.error else result.summary
        self.popover.set_busy(False, f"{result.status.upper()}: {detail}")
        if result.run_file is not None:
            self._run_files.insert(0, result.run_file)
        self.popover.add_history(f"[{result.status}] {result.summary}")

        if not self.popover.hud_cb.isChecked() and not self.overlay.annotations:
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
        for th in (self._voice_thread, self._worker_thread, self._detect_thread):
            if th is not None and th.isRunning():
                th.quit()
                th.wait(2000)
        self.overlay.hide()
        self.overlay.close()
        self.popover.hide()
        self.tray.hide()
        self.app.quit()


def launch_ui(config: WindfallConfig | None = None) -> int:
    """Start the Qt event loop for the Windfall system tray app."""
    ensure_dpi_aware()
    cfg = config or load_config()
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    tray_app = WindfallTrayApp(app, cfg)
    tray_app.popover.show()
    return int(app.exec())
