"""Offscreen PySide6 tests for ConfirmPill, CompanionOverlay, CommandPopover, and SettingsDialog."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from windfall.core.config import WindfallConfig  # noqa: E402
from windfall.ui.confirm_pill import ConfirmPill  # noqa: E402
from windfall.ui.overlay import CompanionOverlay, OverlayAnnotation  # noqa: E402
from windfall.ui.popover import CommandPopover  # noqa: E402
from windfall.ui.settings import SettingsDialog  # noqa: E402


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_confirm_pill_approve_cancel_and_timeout_fail_closed() -> None:
    _qapp()

    pill_ok = ConfirmPill("press #1", "High risk send", risk=9, timeout_s=10)
    pill_ok.allow_btn.click()
    assert pill_ok.approved is True

    pill_cancel = ConfirmPill("press #1", "High risk send", risk=9, timeout_s=10)
    pill_cancel.cancel_btn.click()
    assert pill_cancel.approved is False

    pill_timeout = ConfirmPill("press #1", "Timeout test", risk=8, timeout_s=1)
    pill_timeout._remaining_ms = 50
    pill_timeout._tick()
    assert pill_timeout.approved is False


def test_companion_overlay_is_click_through_and_updates_annotations() -> None:
    _qapp()
    overlay = CompanionOverlay()
    assert bool(overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    overlay.set_status("Working", "Clicking Search")
    overlay.add_annotation(OverlayAnnotation("box", 10, 20, 100, 40, label="Search"))
    assert len(overlay.annotations) == 1
    overlay.repaint()

    overlay.clear_annotations()
    assert overlay.annotations == []


def test_command_popover_gates_drive_mode_and_emits_run() -> None:
    _qapp()
    pop = CommandPopover(initial_mode="dry-run")
    emitted: list[tuple[str, str]] = []
    demos: list[bool] = []
    closed: list[bool] = []
    pop.run_requested.connect(lambda goal, mode: emitted.append((goal, mode)))
    pop.demo_requested.connect(lambda: demos.append(True))
    pop.window_closed.connect(lambda: closed.append(True))

    # Empty Run shows helpful prompt instead of silently ignoring
    pop.run_btn.click()
    assert emitted == []
    assert "Try Demo" in pop.status_label.text()

    # Try Demo fills dry-run demo and emits demo_requested
    pop.demo_btn.click()
    assert demos == [True]
    assert pop.goal_input.text() == "show me a dry run"
    assert pop.current_mode() == "dry-run"

    # Attempting to pick drive without consent bounces back to dry-run
    pop.mode_combo.setCurrentText("drive")
    assert pop.current_mode() == "dry-run"

    # With consent checked, drive mode is permitted
    pop.allow_drive_cb.setChecked(True)
    pop.mode_combo.setCurrentText("drive")
    assert pop.current_mode() == "drive"

    pop.goal_input.setText("open notepad")
    pop.run_btn.click()
    assert emitted == [("open notepad", "drive")]

    pop.append_step("[1.1] move 10 20")
    assert pop.steps_list.count() == 1

    pop.close()
    assert closed == [True]


def test_settings_dialog_manages_vault_without_touching_real_credman() -> None:
    _qapp()
    vault: dict[str, str] = {}
    cfg = WindfallConfig()
    dlg = SettingsDialog(
        cfg,
        set_secret_fn=lambda v, s: vault.__setitem__(v, s),
        delete_secret_fn=lambda v: vault.pop(v, None) is not None,
        list_vendors_fn=lambda _c=None: sorted(vault.keys()),
    )

    dlg.vendor_combo.setCurrentText("gemini")
    dlg.key_input.setText("AIzaSyFakeTestKey123456789")
    dlg.save_key_btn.click()
    assert vault["gemini"] == "AIzaSyFakeTestKey123456789"
    assert "gemini" in dlg.stored_label.text()
    assert dlg.key_input.text() == ""

    dlg.delete_key_btn.click()
    assert "gemini" not in vault

    dlg.provider_edit.setText("lmstudio:qwen2.5-vl")
    dlg.confirmations_cb.setChecked(False)
    dlg._on_apply()
    assert cfg.provider == "lmstudio:qwen2.5-vl"
    assert cfg.confirmations is False
