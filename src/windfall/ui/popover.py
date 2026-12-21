"""Frameless top-center Skydive floating glass pill with living orb, inline morphing, and drawer."""

from __future__ import annotations

import asyncio

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QThread, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.config import WindfallConfig
from ..core.telemetry import ActionTiming
from ..os_win.dpi import exclude_window_from_capture
from ..providers.discovery import ProbeResult, probe_provider_endpoint
from .orb_widget import LivingOrbWidget, MiniWaveformWidget
from .theme import (
    STATE_COLORS,
    make_chevron_icon,
    make_handsfree_icon,
    make_mic_icon,
    make_speaker_icon,
    make_stop_icon,
)

_QUICK_PROVIDERS: list[tuple[str, str, str, bool]] = [
    ("gemini", "Google Gemini (Free Tier Available)", "gemini:gemini-4-helium", True),
    ("nvidia", "NVIDIA NIM (build.nvidia.com)", "nvidia:meta/llama-3.2-90b-vision-instruct", True),
    ("openai", "OpenAI", "openai:gpt-4.1-mini", True),
    ("anthropic", "Anthropic Claude", "anthropic:claude-sonnet-4-20250514", True),
    ("openrouter", "OpenRouter", "openrouter:google/gemini-2.5-flash", True),
    ("lmstudio", "LM Studio (Local Server — 127.0.0.1:1234)", "lmstudio:local", False),
    ("ollama", "Ollama (Local Server — 127.0.0.1:11434)", "ollama:local", False),
]


class _QuickProbeWorker(QObject):
    finished = Signal(object)

    def __init__(self, vendor: str, api_key: str) -> None:
        super().__init__()
        self.vendor = vendor
        self.api_key = api_key

    def run(self) -> None:
        res = asyncio.run(
            probe_provider_endpoint(
                self.vendor,
                WindfallConfig(),
                api_key_override=self.api_key or None,
            )
        )
        self.finished.emit(res)

_PILL_STYLESHEET = """
QWidget {
    color: #f8fafc;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
}
QFrame#pillBar {
    background: transparent;
}
QFrame#drawerPanel {
    background-color: rgba(10, 15, 29, 238);
    border: 1px solid rgba(56, 189, 248, 70);
    border-radius: 18px;
}
QFrame#banner {
    background-color: rgba(17, 30, 56, 235);
    border: 1px solid #0284c7;
    border-radius: 12px;
}
QLabel {
    background: transparent;
}
QLabel#pillStatus {
    font-size: 12.5px;
    font-weight: 600;
    color: #e2e8f0;
}
QLabel#muted {
    font-size: 11px;
    color: #94a3b8;
}
QLineEdit {
    background-color: rgba(20, 31, 56, 220);
    border: 1px solid rgba(56, 189, 248, 95);
    border-radius: 14px;
    padding: 5px 12px;
    color: #f8fafc;
    font-size: 12.5px;
}
QLineEdit:focus {
    border: 1.5px solid #38bdf8;
    background-color: rgba(23, 37, 68, 245);
}
QComboBox {
    background-color: #141f38;
    border: 1px solid #263656;
    border-radius: 8px;
    padding: 6px 10px;
    color: #f8fafc;
}
QListWidget {
    background-color: rgba(8, 13, 25, 200);
    border: 1px solid rgba(38, 54, 86, 150);
    border-radius: 11px;
    padding: 5px;
    outline: none;
}
QListWidget::item {
    padding: 5px 8px;
    border-radius: 6px;
}
QPushButton {
    background-color: #0284c7;
    color: #ffffff;
    font-weight: 600;
    border: 1px solid #38bdf8;
    border-radius: 13px;
    padding: 5px 12px;
}
QPushButton:hover {
    background-color: #0369a1;
}
QPushButton#iconCircle {
    background-color: rgba(23, 35, 62, 210);
    border: 1px solid rgba(56, 189, 248, 55);
    border-radius: 15px;
    padding: 0px;
}
QPushButton#iconCircle:hover {
    background-color: rgba(32, 49, 86, 240);
    border-color: #38bdf8;
}
QPushButton#iconCircle:checked {
    background-color: rgba(2, 132, 199, 225);
    border: 1px solid #00e5ff;
}
QPushButton#micActive {
    background-color: #e11d48;
    border: 1px solid #fb7185;
    border-radius: 15px;
    padding: 0px;
}
QPushButton#stopCircle {
    background-color: #dc2626;
    border: 1px solid #f87171;
    border-radius: 15px;
    padding: 0px;
}
QPushButton#stopCircle:hover {
    background-color: #b91c1c;
}
QPushButton#secondary {
    background-color: rgba(23, 34, 59, 220);
    border: 1px solid #28395c;
    border-radius: 10px;
    color: #cbd5e1;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 10px;
}
QPushButton#secondary:hover {
    background-color: #1f2e4d;
    border-color: #38bdf8;
    color: #ffffff;
}
QPushButton#providerPill {
    background-color: rgba(19, 32, 56, 225);
    border: 1px solid #294066;
    border-radius: 11px;
    color: #38bdf8;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 10px;
}
QPushButton#providerPill:hover {
    border-color: #00e5ff;
}
"""


