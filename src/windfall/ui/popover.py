"""Always-on-top, screenshot-invisible assistant window with live queueing and Hands-Free mic."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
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
from ..os_win.dpi import exclude_window_from_capture
from .theme import APP_STYLESHEET, STATE_COLORS, make_mic_icon, make_orb_pixmap

_QUICK_PROVIDERS: list[tuple[str, str, str, bool]] = [
    ("gemini", "Google Gemini (Free & Fast — Recommended)", "gemini:gemini-flash-lite-latest", True),
    ("openai", "OpenAI (GPT-4.1 Mini)", "openai:gpt-4.1-mini", True),
    ("anthropic", "Anthropic Claude", "anthropic:claude-sonnet-4-20250514", True),
    ("openrouter", "OpenRouter", "openrouter:google/gemini-2.5-flash", True),
    ("lmstudio", "LM Studio (Local Server — 127.0.0.1:1234)", "lmstudio:qwen/qwen3.5-9b", False),
    ("ollama", "Ollama (Local Server — 127.0.0.1:11434)", "ollama:qwen2.5vl:7b", False),
]


class CommandPopover(QWidget):
    """Minimal, always-available Windows AI assistant window."""

    run_requested = Signal(str, str)
    stop_requested = Signal()
    settings_requested = Signal()
    mic_toggled = Signal()
    continuous_mic_toggled = Signal(bool)
    quick_connect_requested = Signal(str, str, str)
    window_closed = Signal()

    def __init__(
        self,
        initial_mode: str = "auto",
        provider_name: str = "",
        *,
        is_configured: bool = False,
        always_on_top: bool = True,
        continuous_voice: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Windfall")
        self.setMinimumSize(540, 440)
        if always_on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setStyleSheet(APP_STYLESHEET)
        self._saved_pos: QPoint | None = None
        self._is_docked = False
        self._mic_active = False
        self._busy = False
        self._configured = is_configured
        self._affinity_applied = False
        self._mode = initial_mode or "auto"
        self._active_provider = provider_name

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        # 1. Clean Top Header
        header = QHBoxLayout()
        header.setSpacing(8)

        self.state_orb = QLabel()
        self.state_orb.setPixmap(make_orb_pixmap(STATE_COLORS["Idle"], 16))
        header.addWidget(self.state_orb)

        title = QLabel("Windfall")
        title.setObjectName("brandTitle")
        header.addWidget(title)

        header.addStretch()

        self.live_mic_btn = QPushButton("Hands-Free: OFF")
        self.live_mic_btn.setObjectName("modeSeg")
        self.live_mic_btn.setCheckable(True)
        self.live_mic_btn.setChecked(continuous_voice)
        self.live_mic_btn.setToolTip(
            "Keep microphone continuously listening so you can speak commands or follow-ups anytime"
        )
        self.live_mic_btn.toggled.connect(self._on_live_mic_toggled)
        header.addWidget(self.live_mic_btn)

        self.provider_pill_btn = QPushButton("")
        self.provider_pill_btn.setObjectName("providerPill")
        self.provider_pill_btn.setToolTip("Change AI model or API key")
        self.provider_pill_btn.clicked.connect(self.settings_requested.emit)
        header.addWidget(self.provider_pill_btn)

        self.hide_btn = QPushButton("Tray")
        self.hide_btn.setObjectName("secondary")
        self.hide_btn.setToolTip("Minimize to System Tray (Ctrl+Shift+Space to summon)")
        self.hide_btn.clicked.connect(self.hide)
        header.addWidget(self.hide_btn)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setObjectName("secondary")
        self.settings_btn.clicked.connect(self.settings_requested.emit)
        header.addWidget(self.settings_btn)
        root.addLayout(header)

        # 2. First-Run "Connect Your AI" Setup Card
        self.setup_card = QFrame()
        self.setup_card.setObjectName("banner")
        sc_layout = QVBoxLayout(self.setup_card)
        sc_layout.setContentsMargins(14, 12, 14, 12)
        sc_layout.setSpacing(8)

        sc_top = QHBoxLayout()
        sc_title = QLabel("Connect Your AI to Get Started")
        sc_title.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #f8fafc;")
        sc_top.addWidget(sc_title)
        sc_top.addStretch()

        self.get_gemini_key_btn = QPushButton("Get Free Gemini Key ↗")
        self.get_gemini_key_btn.setObjectName("secondary")
        self.get_gemini_key_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://aistudio.google.com/apikey"))
        )
        sc_top.addWidget(self.get_gemini_key_btn)
        sc_layout.addLayout(sc_top)

        sc_sub = QLabel(
            "Paste your free Google Gemini API key below (stored securely in Windows Credential Manager)."
        )
        sc_sub.setObjectName("muted")
        sc_sub.setWordWrap(True)
        sc_layout.addWidget(sc_sub)

        self.setup_provider_combo = QComboBox()
        for vendor_id, label, spec, needs_key in _QUICK_PROVIDERS:
            self.setup_provider_combo.addItem(label, (vendor_id, spec, needs_key))
        self.setup_provider_combo.currentIndexChanged.connect(self._on_setup_provider_changed)
        sc_layout.addWidget(self.setup_provider_combo)

        key_row = QHBoxLayout()
        self.setup_key_input = QLineEdit()
        self.setup_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.setup_key_input.setPlaceholderText("Paste API key here...")
        self.setup_key_input.returnPressed.connect(self._emit_quick_connect)
        key_row.addWidget(self.setup_key_input, stretch=1)

        self.setup_connect_btn = QPushButton("Connect & Start")
        self.setup_connect_btn.clicked.connect(self._emit_quick_connect)
        key_row.addWidget(self.setup_connect_btn)
        sc_layout.addLayout(key_row)
        root.addWidget(self.setup_card)

        # 3. Clean Activity & Response Feed
        self.steps_list = QListWidget()
        root.addWidget(self.steps_list, stretch=1)

        # 4. Status Line
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: #38bdf8; font-size: 11.5px; font-weight: 600;")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        # 5. Always-Active Input + Voice + Send/Stop Bar
        input_card = QFrame()
        input_card.setObjectName("card")
        ic_layout = QHBoxLayout(input_card)
        ic_layout.setContentsMargins(10, 8, 10, 8)
        ic_layout.setSpacing(6)

        self.goal_input = QLineEdit()
        self.goal_input.setObjectName("commandInput")
        self.goal_input.setPlaceholderText("Type a command (you can also add follow-ups while working)...")
        self.goal_input.returnPressed.connect(self._emit_run)
        ic_layout.addWidget(self.goal_input, stretch=1)

        self.mic_btn = QPushButton("Speak")
        self.mic_btn.setObjectName("mic")
        self.mic_btn.setIcon(make_mic_icon("#38bdf8"))
        self.mic_btn.setToolTip("Speak a single command (Ctrl+Space)")
        self.mic_btn.clicked.connect(self.mic_toggled.emit)
        ic_layout.addWidget(self.mic_btn)

        self.run_btn = QPushButton("Send")
        self.run_btn.clicked.connect(self._emit_run)
        ic_layout.addWidget(self.run_btn)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_requested.emit)
        ic_layout.addWidget(self.stop_btn)
        root.addWidget(input_card)

        footer = QLabel(
            "Always on top & hidden from AI screenshots · Summon: Ctrl+Shift+Space · Stop: Esc × 2"
        )
        footer.setObjectName("muted")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(footer)

        self._voice_shortcut = QShortcut(QKeySequence("Ctrl+Space"), self)
        self._voice_shortcut.activated.connect(self.mic_toggled.emit)

        self._update_live_mic_label(continuous_voice)
        self.set_configured_state(is_configured, provider_name)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._affinity_applied:
            try:
                # Hide Windfall's window from screenshots so staying on top never occludes AI vision!
                exclude_window_from_capture(int(self.winId()), exclude=True)
                self._affinity_applied = True
            except Exception:
                pass

    def set_always_on_top(self, enabled: bool) -> None:
        was_visible = self.isVisible()
        self._affinity_applied = False
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()

    def _update_live_mic_label(self, enabled: bool) -> None:
        self.live_mic_btn.setText("● Hands-Free: ON" if enabled else "Hands-Free: OFF")

    def _on_live_mic_toggled(self, checked: bool) -> None:
        self._update_live_mic_label(checked)
        self.continuous_mic_toggled.emit(checked)

    def _on_setup_provider_changed(self) -> None:
        data = self.setup_provider_combo.currentData()
        if not data:
            return
        vendor_id, _spec, needs_key = data
        self.setup_key_input.setVisible(bool(needs_key))
        self.get_gemini_key_btn.setVisible(vendor_id == "gemini")

    def _emit_quick_connect(self) -> None:
        data = self.setup_provider_combo.currentData()
        if not data:
            return
        vendor_id, spec, needs_key = data
        key = self.setup_key_input.text().strip()
        if needs_key and not key:
            self.status_label.setText(f"Paste your {vendor_id.title()} API key above to connect.")
            self.setup_key_input.setFocus()
            return
        self.setup_key_input.clear()
        self.quick_connect_requested.emit(vendor_id, key, spec)

    def set_configured_state(self, configured: bool, provider: str = "") -> None:
        self._configured = configured
        self._active_provider = provider
        self.setup_card.setVisible(not configured)
        self.goal_input.setEnabled(configured)
        self.run_btn.setEnabled(configured)
        self.mic_btn.setEnabled(configured)
        self.live_mic_btn.setEnabled(configured)
        if configured and provider:
            self.provider_pill_btn.setText(f"● {provider}")
            if not self._busy:
                self.status_label.setText("Ready — type or speak any task.")
            self.goal_input.setFocus()
        else:
            self.provider_pill_btn.setText("● Setup Required")
            self.status_label.setText("Connect your AI key above to begin.")

    def set_provider_label(self, provider: str, *, configured: bool = True) -> None:
        self.set_configured_state(configured and bool(provider), provider)

    def set_agent_state(self, state: str) -> None:
        col = STATE_COLORS.get(state, "#38bdf8")
        self.state_orb.setPixmap(make_orb_pixmap(col, 16))

    def set_listening(self, active: bool, status_msg: str = "") -> None:
        self._mic_active = active
        self.mic_btn.setObjectName("micActive" if active else "mic")
        self.mic_btn.setText("Done" if active else "Speak")
        self.mic_btn.setIcon(make_mic_icon("#ffffff" if active else "#38bdf8"))
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        self.set_agent_state("Listening" if active else ("Working" if self._busy else "Idle"))
        if status_msg:
            self.status_label.setText(status_msg)

    def set_docked(self, docked: bool) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        if docked and not self._is_docked:
            self._saved_pos = self.pos()
            avail = screen.availableGeometry()
            x = max(avail.left() + 12, avail.right() - self.width() - 14)
            y = max(avail.top() + 12, avail.bottom() - self.height() - 14)
            self.move(x, y)
            self._is_docked = True
        elif not docked and self._is_docked:
            if self._saved_pos is not None:
                self.move(self._saved_pos)
            self._is_docked = False

    def current_mode(self) -> str:
        return self._mode

    def _emit_run(self) -> None:
        goal = self.goal_input.text().strip()
        if not goal:
            self.status_label.setText("Enter a task below or click Speak.")
            self.goal_input.setFocus()
            return
        self.goal_input.clear()
        self.run_requested.emit(goal, self._mode)

    def append_user_goal(self, goal: str, *, chained: bool = False) -> None:
        prefix = "You (+follow-up):" if chained else "You:"
        item = QListWidgetItem(f"{prefix} {goal}")
        item.setForeground(QColor("#38bdf8" if chained else "#f8fafc"))
        self.steps_list.addItem(item)
        self.steps_list.scrollToBottom()

    def append_step(self, text: str) -> None:
        item = QListWidgetItem(text)
        item.setForeground(QColor("#cbd5e1"))
        self.steps_list.addItem(item)
        self.steps_list.scrollToBottom()

    def append_step_timing(self, t: ActionTiming, friendly_desc: str = "") -> None:
        label = friendly_desc or t.command
        if t.ok:
            item = QListWidgetItem(f"  → {label}")
            item.setForeground(QColor("#94a3b8"))
        elif t.decision == "confirm":
            item = QListWidgetItem(f"  ⚠ Confirmation required: {t.error or label}")
            item.setForeground(QColor("#fbbf24"))
        else:
            item = QListWidgetItem(f"  ✕ {label} — {t.error or 'failed'}")
            item.setForeground(QColor("#f87171"))
        self.steps_list.addItem(item)
        self.steps_list.scrollToBottom()

    def append_final_outcome(self, ok: bool, summary: str) -> None:
        prefix = "✓ Windfall:" if ok else "✕ Stopped:"
        item = QListWidgetItem(f"{prefix} {summary}")
        item.setForeground(QColor("#34d399" if ok else "#f87171"))
        self.steps_list.addItem(item)
        self.steps_list.scrollToBottom()

    def set_busy(self, busy: bool, status_text: str = "") -> None:
        self._busy = busy
        # Keep input, Send, and Mic ENABLED while busy so the user can chain follow-up instructions!
        if self._configured:
            self.goal_input.setEnabled(True)
            self.run_btn.setEnabled(True)
            self.mic_btn.setEnabled(True)
        self.run_btn.setText("+ Add" if busy else "Send")
        self.goal_input.setPlaceholderText(
            "Add a follow-up step while Windfall works (e.g. 'then open Library')..."
            if busy
            else "Type a command (or toggle Hands-Free above to just talk)..."
        )
        self.stop_btn.setEnabled(busy)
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
