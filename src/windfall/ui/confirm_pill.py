"""Always-on-top dark-glass confirmation card with fail-closed countdown."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)


class ConfirmPill(QDialog):
    """Floating confirmation dialog for high-risk SafetyGate decisions."""

    def __init__(
        self,
        command_text: str,
        reason: str,
        *,
        risk: int = 8,
        timeout_s: int = 30,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.approved = False
        self._total_ms = max(1000, int(timeout_s) * 1000)
        self._remaining_ms = self._total_ms

        self.setWindowTitle("Windfall Safety Gate")
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Dialog
        )
        self.setModal(True)
        self.setMinimumWidth(430)
        self.setStyleSheet(
            """
            QDialog {
                background-color: #0b1120;
                color: #f8fafc;
            }
            QFrame#shell {
                background-color: #111a2e;
                border: 1.5px solid #f59e0b;
                border-radius: 13px;
            }
            QLabel#badge {
                background-color: #451a03;
                color: #fbbf24;
                border: 1px solid #d97706;
                border-radius: 9px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: 700;
            }
            QLabel#title { font-weight: 700; font-size: 14px; color: #f8fafc; }
            QLabel#cmd {
                background-color: #0b1120;
                border: 1px solid #1e293b;
                border-radius: 7px;
                padding: 8px 10px;
                font-family: "Cascadia Mono", Consolas, monospace;
                font-size: 12px;
                color: #38bdf8;
            }
            QLabel#reason { font-size: 12px; color: #cbd5e1; }
            QLabel#timer { font-size: 11px; color: #94a3b8; }
            QProgressBar {
                background-color: #1e293b;
                border: none;
                border-radius: 3px;
                height: 6px;
            }
            QProgressBar::chunk { background-color: #f59e0b; border-radius: 3px; }
            QPushButton#allow {
                background-color: #059669;
                border: 1px solid #10b981;
                color: white;
                font-weight: 700;
                padding: 7px 16px;
                border-radius: 8px;
            }
            QPushButton#allow:hover { background-color: #047857; }
            QPushButton#cancel {
                background-color: #1e293b;
                border: 1px solid #334155;
                color: #f1f5f9;
                font-weight: 600;
                padding: 7px 14px;
                border-radius: 8px;
            }
            QPushButton#cancel:hover { background-color: #334155; }
            """
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        shell = QFrame()
        shell.setObjectName("shell")
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        self.title_label = QLabel("Safety Gate Approval Required")
        self.title_label.setObjectName("title")
        top_row.addWidget(self.title_label)
        top_row.addStretch()

        self.risk_badge = QLabel(f"RISK {risk}/10")
        self.risk_badge.setObjectName("badge")
        top_row.addWidget(self.risk_badge)
        layout.addLayout(top_row)

        self.cmd_label = QLabel(command_text)
        self.cmd_label.setObjectName("cmd")
        self.cmd_label.setWordWrap(True)
        layout.addWidget(self.cmd_label)

        self.reason_label = QLabel(reason)
        self.reason_label.setObjectName("reason")
        self.reason_label.setWordWrap(True)
        layout.addWidget(self.reason_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, self._total_ms)
        self.progress.setValue(self._total_ms)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)

        btn_row = QHBoxLayout()
        self.countdown_label = QLabel(f"Fail-closed auto-cancel in {timeout_s}s")
        self.countdown_label.setObjectName("timer")
        btn_row.addWidget(self.countdown_label)
        btn_row.addStretch()

        self.cancel_btn = QPushButton("Deny (Esc)")
        self.cancel_btn.setObjectName("cancel")
        self.cancel_btn.clicked.connect(self.deny_action)
        btn_row.addWidget(self.cancel_btn)

        self.allow_btn = QPushButton("Allow Action")
        self.allow_btn.setObjectName("allow")
        self.allow_btn.setDefault(True)
        self.allow_btn.clicked.connect(self.approve_action)
        btn_row.addWidget(self.allow_btn)

        layout.addLayout(btn_row)
        outer.addWidget(shell)

        self._center_top()

        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _center_top(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.adjustSize()
        x = geo.left() + (geo.width() - self.width()) // 2
        y = geo.top() + 36
        self.move(max(12, x), max(12, y))

    def approve_action(self) -> None:
        self.approved = True
        self._timer.stop()
        self.accept()

    def deny_action(self) -> None:
        self.approved = False
        self._timer.stop()
        self.reject()

    def _tick(self) -> None:
        self._remaining_ms = max(0, self._remaining_ms - 100)
        self.progress.setValue(self._remaining_ms)
        secs = (self._remaining_ms + 999) // 1000
        self.countdown_label.setText(f"Fail-closed auto-cancel in {secs}s")
        if self._remaining_ms <= 0:
            self.deny_action()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._timer.stop()
        if not self.approved:
            self.approved = False
        super().closeEvent(event)
