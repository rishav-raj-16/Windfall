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


def test_command_popover_first_run_setup_and_clean_execution() -> None:
    _qapp()
    pop = CommandPopover(initial_mode="auto", provider_name="", is_configured=False)
    connected: list[tuple[str, str, str]] = []
    emitted: list[tuple[str, str]] = []
    closed: list[bool] = []
    pop.quick_connect_requested.connect(lambda v, k, s: connected.append((v, k, s)))
    pop.run_requested.connect(lambda goal, mode: emitted.append((goal, mode)))
    pop.window_closed.connect(lambda: closed.append(True))

    # Skydive pill is frameless and always-on-top; drawer auto-opens on first-run setup
    assert bool(pop.windowFlags() & Qt.WindowType.FramelessWindowHint)
    assert bool(pop.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
    assert not pop.setup_card.isHidden()
    assert not pop.run_btn.isEnabled()

    # Submitting empty key prompts user cleanly
    pop.setup_connect_btn.click()
    assert connected == []

    # Entering Gemini key connects and collapses drawer into slim top-center Skydive pill
    pop.setup_key_input.setText("AIzaSyTestKey987654321")
    pop.setup_connect_btn.click()
    assert connected == [("gemini", "AIzaSyTestKey987654321", "gemini:gemini-flash-lite-latest")]

    pop.set_configured_state(True, "gemini:gemini-flash-lite-latest")
    assert pop.setup_card.isHidden()
    assert pop.drawer_panel.isHidden()
    assert pop.height() == CommandPopover.COLLAPSED_HEIGHT

    # Morph pill center into inline typing mode (Ctrl+D / click) and submit a command
    pop.set_typing_mode(True)
    assert pop.center_stack.currentIndex() == 1
    pop.goal_input.setText("open calculator and compute 12% of 500")
    pop.run_btn.click()
    assert emitted == [("open calculator and compute 12% of 500", "auto")]
    assert pop.center_stack.currentIndex() == 0

    # Input and +Add stay enabled even while busy so follow-ups can be chained mid-run
    pop.set_busy(True, "Working...")
    assert pop.goal_input.isEnabled() is True
    assert pop.run_btn.isEnabled() is True
    assert pop.run_btn.text() == "+ Add"

    # Orb & waveform react to audio levels cleanly
    pop.set_audio_level(0.75)
    pop.orb.repaint()
    pop.waveform.repaint()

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

    dlg.provider_edit.setText("gemini:gemini-2.5-flash")
    dlg.confirmations_cb.setChecked(False)
    dlg._on_apply()
    assert cfg.provider == "gemini:gemini-2.5-flash"
    assert cfg.mode == "auto"
    assert cfg.confirmations is False


def test_settings_is_topmost_non_modal_and_hide_quit_work_while_open(monkeypatch) -> None:
    from windfall.ui.app import WindfallTrayApp

    app = _qapp()
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestNonModalKey")
    cfg = WindfallConfig(provider="gemini:gemini-flash-lite-latest")
    tray_app = WindfallTrayApp(app, cfg)
    try:
        tray_app.popover.show()
        tray_app.popover.set_drawer_open(True)
        assert tray_app.popover.height() == CommandPopover.EXPANDED_HEIGHT

        # Clicking Settings collapses the 410px drawer and opens a topmost non-modal dialog
        tray_app.popover.settings_btn.click()
        assert tray_app._settings_dlg is not None
        assert tray_app._settings_dlg.isVisible()
        assert not tray_app._settings_dlg.isModal()
        assert bool(tray_app._settings_dlg.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        assert tray_app.popover.height() == CommandPopover.COLLAPSED_HEIGHT

        # Hide button on pill still responds immediately even while Settings is open!
        tray_app.popover.set_drawer_open(True)
        tray_app.popover.hide_btn.click()
        assert not tray_app.popover.isVisible()

        # Summon pill back and verify Quit button works cleanly
        tray_app.toggle_popover()
        assert tray_app.popover.isVisible()
        quits: list[bool] = []
        tray_app.popover.quit_requested.connect(lambda: quits.append(True))
        tray_app.popover.quit_btn.click()
        assert quits == [True]
    finally:
        tray_app.shutdown()
