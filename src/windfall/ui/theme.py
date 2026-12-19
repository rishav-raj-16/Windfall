"""Obsidian Glass-Dark stylesheet and crisp QPainter vector icons for Windfall UI."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

STATE_COLORS: dict[str, str] = {
    "Idle": "#38bdf8",
    "Listening": "#00e5ff",
    "Thinking": "#a855f7",
    "Working": "#10b981",
    "Speaking": "#22d3ee",
    "Waiting": "#f59e0b",
    "Done": "#10b981",
    "Error": "#ef4444",
    "Stopped": "#ef4444",
}

APP_STYLESHEET = """
QWidget {
    background-color: #0b1120;
    color: #f1f5f9;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
}
QDialog {
    background-color: #0b1120;
    color: #f1f5f9;
}
QFrame#card {
    background-color: #111a2e;
    border: 1px solid #1e2d4a;
    border-radius: 10px;
}
QFrame#banner {
    background-color: #13233f;
    border: 1px solid #0284c7;
    border-radius: 9px;
}
QLabel {
    background: transparent;
}
QLabel#brandTitle {
    font-size: 16px;
    font-weight: 700;
    color: #f8fafc;
}
QLabel#brandSub {
    font-size: 11px;
    color: #94a3b8;
}
QLabel#sectionTitle {
    font-size: 11px;
    font-weight: 700;
    color: #94a3b8;
    letter-spacing: 0.5px;
}
QLabel#muted {
    font-size: 11px;
    color: #94a3b8;
}
QLineEdit, QComboBox {
    background-color: #141f38;
    border: 1px solid #263656;
    border-radius: 8px;
    padding: 7px 10px;
    color: #f8fafc;
    selection-background-color: #0284c7;
}
QLineEdit:focus, QComboBox:focus {
    border: 1px solid #38bdf8;
    background-color: #172544;
}
QLineEdit#commandInput {
    font-size: 13px;
    padding: 9px 12px;
    border-radius: 9px;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QListWidget, QTableWidget {
    background-color: #0f172a;
    border: 1px solid #1e293b;
    border-radius: 9px;
    padding: 4px;
    outline: none;
}
QListWidget::item {
    padding: 6px 8px;
    border-radius: 6px;
    margin-bottom: 2px;
}
QListWidget::item:selected {
    background-color: #1e3a5f;
    color: #f8fafc;
}
QListWidget::item:hover {
    background-color: #16223b;
}
QHeaderView::section {
    background-color: #141f38;
    color: #94a3b8;
    font-weight: 600;
    font-size: 11px;
    border: none;
    border-bottom: 1px solid #263656;
    padding: 6px 8px;
}
QPushButton {
    background-color: #2563eb;
    color: #ffffff;
    font-weight: 600;
    border: 1px solid #3b82f6;
    border-radius: 8px;
    padding: 7px 13px;
}
QPushButton:hover {
    background-color: #1d4ed8;
}
QPushButton:disabled {
    background-color: #1e293b;
    border-color: #334155;
    color: #64748b;
}
QPushButton#demo {
    background-color: #0d9488;
    border-color: #14b8a6;
}
QPushButton#demo:hover {
    background-color: #0f766e;
}
QPushButton#stop {
    background-color: #dc2626;
    border-color: #ef4444;
}
QPushButton#stop:hover {
    background-color: #b91c1c;
}
QPushButton#secondary {
    background-color: #17223b;
    border: 1px solid #28395c;
    color: #e2e8f0;
    font-weight: 600;
    padding: 6px 10px;
}
QPushButton#secondary:hover {
    background-color: #1f2e4d;
    border-color: #38bdf8;
}
QPushButton#providerPill {
    background-color: #132038;
    border: 1px solid #294066;
    border-radius: 12px;
    color: #38bdf8;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 10px;
}
QPushButton#providerPill:hover {
    background-color: #192b4b;
    border-color: #38bdf8;
}
QPushButton#modeSeg {
    background-color: #141f36;
    border: 1px solid #243454;
    border-radius: 7px;
    color: #94a3b8;
    font-weight: 600;
    padding: 6px 10px;
}
QPushButton#modeSeg:hover {
    color: #e2e8f0;
    background-color: #1a2845;
}
QPushButton#modeSeg:checked {
    background-color: #0284c7;
    border-color: #38bdf8;
    color: #ffffff;
}
QPushButton#chip {
    background-color: #131d33;
    border: 1px solid #223252;
    border-radius: 11px;
    color: #cbd5e1;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 10px;
}
QPushButton#chip:hover {
    background-color: #1a2947;
    border-color: #38bdf8;
    color: #ffffff;
}
QPushButton#mic {
    background-color: #172542;
    border: 1px solid #2b4270;
    color: #38bdf8;
    font-weight: 700;
    padding: 7px 11px;
}
QPushButton#mic:hover {
    background-color: #1e3158;
    border-color: #38bdf8;
}
QPushButton#micActive {
    background-color: #be123c;
    border: 1px solid #fb7185;
    color: #ffffff;
    font-weight: 700;
    padding: 7px 11px;
}
QCheckBox {
    color: #cbd5e1;
    spacing: 6px;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid #3b4f75;
    background-color: #141f38;
}
QCheckBox::indicator:checked {
    background-color: #0284c7;
    border-color: #38bdf8;
}
QScrollBar:vertical {
    background: #0b1120;
    width: 8px;
    margin: 0px;
}
QScrollBar::handle:vertical {
    background: #263656;
    min-height: 24px;
    border-radius: 4px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""


def make_orb_pixmap(color_hex: str, size: int = 14) -> QPixmap:
    """Render a glowing status orb pixmap."""
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = QColor(color_hex)
    halo = QColor(c.red(), c.green(), c.blue(), 65)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(halo)
    painter.drawEllipse(0, 0, size, size)
    painter.setBrush(c)
    pad = max(2, size // 4)
    painter.drawEllipse(pad, pad, size - pad * 2, size - pad * 2)
    painter.end()
    return pix


def make_mic_icon(color_hex: str = "#38bdf8", size: int = 16) -> QIcon:
    """Draw a crisp vector microphone icon without external image assets."""
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = QColor(color_hex)
    p.setPen(QPen(col, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(col)
    p.drawRoundedRect(QRectF(size * 0.36, size * 0.12, size * 0.28, size * 0.46), 3.0, 3.0)
    p.setBrush(Qt.BrushStyle.NoBrush)
    arc = QPainterPath()
    arc.moveTo(QPointF(size * 0.22, size * 0.46))
    arc.cubicTo(
        QPointF(size * 0.22, size * 0.78),
        QPointF(size * 0.78, size * 0.78),
        QPointF(size * 0.78, size * 0.46),
    )
    p.drawPath(arc)
    p.drawLine(QPointF(size * 0.5, size * 0.72), QPointF(size * 0.5, size * 0.88))
    p.drawLine(QPointF(size * 0.34, size * 0.88), QPointF(size * 0.66, size * 0.88))
    p.end()
    return QIcon(pix)


def make_speaker_icon(*, muted: bool = False, color_hex: str = "#38bdf8", size: int = 16) -> QIcon:
    """Draw a crisp speaker / TTS voice output icon."""
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = QColor(color_hex)
    p.setPen(QPen(col, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(col)
    cone = QPainterPath()
    cone.moveTo(size * 0.16, size * 0.38)
    cone.lineTo(size * 0.34, size * 0.38)
    cone.lineTo(size * 0.54, size * 0.20)
    cone.lineTo(size * 0.54, size * 0.80)
    cone.lineTo(size * 0.34, size * 0.62)
    cone.lineTo(size * 0.16, size * 0.62)
    cone.closeSubpath()
    p.drawPath(cone)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if muted:
        p.setPen(QPen(QColor("#ef4444"), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(size * 0.64, size * 0.36), QPointF(size * 0.86, size * 0.64))
        p.drawLine(QPointF(size * 0.86, size * 0.36), QPointF(size * 0.64, size * 0.64))
    else:
        wave = QPainterPath()
        wave.moveTo(size * 0.66, size * 0.34)
        wave.quadTo(size * 0.84, size * 0.50, size * 0.66, size * 0.66)
        p.drawPath(wave)
    p.end()
    return QIcon(pix)


def make_handsfree_icon(color_hex: str = "#00e5ff", size: int = 16) -> QIcon:
    """Draw a multi-bar voice waveform icon for continuous Hands-Free mode."""
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor(color_hex), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    heights = (0.28, 0.58, 0.82, 0.52, 0.30)
    for idx, h in enumerate(heights):
        x = size * (0.18 + idx * 0.16)
        y1 = size * (0.5 - h * 0.5)
        y2 = size * (0.5 + h * 0.5)
        p.drawLine(QPointF(x, y1), QPointF(x, y2))
    p.end()
    return QIcon(pix)


def make_stop_icon(color_hex: str = "#ffffff", size: int = 14) -> QIcon:
    """Draw a rounded stop square icon."""
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color_hex))
    p.drawRoundedRect(QRectF(size * 0.22, size * 0.22, size * 0.56, size * 0.56), 2.2, 2.2)
    p.end()
    return QIcon(pix)


def make_chevron_icon(*, expanded: bool = False, color_hex: str = "#cbd5e1", size: int = 14) -> QIcon:
    """Draw an up/down chevron for the Skydive drawer toggle."""
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor(color_hex), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    path = QPainterPath()
    if expanded:
        path.moveTo(size * 0.24, size * 0.64)
        path.lineTo(size * 0.50, size * 0.36)
        path.lineTo(size * 0.76, size * 0.64)
    else:
        path.moveTo(size * 0.24, size * 0.38)
        path.lineTo(size * 0.50, size * 0.66)
        path.lineTo(size * 0.76, size * 0.38)
    p.drawPath(path)
    p.end()
    return QIcon(pix)
