"""Standalone PyInstaller bootstrap entrypoint with crash-safe windowed stdout/stderr logging."""

from __future__ import annotations

import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from windfall.core.config import default_data_dir, load_config
from windfall.os_win.dpi import ensure_dpi_aware
from windfall.ui.app import WindfallTrayApp, launch_ui


def _redirect_null_streams() -> None:
    """Redirect None stdout/stderr in PyInstaller --windowed builds so libraries never crash."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log_dir = default_data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = (log_dir / "windfall.log").open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh
    except Exception:
        pass


def main() -> int:
    _redirect_null_streams()
    if "--self-test" in sys.argv:
        ensure_dpi_aware()
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        tray_app = WindfallTrayApp(app, load_config())
        tray_app.popover.show()
        QTimer.singleShot(200, tray_app.shutdown)
        return int(app.exec())
    return launch_ui()


if __name__ == "__main__":
    raise SystemExit(main())