class _ClickableStatusLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class _PaintedPillBar(QFrame):
    """Custom-painted smoked-glass capsule with glowing state hairline border."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("pillBar")
        self.setFixedHeight(62)
        self._accent = QColor("#38bdf8")

    def set_accent(self, hex_color: str) -> None:
        self._accent = QColor(hex_color)
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)

        # Outer subtle state glow + dark smoked glass fill
        glow = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 68)
        p.setPen(QPen(glow, 3.0))
        p.setBrush(QColor(8, 13, 26, 236))
        p.drawRoundedRect(r, 30.0, 30.0)

        border = QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 175)
        p.setPen(QPen(border, 1.3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 30.0, 30.0)
        p.end()


class CommandPopover(QWidget):
    """Skydive-style floating top-center ambient pill bar with living orb and glass drawer."""

    run_requested = Signal(str, str)
    stop_requested = Signal()
    settings_requested = Signal()
    mic_toggled = Signal()
    continuous_mic_toggled = Signal(bool)
    voice_reply_toggled = Signal(bool)
    quick_connect_requested = Signal(str, str, str)
    hide_requested = Signal()
    quit_requested = Signal()
    window_closed = Signal()

    PILL_WIDTH = 590
    COLLAPSED_HEIGHT = 70
    EXPANDED_HEIGHT = 410

    def __init__(
        self,
        initial_mode: str = "auto",
        provider_name: str = "",
        *,
        is_configured: bool = False,
        always_on_top: bool = True,
        continuous_voice: bool = False,
        voice_reply: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Windfall")
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet(_PILL_STYLESHEET)

        self._drag_offset: QPoint | None = None
        self._positioned_once = False
        self._drawer_open = not is_configured
        self._mic_active = False
        self._busy = False
        self._configured = is_configured
        self._affinity_applied = False
        self._mode = initial_mode or "auto"
        self._active_provider = provider_name
        self._state = "Idle"
        self._setup_probe_thread: QThread | None = None
        self._setup_probe_worker: _QuickProbeWorker | None = None
        self._setup_loaded_key: str = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 6)
        root.setSpacing(6)

        # ── 1. Top Floating Skydive Pill Capsule ──
        self.pill_bar = _PaintedPillBar(self)
        pill_row = QHBoxLayout(self.pill_bar)
        pill_row.setContentsMargins(11, 8, 12, 8)
        pill_row.setSpacing(8)

        self.orb = LivingOrbWidget(42, self.pill_bar)
        self.orb.clicked.connect(self.mic_toggled.emit)
        pill_row.addWidget(self.orb)

        # Center stack: Page 0 = Waveform + Click-to-Type Status | Page 1 = Inline Prompt Bar
        self.center_stack = QStackedWidget(self.pill_bar)

        ambient_page = QWidget()
        amb_row = QHBoxLayout(ambient_page)
        amb_row.setContentsMargins(0, 0, 0, 0)
        amb_row.setSpacing(8)
        self.waveform = MiniWaveformWidget(ambient_page)
        amb_row.addWidget(self.waveform)

        self.status_label = _ClickableStatusLabel("Click here or press Ctrl+D to type, or just speak...")
        self.status_label.setObjectName("pillStatus")
        self.status_label.setCursor(Qt.CursorShape.IBeamCursor)
        self.status_label.setToolTip("Click (or press Ctrl+D) to type a command or follow-up")
        self.status_label.clicked.connect(lambda: self.set_typing_mode(True))
        amb_row.addWidget(self.status_label, stretch=1)
        self.center_stack.addWidget(ambient_page)

        type_page = QWidget()
        typ_row = QHBoxLayout(type_page)
        typ_row.setContentsMargins(0, 0, 0, 0)
        typ_row.setSpacing(6)
        self.goal_input = QLineEdit()
        self.goal_input.setPlaceholderText("Control computer or add follow-up...")
        self.goal_input.returnPressed.connect(self._emit_run)
        typ_row.addWidget(self.goal_input, stretch=1)

        self.run_btn = QPushButton("Go")
        self.run_btn.setFixedHeight(28)
        self.run_btn.clicked.connect(self._emit_run)
        typ_row.addWidget(self.run_btn)
        self.center_stack.addWidget(type_page)

        pill_row.addWidget(self.center_stack, stretch=1)

        # Micro Circle Buttons on Right of Pill
        self.mic_btn = QPushButton("")
        self.mic_btn.setObjectName("iconCircle")
        self.mic_btn.setFixedSize(30, 30)
        self.mic_btn.setIcon(make_mic_icon("#38bdf8"))
        self.mic_btn.setToolTip("Push-to-Talk Voice (Ctrl+Space)")
        self.mic_btn.clicked.connect(self.mic_toggled.emit)
        pill_row.addWidget(self.mic_btn)

        self.live_mic_btn = QPushButton("")
        self.live_mic_btn.setObjectName("iconCircle")
        self.live_mic_btn.setFixedSize(30, 30)
        self.live_mic_btn.setCheckable(True)
        self.live_mic_btn.setChecked(continuous_voice)
        self.live_mic_btn.setIcon(make_handsfree_icon("#00e5ff" if continuous_voice else "#94a3b8"))
        self.live_mic_btn.setToolTip("Toggle Continuous Hands-Free Listening")
        self.live_mic_btn.toggled.connect(self._on_live_mic_toggled)
        pill_row.addWidget(self.live_mic_btn)

        self.tts_btn = QPushButton("")
        self.tts_btn.setObjectName("iconCircle")
        self.tts_btn.setFixedSize(30, 30)
        self.tts_btn.setCheckable(True)
        self.tts_btn.setChecked(voice_reply)
        self.tts_btn.setIcon(make_speaker_icon(muted=not voice_reply))
        self.tts_btn.setToolTip("Toggle Spoken Voice Replies (TTS)")
        self.tts_btn.toggled.connect(self._on_tts_toggled)
        pill_row.addWidget(self.tts_btn)

        self.stop_btn = QPushButton("")
        self.stop_btn.setObjectName("stopCircle")
        self.stop_btn.setFixedSize(30, 30)
        self.stop_btn.setIcon(make_stop_icon("#ffffff"))
        self.stop_btn.setToolTip("Emergency Stop (Esc x 2)")
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.stop_requested.emit)
        pill_row.addWidget(self.stop_btn)

        self.drawer_btn = QPushButton("")
        self.drawer_btn.setObjectName("iconCircle")
        self.drawer_btn.setFixedSize(30, 30)
        self.drawer_btn.setToolTip("Expand / Collapse Activity & Settings Drawer")
        self.drawer_btn.clicked.connect(self.toggle_drawer)
        pill_row.addWidget(self.drawer_btn)

        root.addWidget(self.pill_bar)

        # ── 2. Expandable Translucent Glass Drawer ──
        self.drawer_panel = QFrame(self)
        self.drawer_panel.setObjectName("drawerPanel")
        dr_layout = QVBoxLayout(self.drawer_panel)
        dr_layout.setContentsMargins(14, 12, 14, 12)
        dr_layout.setSpacing(8)

        # First-Run Gemini Setup Card
        self.setup_card = QFrame()
        self.setup_card.setObjectName("banner")
        sc_layout = QVBoxLayout(self.setup_card)
        sc_layout.setContentsMargins(12, 10, 12, 10)
        sc_layout.setSpacing(7)

        sc_top = QHBoxLayout()
        sc_title = QLabel("Connect Your AI to Activate Windfall")
        sc_title.setStyleSheet("font-size: 13px; font-weight: 700; color: #f8fafc;")
        sc_top.addWidget(sc_title)
        sc_top.addStretch()

        self.get_gemini_key_btn = QPushButton("Get Free Gemini Key ↗")
        self.get_gemini_key_btn.setObjectName("secondary")
        self.get_gemini_key_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://aistudio.google.com/apikey"))
        )
        sc_top.addWidget(self.get_gemini_key_btn)
        sc_layout.addLayout(sc_top)

        self.setup_provider_combo = QComboBox()
        for vendor_id, label, spec, needs_key in _QUICK_PROVIDERS:
            self.setup_provider_combo.addItem(label, (vendor_id, spec, needs_key))
        self.setup_provider_combo.currentIndexChanged.connect(self._on_setup_provider_changed)
        sc_layout.addWidget(self.setup_provider_combo)

        key_row = QHBoxLayout()
        self.setup_key_input = QLineEdit()
        self.setup_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.setup_key_input.setPlaceholderText("Paste API key and click 'Load Models'...")
        self.setup_key_input.returnPressed.connect(self._on_setup_enter_pressed)
        key_row.addWidget(self.setup_key_input, stretch=1)

        self.setup_fetch_btn = QPushButton("Load Models")
        self.setup_fetch_btn.setObjectName("secondary")
        self.setup_fetch_btn.clicked.connect(self._start_setup_probe)
        key_row.addWidget(self.setup_fetch_btn)
        sc_layout.addLayout(key_row)

        model_row = QHBoxLayout()
        self.setup_model_combo = QComboBox()
        self.setup_model_combo.setEditable(True)
        self.setup_model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.setup_model_combo.lineEdit() is not None:
            self.setup_model_combo.lineEdit().setPlaceholderText(
                "Load models above, then pick or search a model..."
            )
        comp = QCompleter(self.setup_model_combo.model(), self.setup_model_combo)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setup_model_combo.setCompleter(comp)
        model_row.addWidget(self.setup_model_combo, stretch=1)

        self.setup_connect_btn = QPushButton("Connect & Start")
        self.setup_connect_btn.clicked.connect(self._emit_quick_connect)
        model_row.addWidget(self.setup_connect_btn)
        sc_layout.addLayout(model_row)
        dr_layout.addWidget(self.setup_card)

        # Activity Feed
        self.steps_list = QListWidget()
        dr_layout.addWidget(self.steps_list, stretch=1)

        # Drawer Footer Controls
        footer_row = QHBoxLayout()
        footer_row.setSpacing(6)
        self.provider_pill_btn = QPushButton("")
        self.provider_pill_btn.setObjectName("providerPill")
        self.provider_pill_btn.clicked.connect(self.settings_requested.emit)
        footer_row.addWidget(self.provider_pill_btn)

        hint_lbl = QLabel("Ctrl+D Type · Ctrl+Space Voice · Esc×2 Stop")
        hint_lbl.setObjectName("muted")
        footer_row.addWidget(hint_lbl)
        footer_row.addStretch()

        self.type_toggle_btn = QPushButton("Type")
        self.type_toggle_btn.setObjectName("secondary")
        self.type_toggle_btn.clicked.connect(lambda: self.set_typing_mode(True))
        footer_row.addWidget(self.type_toggle_btn)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setObjectName("secondary")
        self.settings_btn.clicked.connect(self.settings_requested.emit)
        footer_row.addWidget(self.settings_btn)

        self.hide_btn = QPushButton("Hide")
        self.hide_btn.setObjectName("secondary")
        self.hide_btn.setToolTip("Hide pill (Summon anytime with Ctrl+Shift+Space)")
        self.hide_btn.clicked.connect(self._on_hide_clicked)
        footer_row.addWidget(self.hide_btn)

        self.quit_btn = QPushButton("Quit")
        self.quit_btn.setObjectName("secondary")
        self.quit_btn.clicked.connect(self._on_quit_clicked)
        footer_row.addWidget(self.quit_btn)
        dr_layout.addLayout(footer_row)

        root.addWidget(self.drawer_panel, stretch=1)

        # Keyboard Shortcuts (Skydive-style Ctrl+D to toggle typing, Ctrl+Space for voice)
        self._voice_shortcut = QShortcut(QKeySequence("Ctrl+Space"), self)
        self._voice_shortcut.activated.connect(self.mic_toggled.emit)

        self._type_shortcut = QShortcut(QKeySequence("Ctrl+D"), self)
        self._type_shortcut.activated.connect(self._toggle_typing_mode)

        self.set_configured_state(is_configured, provider_name)
        self._apply_drawer_geometry()

    def _position_top_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        x = avail.left() + (avail.width() - self.width()) // 2
        y = avail.top() + 14
        self.move(max(8, x), max(8, y))

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._positioned_once:
            self._positioned_once = True
            self._position_top_center()
        if not self._affinity_applied:
            try:
                exclude_window_from_capture(int(self.winId()), exclude=True)
                self._affinity_applied = True
            except Exception:
                pass

    def _apply_drawer_geometry(self) -> None:
        self.drawer_panel.setVisible(self._drawer_open)
        self.drawer_btn.setIcon(make_chevron_icon(expanded=self._drawer_open))
        target_h = self.EXPANDED_HEIGHT if self._drawer_open else self.COLLAPSED_HEIGHT
        self.setFixedSize(self.PILL_WIDTH, target_h)

    def set_drawer_open(self, open_drawer: bool) -> None:
        self._drawer_open = bool(open_drawer)
        self._apply_drawer_geometry()

    def toggle_drawer(self) -> None:
        self.set_drawer_open(not self._drawer_open)

    def set_typing_mode(self, typing: bool) -> None:
        if typing and not self._configured:
            self.set_drawer_open(True)
            self.setup_key_input.setFocus()
            return
        self.center_stack.setCurrentIndex(1 if typing else 0)
        if typing:
            self.activateWindow()
            self.goal_input.setFocus()

    def _toggle_typing_mode(self) -> None:
        self.set_typing_mode(self.center_stack.currentIndex() == 0)

    def set_always_on_top(self, enabled: bool) -> None:
        was_visible = self.isVisible()
        self._affinity_applied = False
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()

    def set_audio_level(self, level: float) -> None:
        self.orb.set_audio_level(level)
        self.waveform.set_audio_level(level)

    def _on_live_mic_toggled(self, checked: bool) -> None:
        self.live_mic_btn.setIcon(make_handsfree_icon("#ffffff" if checked else "#94a3b8"))
        self.continuous_mic_toggled.emit(checked)

    def _on_tts_toggled(self, checked: bool) -> None:
        self.tts_btn.setIcon(make_speaker_icon(muted=not checked))
        self.voice_reply_toggled.emit(checked)

    def _on_setup_provider_changed(self) -> None:
        data = self.setup_provider_combo.currentData()
        if not data:
            return
        vendor_id, _spec, needs_key = data
        self.setup_key_input.setVisible(bool(needs_key))
        self.get_gemini_key_btn.setVisible(vendor_id == "gemini")
        self.setup_model_combo.clear()
        self.setup_model_combo.setEditText("")
        self._setup_loaded_key = ""
        if not needs_key and self.isVisible():
            self._start_setup_probe()

    def _on_setup_enter_pressed(self) -> None:
        if self.setup_model_combo.count() == 0 and self.isVisible():
            self._start_setup_probe()
        else:
            self._emit_quick_connect()

    def _start_setup_probe(self) -> None:
        if self._setup_probe_thread is not None and self._setup_probe_thread.isRunning():
            return
        data = self.setup_provider_combo.currentData()
        if not data:
            return
        vendor_id, _spec, needs_key = data
        key = self.setup_key_input.text().strip()
        if needs_key and not key:
            self.status_label.setText(f"Paste your {vendor_id.upper()} API key first to load models.")
            self.setup_key_input.setFocus()
            return
        self._setup_loaded_key = key
        self.setup_fetch_btn.setEnabled(False)
        self.status_label.setText(f"Fetching available models from {vendor_id}...")

        thread = QThread()
        worker = _QuickProbeWorker(vendor_id, key)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_setup_probe_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._setup_probe_thread = thread
        self._setup_probe_worker = worker
        thread.start()

    def _on_setup_probe_finished(self, res: ProbeResult) -> None:
        self.setup_fetch_btn.setEnabled(True)
        self.setup_model_combo.clear()
        for m in res.models:
            self.setup_model_combo.addItem(m)
        comp = QCompleter(self.setup_model_combo.model(), self.setup_model_combo)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setup_model_combo.setCompleter(comp)
        if res.ok and res.models:
            self.setup_model_combo.setCurrentIndex(0)
            self.status_label.setText(
                f"Loaded {len(res.models)} models — pick a model below and click Connect & Start!"
            )
            self.setup_model_combo.setFocus()
            if self.isVisible() and len(res.models) > 1:
                self.setup_model_combo.showPopup()
        else:
            self.status_label.setText(f"Could not load models: {res.error or '0 models returned'}")

    def _emit_quick_connect(self) -> None:
        data = self.setup_provider_combo.currentData()
        if not data:
            return
        vendor_id, fallback_spec, needs_key = data
        key = self.setup_key_input.text().strip() or self._setup_loaded_key
        if needs_key and not key:
            self.status_label.setText(f"Paste your {vendor_id.title()} API key below.")
            self.setup_key_input.setFocus()
            return
        picked_model = self.setup_model_combo.currentText().strip()
        if not picked_model and self.isVisible():
            # Auto-fetch available models from the API first so user can pick their model!
            self._start_setup_probe()
            return
        final_spec = f"{vendor_id}:{picked_model}" if picked_model else fallback_spec
        self.setup_key_input.clear()
        self._setup_loaded_key = ""
        self.quick_connect_requested.emit(vendor_id, key, final_spec)

    def set_configured_state(self, configured: bool, provider: str = "") -> None:
        self._configured = configured
        self._active_provider = provider
        self.setup_card.setVisible(not configured)
        self.goal_input.setEnabled(configured)
        self.run_btn.setEnabled(configured)
        self.mic_btn.setEnabled(configured)
        self.live_mic_btn.setEnabled(configured)
        if configured and provider:
            short_name = provider.split(":", 1)[-1] if ":" in provider else provider
            self.provider_pill_btn.setText(f"● {short_name}")
            if not self._busy:
                self.status_label.setText("Speak anytime, or click here (Ctrl+D) to type...")
            if self._drawer_open and self.steps_list.count() == 0:
                self.set_drawer_open(False)
        else:
            self.provider_pill_btn.setText("● Setup Required")
            self.status_label.setText("Connect your AI key below to begin.")
            self.set_drawer_open(True)

    def set_provider_label(self, provider: str, *, configured: bool = True) -> None:
        self.set_configured_state(configured and bool(provider), provider)

    def set_agent_state(self, state: str) -> None:
        self._state = state
        col = STATE_COLORS.get(state, "#38bdf8")
        self.pill_bar.set_accent(col)
        self.orb.set_state(state)
        self.waveform.set_state(state)
        self.stop_btn.setVisible(self._busy or state == "Speaking")

    def set_listening(self, active: bool, status_msg: str = "") -> None:
        self._mic_active = active
        self.mic_btn.setObjectName("micActive" if active else "iconCircle")
        self.mic_btn.setIcon(make_mic_icon("#ffffff" if active else "#38bdf8"))
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        if active:
            self.center_stack.setCurrentIndex(0)
        self.set_agent_state("Listening" if active else ("Working" if self._busy else "Idle"))
        if status_msg:
            self.status_label.setText(status_msg)

    def set_docked(self, docked: bool) -> None:
        # In Skydive pill mode, docking simply collapses the drawer into the slim 70px top pill!
        if docked and self._drawer_open and self._configured:
            self.set_drawer_open(False)

    def current_mode(self) -> str:
        return self._mode

    def _emit_run(self) -> None:
        goal = self.goal_input.text().strip()
        if not goal:
            self.set_typing_mode(False)
            return
        self.goal_input.clear()
        self.set_typing_mode(False)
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
        self.status_label.setText(label[:68])
        if t.ok:
            item = QListWidgetItem(f"  → {label}")
            item.setForeground(QColor("#94a3b8"))
        elif t.decision == "confirm":
            item = QListWidgetItem(f"  ⚠ Approval needed: {t.error or label}")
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
        self.status_label.setText(summary[:72])

    def set_busy(self, busy: bool, status_text: str = "") -> None:
        self._busy = busy
        if self._configured:
            self.goal_input.setEnabled(True)
            self.run_btn.setEnabled(True)
            self.mic_btn.setEnabled(True)
        self.run_btn.setText("+ Add" if busy else "Go")
        self.goal_input.setPlaceholderText(
            "Add follow-up while working (Enter to chain)..."
            if busy
            else "Control computer... (Enter to run, Esc to close)"
        )
        self.stop_btn.setVisible(busy or self._state == "Speaking")
        self.stop_btn.setEnabled(busy or self._state == "Speaking")
        if status_text:
            self.status_label.setText(status_text[:72])

    # Drag anywhere on the pill background to reposition on screen
    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            if self.center_stack.currentIndex() == 1:
                self.goal_input.clearFocus()
                self.set_typing_mode(False)
                return
            if self._drawer_open and self._configured:
                self.set_drawer_open(False)
                return
        super().keyPressEvent(event)

    def _on_hide_clicked(self) -> None:
        if self._configured:
            self.set_drawer_open(False)
        self.hide()
        self.hide_requested.emit()

    def _on_quit_clicked(self) -> None:
        self.quit_requested.emit()
        self.close()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        th = self._setup_probe_thread
        if th is not None and th.isRunning():
            th.quit()
            th.wait(2000)
        self._setup_probe_thread = None
        self._setup_probe_worker = None
        self.window_closed.emit()
        super().closeEvent(event)
