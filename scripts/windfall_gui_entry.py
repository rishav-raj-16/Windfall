"""Standalone PyInstaller bootstrap entrypoint using absolute package imports."""

from __future__ import annotations

import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from windfall.core.config import load_config
from windfall.os_win.dpi import ensure_dpi_aware
from windfall.ui.app import WindfallTrayApp, launch_ui


def main() -> int:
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
