"""Smart Settings dialog with model auto-discovery, config.toml persistence, and key vault."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Sequence

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..core.config import DEFAULT_BASE_URLS, WindfallConfig, split_spec
from ..core.secrets import KNOWN_VENDORS, delete_secret, list_stored_vendors, set_secret
from ..providers.discovery import ProbeResult, probe_provider_endpoint
from .theme import APP_STYLESHEET

_VENDOR_CHOICES: list[tuple[str, str]] = [
    ("lmstudio", "LM Studio (Local Server)"),
    ("ollama", "Ollama (Local Server)"),
    ("gemini", "Google Gemini"),
    ("openai", "OpenAI"),
    ("anthropic", "Anthropic Claude"),
    ("openrouter", "OpenRouter"),
    ("fake", "Offline Demo / Tour (No Key)"),
]


class _ProbeWorker(QObject):
    finished = Signal(object)

    def __init__(self, vendor: str, cfg: WindfallConfig, url: str, allow_lan: bool) -> None:
        super().__init__()
        self.vendor = vendor
        self.cfg = cfg
        self.url = url
        self.allow_lan = allow_lan

    def run(self) -> None:
        res = asyncio.run(
            probe_provider_endpoint(
                self.vendor,
                self.cfg,
                base_url_override=self.url or None,
                allow_lan_http=self.allow_lan,
            )
        )
        self.finished.emit(res)


class SettingsDialog(QDialog):
    """Configure planner/decider, endpoint discovery, voice STT, and Windows Credential Manager."""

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

        self.setWindowTitle("Windfall Settings & Model Setup")
        self.setMinimumWidth(520)
        self.setStyleSheet(APP_STYLESHEET)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        header = QLabel("Model Setup, Safety & Credential Vault")
        header.setObjectName("brandTitle")
        root.addWidget(header)

        # Card 1: AI Planner & Endpoint Discovery
        model_card = QFrame()
        model_card.setObjectName("card")
        mc_layout = QVBoxLayout(model_card)
        mc_layout.setContentsMargins(14, 12, 14, 12)
        mc_layout.setSpacing(8)

        sec1 = QLabel("AI PLANNER & LIVE ENDPOINT DISCOVERY")
        sec1.setObjectName("sectionTitle")
        mc_layout.addWidget(sec1)

        form = QFormLayout()
        form.setSpacing(8)

        self.preset_combo = QComboBox()
        for vendor_id, label in _VENDOR_CHOICES:
            self.preset_combo.addItem(label, vendor_id)
        form.addRow("Provider:", self.preset_combo)

        url_row = QHBoxLayout()
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("Server URL (e.g. http://127.0.0.1:1234/v1)")
        url_row.addWidget(self.base_url_edit, stretch=1)

        self.probe_btn = QPushButton("Detect Models & Test")
        self.probe_btn.setObjectName("secondary")
        self.probe_btn.clicked.connect(self._start_probe)
        url_row.addWidget(self.probe_btn)
        form.addRow("Server URL:", url_row)

        self.lan_http_cb = QCheckBox("Allow Private LAN HTTP for local servers (e.g. 192.168.x.x)")
        self.lan_http_cb.setChecked(config.allow_lan_http)
        form.addRow("", self.lan_http_cb)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        form.addRow("Detected Model:", self.model_combo)

        self.provider_edit = QLineEdit(config.provider)
        self.provider_edit.setPlaceholderText("vendor:model (e.g. lmstudio:qwen/qwen3.5-9b)")
        form.addRow("Active Spec:", self.provider_edit)

        mc_layout.addLayout(form)

        self.probe_status_label = QLabel("Tip: Click 'Detect Models & Test' to load models from your server.")
        self.probe_status_label.setObjectName("muted")
        mc_layout.addWidget(self.probe_status_label)
        root.addWidget(model_card)

        # Card 2: Execution, Voice & Safety
        exec_card = QFrame()
        exec_card.setObjectName("card")
        ec_layout = QVBoxLayout(exec_card)
        ec_layout.setContentsMargins(14, 12, 14, 12)
        ec_layout.setSpacing(8)

        sec2 = QLabel("SAFETY, VOICE & WINDOW BEHAVIOR")
        sec2.setObjectName("sectionTitle")
        ec_layout.addWidget(sec2)

        exec_form = QFormLayout()
        exec_form.setSpacing(8)

        self.decider_edit = QLineEdit(config.decider)
        exec_form.addRow("Safety Decider:", self.decider_edit)

        self.stt_combo = QComboBox()
        self.stt_combo.setEditable(True)
        stt_options = [
            "faster-whisper:base",
            "faster-whisper:tiny",
            "faster-whisper:small",
            "openai:whisper-1",
            "whisper-local:base",
        ]
        if config.stt not in stt_options:
            stt_options.insert(0, config.stt)
        self.stt_combo.addItems(stt_options)
        self.stt_combo.setCurrentText(config.stt)
        exec_form.addRow("Voice STT:", self.stt_combo)

        self.confirmations_cb = QCheckBox("Require confirmation pill before high-risk actions")
        self.confirmations_cb.setChecked(config.confirmations)
        exec_form.addRow("", self.confirmations_cb)

        self.auto_dock_cb = QCheckBox("Auto-dock Windfall to screen corner while executing live tasks")
        self.auto_dock_cb.setChecked(config.auto_dock_on_run)
        exec_form.addRow("", self.auto_dock_cb)

        ec_layout.addLayout(exec_form)
        root.addWidget(exec_card)

        # Card 3: Credential Vault
        vault_card = QFrame()
        vault_card.setObjectName("card")
        vc_layout = QVBoxLayout(vault_card)
        vc_layout.setContentsMargins(14, 12, 14, 12)
        vc_layout.setSpacing(8)

        sec3 = QLabel("WINDOWS CREDENTIAL MANAGER VAULT (NEVER WRITTEN TO DISK FILES)")
        sec3.setObjectName("sectionTitle")
        vc_layout.addWidget(sec3)

        vault_form = QFormLayout()
        self.vendor_combo = QComboBox()
        self.vendor_combo.addItems(list(KNOWN_VENDORS))
        vault_form.addRow("Cloud Vendor:", self.vendor_combo)

        key_row = QHBoxLayout()
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText("Paste API key...")
        key_row.addWidget(self.key_input, stretch=1)

        self.save_key_btn = QPushButton("Save Key")
        self.save_key_btn.setObjectName("secondary")
        self.save_key_btn.clicked.connect(self._on_save_key)
        key_row.addWidget(self.save_key_btn)

        self.delete_key_btn = QPushButton("Delete")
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

        # Bottom Actions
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
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        self.model_combo.currentTextChanged.connect(self._on_model_changed)

    def _current_vendor(self) -> str:
        return str(self.preset_combo.currentData() or "fake")

    def _init_from_provider_spec(self, spec: str) -> None:
        self._syncing = True
        vendor, model = split_spec(spec or "fake:demo")
        idx = self.preset_combo.findData(vendor)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        url = self.config.base_urls.get(vendor) or DEFAULT_BASE_URLS.get(vendor, "")
        self.base_url_edit.setText(url)
        self.model_combo.clear()
        if model:
            self.model_combo.addItem(model)
            self.model_combo.setCurrentText(model)
        self._syncing = False

    def _on_preset_changed(self) -> None:
        if self._syncing:
            return
        vendor = self._current_vendor()
        url = self.config.base_urls.get(vendor) or DEFAULT_BASE_URLS.get(vendor, "")
        self.base_url_edit.setText(url)
        default_models = {
            "lmstudio": "qwen/qwen3.5-9b",
            "ollama": "qwen2.5vl:7b",
            "gemini": "gemini-2.5-flash",
            "openai": "gpt-4.1-mini",
            "anthropic": "claude-sonnet-4-20250514",
            "openrouter": "google/gemini-2.5-flash",
            "fake": "demo",
        }
        m = default_models.get(vendor, "")
        self._syncing = True
        self.model_combo.clear()
        if m:
            self.model_combo.addItem(m)
            self.model_combo.setCurrentText(m)
            self.provider_edit.setText(f"{vendor}:{m}")
        self._syncing = False

    def _on_model_changed(self, text: str) -> None:
        if self._syncing or not text.strip():
            return
        vendor = self._current_vendor()
        self.provider_edit.setText(f"{vendor}:{text.strip()}")

    def _start_probe(self) -> None:
        if self._probe_thread is not None and self._probe_thread.isRunning():
            return
        vendor = self._current_vendor()
        url = self.base_url_edit.text().strip()
        allow_lan = self.lan_http_cb.isChecked()
        self.probe_btn.setEnabled(False)
        self.probe_status_label.setStyleSheet("color: #38bdf8;")
        self.probe_status_label.setText(f"Probing {vendor} endpoint...")

        thread = QThread()
        worker = _ProbeWorker(vendor, self.config, url, allow_lan)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_probe_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._probe_thread = thread
        self._probe_worker = worker
        thread.start()

    def _on_probe_finished(self, res: ProbeResult) -> None:
        self.probe_btn.setEnabled(True)
        self._syncing = True
        prev = self.model_combo.currentText().strip()
        self.model_combo.clear()
        for m in res.models:
            self.model_combo.addItem(m)
        chosen = prev if (prev and prev in res.models) else (res.models[0] if res.models else prev)
        if chosen:
            self.model_combo.setCurrentText(chosen)
            self.provider_edit.setText(f"{res.vendor}:{chosen}")
        self._syncing = False

        if res.ok:
            self.probe_status_label.setStyleSheet("color: #10b981; font-weight: 600;")
            self.probe_status_label.setText(
                f"Connected ({res.latency_ms:.0f} ms) — {len(res.models)} model(s) ready."
            )
        else:
            self.probe_status_label.setStyleSheet("color: #ef4444; font-weight: 600;")
            self.probe_status_label.setText(f"Connection failed: {res.error}")

    def _refresh_stored_label(self) -> None:
        vendors = self._list_vendors(KNOWN_VENDORS)
        text = ", ".join(vendors) if vendors else "none stored yet"
        self.stored_label.setText(f"Stored in Credential Manager: {text}")

    def _on_save_key(self) -> None:
        vendor = self.vendor_combo.currentText()
        secret = self.key_input.text().strip()
        if not secret:
            self.stored_label.setText("Enter a non-empty API key before saving.")
            return
        self._set_secret(vendor, secret)
        self.key_input.clear()
        self._refresh_stored_label()

    def _on_delete_key(self) -> None:
        vendor = self.vendor_combo.currentText()
        self._delete_secret(vendor)
        self._refresh_stored_label()

    def _on_apply(self) -> None:
        self.config.provider = self.provider_edit.text().strip() or "fake:demo"
        self.config.decider = self.decider_edit.text().strip() or "heuristic"
        self.config.stt = self.stt_combo.currentText().strip() or "faster-whisper:base"
        self.config.confirmations = self.confirmations_cb.isChecked()
        self.config.auto_dock_on_run = self.auto_dock_cb.isChecked()
        self.config.allow_lan_http = self.lan_http_cb.isChecked()

        vendor, _ = split_spec(self.config.provider)
        custom_url = self.base_url_edit.text().strip().rstrip("/")
        default_url = DEFAULT_BASE_URLS.get(vendor, "").rstrip("/")
        if vendor != "fake" and custom_url and custom_url != default_url:
            self.config.base_urls[vendor] = custom_url
        elif vendor in self.config.base_urls and custom_url == default_url:
            self.config.base_urls.pop(vendor, None)

        if self._save_config is not None:
            self._save_config(self.config)
        self.accept()
