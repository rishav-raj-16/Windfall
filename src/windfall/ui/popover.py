"""Obsidian Glass-Dark Command Center with segmented modes, voice, starter chips, and timeline."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.telemetry import ActionTiming
from .theme import APP_STYLESHEET, STATE_COLORS, make_mic_icon, make_orb_pixmap

_MODE_SPECS: list[tuple[str, str, str]] = [
    ("dry-run", "Preview", "Simulates and validates every action safely without touching mouse/keyboard."),
    ("background", "Background", "Drives Windows apps via UIA in the background without moving your cursor."),
    ("guide", "Guide", "Draws glowing visual callouts and target boxes on your screen to guide you."),
    ("drive", "Drive", "Full autonomous control: launches apps, clicks, types, and uses shortcuts."),
]


class CommandPopover(QWidget):
    """Pitch-ready desktop Command Center for Windfall."""

    run_requested = Signal(str, str)
    demo_requested = Signal()
    tour_requested = Signal()
    stop_requested = Signal()
    mode_changed = Signal(str)
    settings_requested = Signal()
    hud_toggled = Signal(bool)
    mic_toggled = Signal()
    auto_run_voice_toggled = Signal(bool)
    telemetry_requested = Signal(int)
    connect_detected_requested = Signal(str)
    window_closed = Signal()

    def __init__(
        self,
        initial_mode: str = "dry-run",
        provider_name: str = "fake:demo",
        *,
        auto_run_voice: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Windfall — Windows Desktop AI Agent")
        self.setMinimumSize(650, 560)
        self.setStyleSheet(APP_STYLESHEET)
        self._saved_pos: QPoint | None = None
        self._is_docked = False
        self._mic_active = False
        self._detected_spec: str = ""
        self._active_provider: str = provider_name

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 1. Top Brand & Connection Header
        header = QHBoxLayout()
        header.setSpacing(8)

        self.state_orb = QLabel()
        self.state_orb.setPixmap(make_orb_pixmap(STATE_COLORS["Idle"], 16))
        header.addWidget(self.state_orb)

        brand_col = QVBoxLayout()
        brand_col.setSpacing(1)
        title = QLabel("Windfall")
        title.setObjectName("brandTitle")
        brand_col.addWidget(title)
        sub = QLabel("Windows Native Computer-Use Agent ")
        sub.setObjectName("brandSub")
        brand_col.addWidget(sub)
        header.addLayout(brand_col)

        header.addStretch()

        self.provider_pill_btn = QPushButton("")
        self.provider_pill_btn.setObjectName("providerPill")
        self.provider_pill_btn.setToolTip("Click to configure AI model or API keys")
        self.provider_pill_btn.clicked.connect(self.settings_requested.emit)
        header.addWidget(self.provider_pill_btn)

        self.hud_cb = QCheckBox("HUD")
        self.hud_cb.setToolTip("Keep top-right companion status badge visible while idle")
        self.hud_cb.setChecked(False)
        self.hud_cb.toggled.connect(self.hud_toggled.emit)
        header.addWidget(self.hud_cb)

        self.hide_btn = QPushButton("Tray")
        self.hide_btn.setObjectName("secondary")
        self.hide_btn.setToolTip("Hide to System Tray (Summon anytime with Ctrl+Shift+Space)")
        self.hide_btn.clicked.connect(self.hide)
        header.addWidget(self.hide_btn)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setObjectName("secondary")
        self.settings_btn.clicked.connect(self.settings_requested.emit)
        header.addWidget(self.settings_btn)
        root.addLayout(header)

        # Hidden legacy label kept in sync for programmatic inspection
        self.provider_label = QLabel("")
        self.provider_label.setVisible(False)
        self.set_provider_label(provider_name)

        # 2. Smart Auto-Detected Model Banner (hidden until a live server/key is detected)
        self.onboarding_banner = QFrame()
        self.onboarding_banner.setObjectName("banner")
        self.onboarding_banner.setVisible(False)
        ob_row = QHBoxLayout(self.onboarding_banner)
        ob_row.setContentsMargins(12, 8, 12, 8)
        self.onboarding_label = QLabel("")
        self.onboarding_label.setStyleSheet("color: #e0f2fe; font-weight: 600;")
        ob_row.addWidget(self.onboarding_label, stretch=1)
        self.connect_detected_btn = QPushButton("Connect in 1 Click")
        self.connect_detected_btn.clicked.connect(self._on_connect_detected)
        ob_row.addWidget(self.connect_detected_btn)
        root.addWidget(self.onboarding_banner)

        # 3. Segmented Mode Card
        mode_card = QFrame()
        mode_card.setObjectName("card")
        mc_layout = QVBoxLayout(mode_card)
        mc_layout.setContentsMargins(12, 10, 12, 10)
        mc_layout.setSpacing(6)

        seg_row = QHBoxLayout()
        seg_row.setSpacing(6)
        self._mode_buttons: dict[str, QPushButton] = {}
        for mode_id, label, tooltip in _MODE_SPECS:
            btn = QPushButton(label)
            btn.setObjectName("modeSeg")
            btn.setCheckable(True)
            btn.setToolTip(tooltip)
            btn.clicked.connect(lambda _checked=False, m=mode_id: self.mode_combo.setCurrentText(m))
            self._mode_buttons[mode_id] = btn
            seg_row.addWidget(btn, stretch=1)

        self.allow_drive_cb = QCheckBox("Allow Drive mode ")
        self.allow_drive_cb.setToolTip(
            "Safety interlock required before activating real mouse/keyboard Drive"
        )
        self.allow_drive_cb.setChecked(initial_mode == "drive")
        self.allow_drive_cb.toggled.connect(self._on_drive_consent_changed)
        seg_row.addWidget(self.allow_drive_cb)
        mc_layout.addLayout(seg_row)

        # Keep QComboBox synced for accessibility and programmatic callers/tests
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["dry-run", "background", "drive", "guide"])
        self.mode_combo.setVisible(False)
        idx = self.mode_combo.findText(initial_mode)
        if idx >= 0:
            self.mode_combo.setCurrentIndex(idx)
        self.mode_combo.currentTextChanged.connect(self._on_mode_selected)

        self.mode_desc_label = QLabel("")
        self.mode_desc_label.setObjectName("muted")
        mc_layout.addWidget(self.mode_desc_label)
        root.addWidget(mode_card)
        self._sync_mode_buttons(self.mode_combo.currentText())

        # 4. Command & Push-to-Talk Voice Bar
        cmd_card = QFrame()
        cmd_card.setObjectName("card")
        cc_layout = QVBoxLayout(cmd_card)
        cc_layout.setContentsMargins(12, 10, 12, 10)
        cc_layout.setSpacing(8)

        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self.goal_input = QLineEdit()
        self.goal_input.setObjectName("commandInput")
        self.goal_input.setPlaceholderText("Ask Windfall to do anything on Windows...")
        self.goal_input.returnPressed.connect(self._emit_run)
        input_row.addWidget(self.goal_input, stretch=1)

        self.mic_btn = QPushButton("Speak")
        self.mic_btn.setObjectName("mic")
        self.mic_btn.setIcon(make_mic_icon("#38bdf8"))
        self.mic_btn.setToolTip("Push-to-Talk Voice Command (Ctrl+Space)")
        self.mic_btn.clicked.connect(self.mic_toggled.emit)
        input_row.addWidget(self.mic_btn)

        self.run_btn = QPushButton("Run")
        self.run_btn.clicked.connect(self._emit_run)
        input_row.addWidget(self.run_btn)

        self.demo_btn = QPushButton("Try Demo")
        self.demo_btn.setObjectName("demo")
        self.demo_btn.clicked.connect(self._emit_demo)
        input_row.addWidget(self.demo_btn)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.clicked.connect(self.stop_requested.emit)
        input_row.addWidget(self.stop_btn)
        cc_layout.addLayout(input_row)

        # Quick-Pitch Starter Chips
        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        chips_lbl = QLabel("Quick Pitch:")
        chips_lbl.setObjectName("muted")
        chips_row.addWidget(chips_lbl)

        self.tour_chip = QPushButton("Visual Tour")
        self.tour_chip.setObjectName("chip")
        self.tour_chip.setToolTip("Draws live glowing target reticles and captions on your screen")
        self.tour_chip.clicked.connect(self._emit_tour)
        chips_row.addWidget(self.tour_chip)

        calc_chip = QPushButton("Calc: 25 x 48")
        calc_chip.setObjectName("chip")
        calc_chip.clicked.connect(lambda: self._apply_starter("Open Calculator and multiply 25 by 48"))
        chips_row.addWidget(calc_chip)

        note_chip = QPushButton("Notepad Note")
        note_chip.setObjectName("chip")
        note_chip.clicked.connect(
            lambda: self._apply_starter("Open Notepad and type Windfall Live Windows Agent")
        )
        chips_row.addWidget(note_chip)

        guide_chip = QPushButton("Guide: Taskbar")
        guide_chip.setObjectName("chip")
        guide_chip.clicked.connect(self._apply_guide_starter)
        chips_row.addWidget(guide_chip)
        chips_row.addStretch()

        self.auto_run_voice_cb = QCheckBox("Auto-run voice ")
        self.auto_run_voice_cb.setChecked(auto_run_voice)
        self.auto_run_voice_cb.toggled.connect(self.auto_run_voice_toggled.emit)
        chips_row.addWidget(self.auto_run_voice_cb)
        cc_layout.addLayout(chips_row)

        self.status_label = QLabel(
            "Ready — type a goal, click 'Try Demo' / 'Visual Tour', or press Ctrl+Space to speak"
        )
        self.status_label.setStyleSheet("color: #38bdf8; font-size: 11.5px; font-weight: 600;")
        cc_layout.addWidget(self.status_label)
        root.addWidget(cmd_card)

        # 5. Live Execution Timeline
        steps_hdr = QHBoxLayout()
        st_lbl = QLabel("LIVE EXECUTION TIMELINE")
        st_lbl.setObjectName("sectionTitle")
        steps_hdr.addWidget(st_lbl)
        steps_hdr.addStretch()

        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("secondary")
        clear_btn.clicked.connect(self._clear_steps)
        steps_hdr.addWidget(clear_btn)
        root.addLayout(steps_hdr)

        self.steps_list = QListWidget()
        root.addWidget(self.steps_list, stretch=3)

        # 6. Recent Runs & 6-Clock Telemetry Inspector
        hist_hdr = QHBoxLayout()
        hi_lbl = QLabel("RECENT TASKS & TELEMETRY")
        hi_lbl.setObjectName("sectionTitle")
        hist_hdr.addWidget(hi_lbl)
        hist_hdr.addStretch()

        self.telemetry_btn = QPushButton("Inspect 6-Clock Telemetry")
        self.telemetry_btn.setObjectName("secondary")
        self.telemetry_btn.clicked.connect(self._emit_telemetry_request)
        hist_hdr.addWidget(self.telemetry_btn)
        root.addLayout(hist_hdr)

        self.history_list = QListWidget()
        self.history_list.itemDoubleClicked.connect(lambda _it: self._emit_telemetry_request())
        root.addWidget(self.history_list, stretch=2)

        footer = QLabel(
            "Global Summon: Ctrl+Shift+Space   ·   Clear Overlay: Esc   ·   Emergency Stop: Esc x2"
        )
        footer.setObjectName("muted")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(footer)

        self._voice_shortcut = QShortcut(QKeySequence("Ctrl+Space"), self)
        self._voice_shortcut.activated.connect(self.mic_toggled.emit)

    def set_agent_state(self, state: str) -> None:
        col = STATE_COLORS.get(state, "#38bdf8")
        self.state_orb.setPixmap(make_orb_pixmap(col, 16))

    def set_provider_label(self, provider: str) -> None:
        self._active_provider = provider
        is_fake = provider.startswith("fake:")
        suffix = " (offline scripted preview)" if is_fake else ""
        self.provider_label.setText(f"Provider: {provider}{suffix}")
        pill_txt = f"● Offline Demo ({provider})" if is_fake else f"● {provider}"
        self.provider_pill_btn.setText(pill_txt)
        if not is_fake and hasattr(self, "onboarding_banner"):
            self.onboarding_banner.setVisible(False)

    def show_detected_model(self, spec: str, friendly_label: str) -> None:
        self._detected_spec = spec
        if self._active_provider.startswith("fake:"):
            self.onboarding_label.setText(f"Live AI model detected: {friendly_label}")
            self.onboarding_banner.setVisible(True)

    def _on_connect_detected(self) -> None:
        if self._detected_spec:
            self.connect_detected_requested.emit(self._detected_spec)
            self.onboarding_banner.setVisible(False)

    def set_listening(self, active: bool, status_msg: str = "") -> None:
        self._mic_active = active
        self.mic_btn.setObjectName("micActive" if active else "mic")
        self.mic_btn.setText("Send" if active else "Speak")
        self.mic_btn.setIcon(make_mic_icon("#ffffff" if active else "#38bdf8"))
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        self.set_agent_state("Listening" if active else "Idle")
        if status_msg:
            self.status_label.setText(status_msg)

    def set_docked(self, docked: bool) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        if docked and not self._is_docked:
            self._saved_pos = self.pos()
            avail = screen.availableGeometry()
            x = max(avail.left() + 12, avail.right() - self.width() - 16)
            y = max(avail.top() + 12, avail.bottom() - self.height() - 16)
            self.move(x, y)
            self._is_docked = True
        elif not docked and self._is_docked:
            if self._saved_pos is not None:
                self.move(self._saved_pos)
            self._is_docked = False

    def current_mode(self) -> str:
        return self.mode_combo.currentText()

    def _sync_mode_buttons(self, active_mode: str) -> None:
        for mode_id, btn in self._mode_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(mode_id == active_mode)
            btn.blockSignals(False)
        for mode_id, _lbl, desc in _MODE_SPECS:
            if mode_id == active_mode:
                self.mode_desc_label.setText(desc)
                break

    def _on_mode_selected(self, mode: str) -> None:
        if mode == "drive" and not self.allow_drive_cb.isChecked():
            self.status_label.setText("Check 'Allow Drive mode' first to arm real mouse & keyboard control.")
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentText("dry-run")
            self.mode_combo.blockSignals(False)
            self._sync_mode_buttons("dry-run")
            self.mode_changed.emit("dry-run")
            return
        self._sync_mode_buttons(mode)
        self.status_label.setText(f"Mode set to {mode}")
        self.mode_changed.emit(mode)

    def _on_drive_consent_changed(self, checked: bool) -> None:
        if not checked and self.mode_combo.currentText() == "drive":
            self.mode_combo.setCurrentText("dry-run")

    def _apply_starter(self, prompt: str) -> None:
        self.goal_input.setText(prompt)
        self.goal_input.setFocus()
        if self._active_provider.startswith("fake:"):
            self.status_label.setText(
                "Prompt loaded — click the top Model Pill (or Settings) to connect LM Studio or Gemini!"
            )
        else:
            self.status_label.setText("Starter loaded — press Enter or click Run to execute.")

    def _apply_guide_starter(self) -> None:
        self.mode_combo.setCurrentText("guide")
        self._apply_starter("Point out the Start button and Taskbar search bar on my screen")

    def _emit_run(self) -> None:
        goal = self.goal_input.text().strip()
        if not goal:
            self.status_label.setText("Type a goal above, click 'Try Demo', or press Speak.")
            self.goal_input.setFocus()
            return
        self.steps_list.clear()
        self.run_requested.emit(goal, self.current_mode())

    def _emit_demo(self) -> None:
        self.goal_input.setText("show me a dry run")
        self.mode_combo.setCurrentText("dry-run")
        self.steps_list.clear()
        self.demo_requested.emit()

    def _emit_tour(self) -> None:
        self.goal_input.setText("Interactive Windfall Visual Product Tour")
        self.mode_combo.setCurrentText("guide")
        self.steps_list.clear()
        self.tour_requested.emit()

    def _clear_steps(self) -> None:
        self.steps_list.clear()

    def _emit_telemetry_request(self) -> None:
        row = self.history_list.currentRow()
        self.telemetry_requested.emit(row if row >= 0 else 0)

    def append_step(self, text: str) -> None:
        item = QListWidgetItem(text)
        if "ERR:" in text or "Blocked" in text or "deny" in text:
            item.setForeground(QColor("#f87171"))
        elif "confirm" in text.lower():
            item.setForeground(QColor("#fbbf24"))
        else:
            item.setForeground(QColor("#e2e8f0"))
        self.steps_list.addItem(item)
        self.steps_list.scrollToBottom()

    def append_step_timing(self, t: ActionTiming, friendly_desc: str = "") -> None:
        icon = "✓" if t.ok else ("⚠" if t.decision == "confirm" else "✕")
        total_ms = t.dispatch_ms + t.react_ms + t.verify_ms
        label = friendly_desc or t.command
        via_tag = t.via.upper()
        detail_err = f"  —  {t.error}" if (not t.ok and t.error) else ""
        line = f"{icon}  [{t.turn}.{t.step}]  {label}   ·   {via_tag}   ({total_ms:.0f} ms){detail_err}"
        item = QListWidgetItem(line)
        if t.ok:
            item.setForeground(QColor("#34d399" if t.via not in {"dry-run", "noop"} else "#38bdf8"))
        elif t.decision == "confirm":
            item.setForeground(QColor("#fbbf24"))
        else:
            item.setForeground(QColor("#f87171"))
        self.steps_list.addItem(item)
        self.steps_list.scrollToBottom()

    def add_history(self, summary: str) -> None:
        self.history_list.insertItem(0, summary)
        if self.history_list.count() > 30:
            self.history_list.takeItem(30)

    def set_busy(self, busy: bool, status_text: str = "") -> None:
        self.run_btn.setEnabled(not busy)
        self.demo_btn.setEnabled(not busy)
        self.tour_chip.setEnabled(not busy)
        if not self._mic_active:
            self.mic_btn.setEnabled(not busy)
        if status_text:
            self.status_label.setText(status_text)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.goal_input.clearFocus()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.window_closed.emit()
        super().closeEvent(event)
