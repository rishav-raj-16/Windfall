"""Production Settings dialog with automatic live API model discovery and searchable model picker."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Sequence

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..core.config import DEFAULT_BASE_URLS, LOCAL_HTTP_VENDORS, WindfallConfig, split_spec
from ..core.secrets import KNOWN_VENDORS, delete_secret, list_stored_vendors, set_secret
from ..providers.discovery import ProbeResult, probe_provider_endpoint
from .theme import APP_STYLESHEET

_VENDOR_CHOICES: list[tuple[str, str]] = [
    ("gemini", "Google Gemini"),
    ("nvidia", "NVIDIA NIM (build.nvidia.com)"),
    ("openai", "OpenAI"),
    ("anthropic", "Anthropic Claude"),
    ("openrouter", "OpenRouter"),
    ("openai-compatible", "Custom OpenAI-Compatible API"),
    ("lmstudio", "LM Studio (Local Server)"),
    ("ollama", "Ollama (Local Server)"),
]


def _attach_searchable_completer(combo: QComboBox, placeholder: str) -> None:
    """Make an editable QComboBox filterable by substring (e.g. typing 'llama' or 'qwen')."""
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    line = combo.lineEdit()
    if line is not None:
        line.setPlaceholderText(placeholder)
    completer = QCompleter(combo.model(), combo)
    completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    completer.setFilterMode(Qt.MatchFlag.MatchContains)
    completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
    combo.setCompleter(completer)


class _ProbeWorker(QObject):
    finished = Signal(object, bool)

    def __init__(
        self,
        vendor: str,
        cfg: WindfallConfig,
        url: str,
        allow_lan: bool,
        api_key_override: str | None,
        open_popup: bool,
    ) -> None:
        super().__init__()
        self.vendor = vendor
        self.cfg = cfg
        self.url = url
        self.allow_lan = allow_lan
        self.api_key_override = api_key_override
        self.open_popup = open_popup

    def run(self) -> None:
        res = asyncio.run(
            probe_provider_endpoint(
                self.vendor,
                self.cfg,
                api_key_override=self.api_key_override,
                base_url_override=self.url or None,
                allow_lan_http=self.allow_lan,
            )
        )
        self.finished.emit(res, self.open_popup)


class SettingsDialog(QDialog):
    """Production Settings dialog: save any API key -> auto-fetch live models -> pick model."""

    def __init__(
        self,
        config: WindfallConfig,
        *,
        set_secret_fn: Callable[[str, str], None] = set_secret,
        delete_secret_fn: Callable[[str], bool] = delete_secret,
        list_vendors_fn: Callable[[Sequence[str] | None], list[str]] = list_stored_vendors,
        save_config_fn: Callable[[WindfallConfig], Any] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._set_secret = set_secret_fn
        self._delete_secret = delete_secret_fn
        self._list_vendors = list_vendors_fn
        self._save_config = save_config_fn
        self._probe_thread: QThread | None = None
        self._probe_worker: _ProbeWorker | None = None
        self._syncing = False
        self._auto_probed_on_open = False
        self._last_saved_key: dict[str, str] = {}

        self.setWindowTitle("Windfall Settings")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setMinimumWidth(540)
        self.setStyleSheet(APP_STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        header_row = QHBoxLayout()
        header = QLabel("AI API & Model Settings")
        header.setObjectName("brandTitle")
        header_row.addWidget(header)
        header_row.addStretch()

        get_key_btn = QPushButton("Get Free Gemini Key ↗")
        get_key_btn.setObjectName("secondary")
        get_key_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://aistudio.google.com/apikey"))
        )
        header_row.addWidget(get_key_btn)
        root.addLayout(header_row)

        # Card 1: API Key Vault
        vault_card = QFrame()
        vault_card.setObjectName("card")
        vc_layout = QVBoxLayout(vault_card)
        vc_layout.setContentsMargins(14, 12, 14, 12)
        vc_layout.setSpacing(8)

        sec_vault = QLabel("1. ENTER API KEY (AUTO-FETCHES AVAILABLE MODELS)")
        sec_vault.setObjectName("sectionTitle")
        vc_layout.addWidget(sec_vault)

        vault_form = QFormLayout()
        self.vendor_combo = QComboBox()
        self.vendor_combo.addItems(list(KNOWN_VENDORS))
        vault_form.addRow("Provider:", self.vendor_combo)

        key_row = QHBoxLayout()
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText("Paste API key and press Enter (or click Save & Load Models)...")
        self.key_input.returnPressed.connect(self._on_save_key)
        key_row.addWidget(self.key_input, stretch=1)

        self.save_key_btn = QPushButton("Save & Load Models")
        self.save_key_btn.clicked.connect(self._on_save_key)
        key_row.addWidget(self.save_key_btn)

        self.delete_key_btn = QPushButton("Remove")
        self.delete_key_btn.setObjectName("secondary")
        self.delete_key_btn.clicked.connect(self._on_delete_key)
        key_row.addWidget(self.delete_key_btn)
        vault_form.addRow("API Key:", key_row)
        vc_layout.addLayout(vault_form)

        self.stored_label = QLabel("")
        self.stored_label.setObjectName("muted")
        vc_layout.addWidget(self.stored_label)
        self._refresh_stored_label()
        root.addWidget(vault_card)

        # Card 2: Active AI Model Picker (dynamically populated from live API)
        model_card = QFrame()
        model_card.setObjectName("card")
        mc_layout = QVBoxLayout(model_card)
        mc_layout.setContentsMargins(14, 12, 14, 12)
        mc_layout.setSpacing(8)

        sec_model = QLabel("2. PICK YOUR MODEL FROM LIVE API")
        sec_model.setObjectName("sectionTitle")
        mc_layout.addWidget(sec_model)

        form = QFormLayout()
        form.setSpacing(8)

        self.preset_combo = QComboBox()
        for vendor_id, label in _VENDOR_CHOICES:
            self.preset_combo.addItem(label, vendor_id)
        form.addRow("AI Service:", self.preset_combo)

        url_row = QHBoxLayout()
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("API Endpoint URL")
        url_row.addWidget(self.base_url_edit, stretch=1)

        self.probe_btn = QPushButton("Refresh Models")
        self.probe_btn.setObjectName("secondary")
        self.probe_btn.clicked.connect(lambda: self._start_probe(open_popup=True))
        url_row.addWidget(self.probe_btn)
        form.addRow("Endpoint:", url_row)

        self.lan_http_cb = QCheckBox("Allow Private LAN HTTP for local servers (192.168.x.x)")
        self.lan_http_cb.setChecked(config.allow_lan_http)
        form.addRow("", self.lan_http_cb)

        self.model_combo = QComboBox()
        _attach_searchable_completer(
            self.model_combo,
            "Pick a loaded model (or type to filter, e.g. llama / qwen / gemini)...",
        )
        form.addRow("Pick Model:", self.model_combo)

        self.provider_edit = QLineEdit(config.provider)
        self.provider_edit.setPlaceholderText("vendor:model (auto-filled when you pick a model above)")
        form.addRow("Active Spec:", self.provider_edit)
        mc_layout.addLayout(form)

        self.probe_status_label = QLabel(
            "Save an API key above (or click 'Refresh Models') to load all models available on your account."
        )
        self.probe_status_label.setObjectName("muted")
        self.probe_status_label.setWordWrap(True)
        mc_layout.addWidget(self.probe_status_label)
        root.addWidget(model_card)

        # Card 3: Preferences
        pref_card = QFrame()
        pref_card.setObjectName("card")
        pc_layout = QVBoxLayout(pref_card)
        pc_layout.setContentsMargins(14, 12, 14, 12)
        pc_layout.setSpacing(6)

        sec_pref = QLabel("3. VOICE & SAFETY PREFERENCES")
        sec_pref.setObjectName("sectionTitle")
        pc_layout.addWidget(sec_pref)

        pref_form = QFormLayout()
        self.stt_combo = QComboBox()
        self.stt_combo.setEditable(True)
        stt_options = [
            "faster-whisper:base",
            "faster-whisper:tiny",
            "gemini:gemini-3.5-flash-lite",
            "openai:whisper-1",
        ]
        if config.stt not in stt_options:
            stt_options.insert(0, config.stt)
        self.stt_combo.addItems(stt_options)
        self.stt_combo.setCurrentText(config.stt)
        pref_form.addRow("Voice STT:", self.stt_combo)

        self.decider_edit = QLineEdit(config.decider)
        self.decider_edit.setVisible(False)
        pc_layout.addLayout(pref_form)

        self.confirmations_cb = QCheckBox("Ask before high-risk actions (Delete, Send, Pay)")
        self.confirmations_cb.setChecked(config.confirmations)
        pc_layout.addWidget(self.confirmations_cb)

        self.smooth_cursor_cb = QCheckBox("Animate smooth cursor movement during actions")
        self.smooth_cursor_cb.setChecked(config.smooth_cursor)
        pc_layout.addWidget(self.smooth_cursor_cb)

        self.auto_dock_cb = QCheckBox("Dock Windfall to slim bar while executing tasks")
        self.auto_dock_cb.setChecked(config.auto_dock_on_run)
        pc_layout.addWidget(self.auto_dock_cb)

        self.always_on_top_cb = QCheckBox("Keep Windfall window visible on top of other apps")
        self.always_on_top_cb.setChecked(config.always_on_top)
        pc_layout.addWidget(self.always_on_top_cb)

        self.pause_input_cb = QCheckBox("Stop task if I physically click mouse or press a key")
        self.pause_input_cb.setChecked(config.pause_on_user_input)
        pc_layout.addWidget(self.pause_input_cb)

        self.voice_reply_cb = QCheckBox("Speak Windfall responses out loud (TTS)")
        self.voice_reply_cb.setChecked(config.voice_reply)
        pc_layout.addWidget(self.voice_reply_cb)
        root.addWidget(pref_card)

        bottom = QHBoxLayout()
        bottom.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setObjectName("secondary")
        cancel_btn.clicked.connect(self.reject)
        bottom.addWidget(cancel_btn)

        self.close_btn = QPushButton("Save & Apply")
        self.close_btn.clicked.connect(self._on_apply)
        bottom.addWidget(self.close_btn)
        root.addLayout(bottom)

        self._init_from_provider_spec(config.provider)
        self.vendor_combo.currentTextChanged.connect(self._on_vault_vendor_changed)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        self.model_combo.currentTextChanged.connect(self._on_model_changed)

    def _cleanup_probe_thread(self) -> None:
        th = self._probe_thread
        if th is not None and th.isRunning():
            th.quit()
            th.wait(2000)
        self._probe_thread = None
        self._probe_worker = None

    def done(self, result: int) -> None:  # type: ignore[override]
        self._cleanup_probe_thread()
        super().done(result)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cleanup_probe_thread()
        super().closeEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.adjustSize()
            x = avail.left() + (avail.width() - self.width()) // 2
            y = max(avail.top() + 96, avail.top() + (avail.height() - self.height()) // 2)
            self.move(max(12, x), y)
        self.raise_()
        self.activateWindow()
        if not self._auto_probed_on_open:
            self._auto_probed_on_open = True
            self._auto_probe_if_ready(open_popup=False)

    def _current_vendor(self) -> str:
        return str(self.preset_combo.currentData() or "gemini")

    def _has_key_for(self, vendor: str) -> bool:
        if vendor in LOCAL_HTTP_VENDORS and vendor != "openai-compatible":
            return True
        if vendor in self._last_saved_key:
            return True
        if self.config.api_key(vendor):
            return True
        return vendor in self._list_vendors(KNOWN_VENDORS)

    def _auto_probe_if_ready(self, *, open_popup: bool) -> None:
        vendor = self._current_vendor()
        if self.isVisible() and self._has_key_for(vendor):
            self._start_probe(open_popup=open_popup)

    def _init_from_provider_spec(self, spec: str) -> None:
        self._syncing = True
        vendor, model = split_spec(spec)
        if not vendor or vendor == "fake":
            vendor, model = "gemini", ""
        idx = self.preset_combo.findData(vendor)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        v_idx = self.vendor_combo.findText(vendor)
        if v_idx >= 0:
            self.vendor_combo.setCurrentIndex(v_idx)
        url = self.config.base_urls.get(vendor) or DEFAULT_BASE_URLS.get(vendor, "")
        self.base_url_edit.setText(url)
        self.model_combo.clear()
        if model:
            self.model_combo.addItem(model)
            self.model_combo.setCurrentText(model)
            self.provider_edit.setText(f"{vendor}:{model}")
        else:
            self.model_combo.setEditText("")
            self.provider_edit.setText("")
        self._syncing = False

    def _on_vault_vendor_changed(self, vendor: str) -> None:
        if self._syncing or not vendor:
            return
        idx = self.preset_combo.findData(vendor)
        if idx >= 0 and self.preset_combo.currentIndex() != idx:
            self.preset_combo.setCurrentIndex(idx)

    def _on_preset_changed(self) -> None:
        if self._syncing:
            return
        vendor = self._current_vendor()
        self._syncing = True
        v_idx = self.vendor_combo.findText(vendor)
        if v_idx >= 0:
            self.vendor_combo.setCurrentIndex(v_idx)
        url = self.config.base_urls.get(vendor) or DEFAULT_BASE_URLS.get(vendor, "")
        self.base_url_edit.setText(url)

        # Keep existing model ONLY if user is returning to their already-configured vendor;
        # otherwise clear predefined text and auto-fetch real models from the selected API!
        cur_v, cur_m = split_spec(self.config.provider)
        self.model_combo.clear()
        if cur_v == vendor and cur_m:
            self.model_combo.addItem(cur_m)
            self.model_combo.setCurrentText(cur_m)
            self.provider_edit.setText(f"{vendor}:{cur_m}")
        else:
            self.model_combo.setEditText("")
            self.provider_edit.setText("")
        self._syncing = False

        if self._has_key_for(vendor):
            self._auto_probe_if_ready(open_popup=False)
        else:
            self.probe_status_label.setStyleSheet("color: #38bdf8;")
            self.probe_status_label.setText(
                f"Paste your {vendor.upper()} API key above and click 'Save & Load Models' "
                "to fetch all available models."
            )

    def _on_model_changed(self, text: str) -> None:
        if self._syncing:
            return
        cleaned = text.strip()
        if not cleaned:
            self.provider_edit.setText("")
            return
        self.provider_edit.setText(f"{self._current_vendor()}:{cleaned}")

    def _start_probe(
        self,
        *,
        open_popup: bool = False,
        api_key_override: str | None = None,
    ) -> None:
        if self._probe_thread is not None and self._probe_thread.isRunning():
            return
        typed_key = self.key_input.text().strip()
        if typed_key:
            api_key_override = typed_key
            self._save_key_only(typed_key)

        vendor = self._current_vendor()
        key_for_probe = api_key_override or self._last_saved_key.get(vendor)
        url = self.base_url_edit.text().strip()
        allow_lan = self.lan_http_cb.isChecked()
        self.probe_btn.setEnabled(False)
        self.save_key_btn.setEnabled(False)
        self.probe_status_label.setStyleSheet("color: #38bdf8;")
        self.probe_status_label.setText(f"Fetching available models from {vendor}...")

        thread = QThread()
        worker = _ProbeWorker(vendor, self.config, url, allow_lan, key_for_probe, open_popup)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_probe_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._probe_thread = thread
        self._probe_worker = worker
        thread.start()

    def _on_probe_finished(self, res: ProbeResult, open_popup: bool) -> None:
        self.probe_btn.setEnabled(True)
        self.save_key_btn.setEnabled(True)
        self._syncing = True
        prev = self.model_combo.currentText().strip()
        self.model_combo.clear()
        for m in res.models:
            self.model_combo.addItem(m)
        _attach_searchable_completer(
            self.model_combo,
            "Pick a loaded model (or type to filter, e.g. llama / qwen / gemini)...",
        )

        chosen = prev if (prev and prev in res.models) else (res.models[0] if res.models else prev)
        if chosen:
            self.model_combo.setCurrentText(chosen)
            self.provider_edit.setText(f"{res.vendor}:{chosen}")
        else:
            self.model_combo.setEditText("")
            self.provider_edit.setText("")
        self._syncing = False

        if res.ok and res.models:
            self.probe_status_label.setStyleSheet("color: #10b981; font-weight: 600;")
            self.probe_status_label.setText(
                f"✓ Loaded {len(res.models)} models from {res.vendor} ({res.latency_ms:.0f} ms) — "
                "pick the model you want above, then click Save & Apply."
            )
            self.model_combo.setFocus()
            if open_popup and self.isVisible() and len(res.models) > 1:
                self.model_combo.showPopup()
        elif res.ok:
            self.probe_status_label.setStyleSheet("color: #f59e0b; font-weight: 600;")
            self.probe_status_label.setText(
                f"Connected to {res.vendor}, but the server returned 0 models — type a model ID manually."
            )
        else:
            self.probe_status_label.setStyleSheet("color: #ef4444; font-weight: 600;")
            self.probe_status_label.setText(f"Could not load models: {res.error}")

    def _refresh_stored_label(self) -> None:
        vendors = self._list_vendors(KNOWN_VENDORS)
        text = ", ".join(vendors) if vendors else "none stored yet"
        self.stored_label.setText(f"Saved keys in Windows Credential Manager: {text}")

    def _save_key_only(self, secret: str) -> str:
        vendor = self.vendor_combo.currentText()
        self._set_secret(vendor, secret)
        self._last_saved_key[vendor] = secret
        self.key_input.clear()
        self._refresh_stored_label()
        idx = self.preset_combo.findData(vendor)
        if idx >= 0 and self.preset_combo.currentIndex() != idx:
            self._syncing = True
            self.preset_combo.setCurrentIndex(idx)
            url = self.config.base_urls.get(vendor) or DEFAULT_BASE_URLS.get(vendor, "")
            self.base_url_edit.setText(url)
            self._syncing = False
        return vendor

    def _on_save_key(self) -> None:
        secret = self.key_input.text().strip()
        if not secret:
            self.stored_label.setText("Enter a non-empty API key before saving.")
            return
        vendor = self._save_key_only(secret)
        if self.isVisible():
            self._start_probe(open_popup=True, api_key_override=secret)
        else:
            self.probe_status_label.setText(f"Saved key for {vendor}.")

    def _on_delete_key(self) -> None:
        vendor = self.vendor_combo.currentText()
        self._last_saved_key.pop(vendor, None)
        self._delete_secret(vendor)
        self._refresh_stored_label()

    def _on_apply(self) -> None:
        if self.key_input.text().strip():
            self._save_key_only(self.key_input.text().strip())

        spec = self.provider_edit.text().strip()
        picked_model = self.model_combo.currentText().strip()
        if not spec and picked_model:
            spec = f"{self._current_vendor()}:{picked_model}"

        if not spec or ":" not in spec or not split_spec(spec)[1] or spec.startswith("fake:"):
            self.probe_status_label.setStyleSheet("color: #f59e0b; font-weight: 600;")
            self.probe_status_label.setText(
                "Please load and pick a model from the 'Pick Model' list before saving."
            )
            self.model_combo.setFocus()
            return

        self.config.provider = spec
        self.config.mode = "auto"
        self.config.decider = self.decider_edit.text().strip() or "heuristic"
        self.config.stt = self.stt_combo.currentText().strip() or "faster-whisper:base"
        self.config.confirmations = self.confirmations_cb.isChecked()
        self.config.smooth_cursor = self.smooth_cursor_cb.isChecked()
        self.config.auto_dock_on_run = self.auto_dock_cb.isChecked()
        self.config.always_on_top = self.always_on_top_cb.isChecked()
        self.config.pause_on_user_input = self.pause_input_cb.isChecked()
        self.config.voice_reply = self.voice_reply_cb.isChecked()
        self.config.allow_lan_http = self.lan_http_cb.isChecked()

        vendor, _ = split_spec(self.config.provider)
        custom_url = self.base_url_edit.text().strip().rstrip("/")
        default_url = DEFAULT_BASE_URLS.get(vendor, "").rstrip("/")
        if custom_url and custom_url != default_url:
            self.config.base_urls[vendor] = custom_url
        elif vendor in self.config.base_urls and custom_url == default_url:
            self.config.base_urls.pop(vendor, None)

        if self._save_config is not None:
            self._save_config(self.config)
        self.accept()
