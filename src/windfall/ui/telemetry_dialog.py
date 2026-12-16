"""6-Clock Run Telemetry Inspector dialog for reviewing recorded Windfall runs."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .theme import APP_STYLESHEET


class TelemetryDialog(QDialog):
    """Displays Observe/Transport/Infer/Dispatch/React/Verify clocks for a recorded run."""

    def __init__(self, run_file: Path, parent=None) -> None:
        super().__init__(parent)
        self.run_file = run_file
        self.setWindowTitle(f"Windfall 6-Clock Telemetry — {run_file.name}")
        self.setMinimumSize(780, 440)
        self.setStyleSheet(APP_STYLESHEET)

        start_ev: dict = {}
        end_ev: dict = {}
        steps: list[dict] = []
        if run_file.is_file():
            for raw in run_file.read_text(encoding="utf-8").splitlines():
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                kind = obj.get("event")
                if kind in {"start", "run_start"}:
                    start_ev = obj
                elif kind == "step":
                    steps.append(obj)
                elif kind in {"end", "run_end"}:
                    end_ev = obj

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(4)

        goal = start_ev.get("goal", "(unknown goal)")
        status = str(end_ev.get("status", "in-progress")).upper()
        mode = start_ev.get("mode", "-")
        prov = start_ev.get("provider", "-")
        dec = start_ev.get("decider", "-")
        elapsed = end_ev.get("elapsed_s", 0.0)

        title = QLabel(f"Goal: {goal}")
        title.setObjectName("brandTitle")
        card_layout.addWidget(title)

        meta = QLabel(
            f"Status: {status}   ·   Mode: {mode}   ·   Planner: {prov}   ·   "
            f"Decider: {dec}   ·   Elapsed: {elapsed:.2f}s"
        )
        meta.setObjectName("muted")
        card_layout.addWidget(meta)

        if end_ev.get("summary"):
            summary_lbl = QLabel(f"Summary: {end_ev['summary']}")
            summary_lbl.setStyleSheet("color: #38bdf8; font-weight: 600;")
            card_layout.addWidget(summary_lbl)
        root.addWidget(card)

        cols = [
            "Step",
            "Command",
            "Channel",
            "Observe",
            "Trans",
            "Infer",
            "Dispatch",
            "React",
            "Verify",
            "Result",
        ]
        self.table = QTableWidget(len(steps), len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        for row_idx, st in enumerate(steps):
            ok = bool(st.get("ok", False))
            res_txt = "OK" if ok else f"ERR: {st.get('error', 'failed')}"
            values = [
                f"{st.get('turn', 0)}.{st.get('step', 0)}",
                str(st.get("command", "")),
                str(st.get("via", "")),
                f"{float(st.get('observe_ms', 0.0)):.1f} ms",
                f"{float(st.get('transport_ms', 0.0)):.1f} ms",
                f"{float(st.get('infer_ms', 0.0)):.1f} ms",
                f"{float(st.get('dispatch_ms', 0.0)):.1f} ms",
                f"{float(st.get('react_ms', 0.0)):.1f} ms",
                f"{float(st.get('verify_ms', 0.0)):.1f} ms",
                res_txt,
            ]
            for col_idx, val in enumerate(values):
                item = QTableWidgetItem(val)
                if col_idx >= 3 and col_idx <= 8:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if col_idx == 9:
                    item.setForeground(QColor("#10b981" if ok else "#ef4444"))
                self.table.setItem(row_idx, col_idx, item)

        root.addWidget(self.table, stretch=1)

        footer = QHBoxLayout()
        path_lbl = QLabel(str(run_file))
        path_lbl.setObjectName("muted")
        footer.addWidget(path_lbl)
        footer.addStretch()

        close_btn = QPushButton("Close")
        close_btn.setObjectName("secondary")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)
