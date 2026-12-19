"""Single-file Windows GUI Installer for Windfall (per-user install, shortcuts & uninstaller)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import winreg
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "Windfall"
APP_VERSION = "1.0.0"
PUBLISHER = "Windfall Project"
UNINSTALL_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Windfall"


def default_install_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "Programs" / "Windfall"


def bundled_payload_zip() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1] / "build"))
    return base / "payload.zip"


def bundled_icon_path() -> Path | None:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1] / "assets"))
    for p in (base / "windfall.ico", base / "assets" / "windfall.ico"):
        if p.is_file():
            return p
    return None


def _create_shortcut(lnk_path: Path, target_exe: Path, icon_path: Path, description: str) -> None:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{str(lnk_path).replace(chr(39), chr(39)*2)}'); "
        f"$s.TargetPath = '{str(target_exe).replace(chr(39), chr(39)*2)}'; "
        f"$s.WorkingDirectory = '{str(target_exe.parent).replace(chr(39), chr(39)*2)}'; "
        f"$s.IconLocation = '{str(icon_path).replace(chr(39), chr(39)*2)}'; "
        f"$s.Description = '{description}'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _write_uninstaller(install_dir: Path) -> Path:
    ps1 = install_dir / "Uninstall-Windfall.ps1"
    cmd = install_dir / "Uninstall-Windfall.cmd"
    ps1.write_text(
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        "Get-Process -Name 'Windfall' | Stop-Process -Force\n"
        "Start-Sleep -Milliseconds 500\n"
        "$sm = Join-Path $env:APPDATA 'Microsoft\\Windows\\Start Menu\\Programs\\Windfall.lnk'\n"
        "$dk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Windfall.lnk'\n"
        "Remove-Item -Force $sm, $dk\n"
        f"Remove-Item -Path 'HKCU:\\{UNINSTALL_REG_KEY}' -Recurse -Force\n"
        f"$dir = '{str(install_dir)}'\n"
        'Start-Process cmd.exe -WindowStyle Hidden -ArgumentList '
        '"/c timeout /t 2 /nobreak >nul & rmdir /s /q `\\"$dir`\\""\n',
        encoding="utf-8",
    )
    cmd.write_text(
        "@echo off\r\n"
        "powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden "
        '-File "%~dp0Uninstall-Windfall.ps1"\r\n',
        encoding="utf-8",
    )
    return cmd


def _register_uninstall_entry(install_dir: Path, exe_path: Path, uninstaller_cmd: Path) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_KEY) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, PUBLISHER)
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, str(exe_path))
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{uninstaller_cmd}"')
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)


def perform_install(
    install_dir: Path,
    *,
    desktop_shortcut: bool = True,
    on_progress=None,
) -> Path:
    payload = bundled_payload_zip()
    if not payload.is_file():
        raise FileNotFoundError(f"Installer payload missing: {payload}")

    if install_dir.exists():
        shutil.rmtree(install_dir, ignore_errors=True)
    install_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(payload, "r") as zf:
        members = zf.infolist()
        total = max(1, len(members))
        for idx, member in enumerate(members, 1):
            zf.extract(member, install_dir)
            if on_progress is not None and (idx % 10 == 0 or idx == total):
                on_progress(int(idx * 85 / total))

    exe_path = install_dir / "Windfall.exe"
    ico_path = install_dir / "assets" / "windfall.ico"
    if not ico_path.is_file():
        ico_path = exe_path

    uninstaller = _write_uninstaller(install_dir)
    _register_uninstall_entry(install_dir, exe_path, uninstaller)
    if on_progress is not None:
        on_progress(92)

    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    start_menu_lnk = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Windfall.lnk"
    _create_shortcut(start_menu_lnk, exe_path, ico_path, "Windfall Desktop AI Companion")

    if desktop_shortcut:
        desktop_dir = Path.home() / "Desktop"
        if not desktop_dir.is_dir():
            one_drive_desk = Path.home() / "OneDrive" / "Desktop"
            if one_drive_desk.is_dir():
                desktop_dir = one_drive_desk
        if desktop_dir.is_dir():
            _create_shortcut(desktop_dir / "Windfall.lnk", exe_path, ico_path, "Windfall Desktop AI")

    if on_progress is not None:
        on_progress(100)
    return exe_path


class _InstallWorker(QObject):
    progress = Signal(int)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, target_dir: Path, desktop_shortcut: bool) -> None:
        super().__init__()
        self.target_dir = target_dir
        self.desktop_shortcut = desktop_shortcut

    def run(self) -> None:
        try:
            exe = perform_install(
                self.target_dir,
                desktop_shortcut=self.desktop_shortcut,
                on_progress=self.progress.emit,
            )
            self.succeeded.emit(str(exe))
        except Exception as exc:
            self.failed.emit(str(exc))


class InstallerWindow(QWidget):
    """Dark-glass one-click Windfall Setup wizard."""

    def __init__(self) -> None:
        super().__init__()
        self.install_dir = default_install_dir()
        self._installed_exe: str = ""
        self._thread: QThread | None = None
        self._worker: _InstallWorker | None = None

        self.setWindowTitle("Install Windfall")
        self.setFixedSize(470, 310)
        ico = bundled_icon_path()
        if ico is not None:
            self.setWindowIcon(QIcon(str(ico)))

        self.setStyleSheet(
            """
            QWidget {
                background-color: #080d1a;
                color: #f8fafc;
                font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
            }
            QFrame#card {
                background-color: #10192e;
                border: 1px solid #1e3358;
                border-radius: 14px;
            }
            QLabel#title { font-size: 19px; font-weight: 700; color: #f8fafc; }
            QLabel#sub { font-size: 12px; color: #94a3b8; }
            QCheckBox { font-size: 12px; color: #cbd5e1; spacing: 8px; }
            QProgressBar {
                background-color: #16223d;
                border: none;
                border-radius: 5px;
                height: 10px;
            }
            QProgressBar::chunk { background-color: #00e5ff; border-radius: 5px; }
            QPushButton#primary {
                background-color: #0284c7;
                border: 1px solid #38bdf8;
                color: white;
                font-size: 13px;
                font-weight: 700;
                border-radius: 10px;
                padding: 8px 20px;
            }
            QPushButton#primary:hover { background-color: #0369a1; }
            QPushButton#secondary {
                background-color: #17233f;
                border: 1px solid #283b63;
                color: #cbd5e1;
                border-radius: 10px;
                padding: 8px 16px;
            }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(14)

        title = QLabel(f"Windfall {APP_VERSION} Setup")
        title.setObjectName("title")
        root.addWidget(title)

        sub = QLabel("Ambient Voice & Cursor AI Companion for Windows 10/11")
        sub.setObjectName("sub")
        root.addWidget(sub)

        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)

        dest_lbl = QLabel(f"Install folder:  {self.install_dir}")
        dest_lbl.setObjectName("sub")
        dest_lbl.setWordWrap(True)
        cl.addWidget(dest_lbl)

        self.desktop_cb = QCheckBox("Create Desktop shortcut")
        self.desktop_cb.setChecked(True)
        cl.addWidget(self.desktop_cb)

        self.launch_cb = QCheckBox("Launch Windfall when installation finishes")
        self.launch_cb.setChecked(True)
        cl.addWidget(self.launch_cb)
        root.addWidget(card)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)

        self.status_lbl = QLabel("No administrator rights required.")
        self.status_lbl.setObjectName("sub")
        root.addWidget(self.status_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("secondary")
        self.cancel_btn.clicked.connect(self.close)
        btns.addWidget(self.cancel_btn)

        self.install_btn = QPushButton("Install Windfall")
        self.install_btn.setObjectName("primary")
        self.install_btn.clicked.connect(self._on_install_clicked)
        btns.addWidget(self.install_btn)
        root.addLayout(btns)

    def _on_install_clicked(self) -> None:
        if self._installed_exe:
            if self.launch_cb.isChecked() and Path(self._installed_exe).is_file():
                subprocess.Popen([self._installed_exe], close_fds=True)
            self.close()
            return

        self.install_btn.setEnabled(False)
        self.desktop_cb.setEnabled(False)
        self.status_lbl.setText("Installing Windfall files and creating shortcuts...")

        thread = QThread()
        worker = _InstallWorker(self.install_dir, self.desktop_cb.isChecked())
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self.progress.setValue)
        worker.succeeded.connect(self._on_done)
        worker.failed.connect(self._on_fail)
        worker.succeeded.connect(lambda _p: thread.quit())
        worker.failed.connect(lambda _e: thread.quit())
        self._thread = thread
        self._worker = worker
        thread.start()

    def _on_done(self, exe_path: str) -> None:
        self._installed_exe = exe_path
        self.progress.setValue(100)
        self.status_lbl.setStyleSheet("color: #10b981; font-weight: 600;")
        self.status_lbl.setText("Windfall installed! Available in Start Menu & Desktop.")
        self.cancel_btn.setVisible(False)
        self.install_btn.setText("Finish")
        self.install_btn.setEnabled(True)

    def _on_fail(self, err: str) -> None:
        self.status_lbl.setStyleSheet("color: #ef4444;")
        self.status_lbl.setText(f"Install error: {err}")
        self.install_btn.setEnabled(True)


def main() -> int:
    if "--verify-only" in sys.argv:
        # Smoke-test mode verifying installer UI boots cleanly
        app = QApplication.instance() or QApplication([])
        win = InstallerWindow()
        win.show()
        win.close()
        return 0

    app = QApplication(sys.argv)
    app.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)
    win = InstallerWindow()
    win.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
