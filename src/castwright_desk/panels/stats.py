"""Stats: time on air and recording, the program's frame rate, CPU, and GPU memory.

The clocks tick every second. The GPU gauge shows all memory in use, with the engine's own
share darker inside it, and turns to the warning colour past 85 %. Mirrors the Tauri desk's
``StatsPanel``.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import QFormLayout, QLabel, QSizePolicy, QWidget

from .base import PanelWidget, color, current_theme
from .format import clock, js_round

TICK_MS = 1000
HOT = 0.85
ROWS = ("On air", "Recording", "Program", "CPU")


class Gauge(QWidget):
    """GPU memory: used, the engine's own part of it, and a caption."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.used = 0.0
        self.own = 0.0
        self.text = ""
        self.setFixedHeight(22)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def hot(self) -> bool:
        return self.used > HOT

    def set_values(self, used: float, own: float, text: str) -> None:
        if (used, own, text) != (self.used, self.own, self.text):
            self.used, self.own, self.text = used, own, text
            self.setAccessibleName(text)
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        radius = current_theme().radius_control
        path = QPainterPath()
        path.addRoundedRect(r, radius, radius)
        p.fillPath(path, color("track"))
        p.setClipPath(path)
        fill = QColor(color("warning-border" if self.hot else "accent"))
        own = QColor(fill)
        fill.setAlphaF(fill.alphaF() * 0.35)
        p.fillRect(QRectF(r.left(), r.top(), r.width() * min(1.0, self.used), r.height()), fill)
        p.fillRect(QRectF(r.left(), r.top(), r.width() * min(1.0, self.own), r.height()), own)
        p.setClipping(False)
        p.setPen(color("fg"))
        p.drawText(
            r.adjusted(8, 0, -8, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text,
        )


class StatsPanel(PanelWidget):
    redraw_on = ("status", "live")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-stats-body")
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(6)
        self.values: dict[str, QLabel] = {}
        for key in ROWS:
            name = QLabel(key)
            name.setProperty("cwRole", "muted")
            value = QLabel("—")
            f = QFont(value.font())
            f.setBold(True)
            value.setFont(f)
            value.setObjectName(f"stat-{key.lower().replace(' ', '-')}")
            self.values[key] = value
            form.addRow(name, value)
        self.gauge = Gauge()
        col = self.column(self)
        col.addLayout(form)
        col.addSpacing(6)
        col.addWidget(self.gauge)
        col.addStretch(1)
        self._tick = QTimer(self)
        self._tick.timeout.connect(lambda: self.render("tick"))
        self._tick.start(TICK_MS)
        self.render("all")

    def rows(self, now: float | None = None) -> dict[str, str]:
        now = time.time() if now is None else now
        status = self.state.get("status") or {}
        live = self.state.get("live") or {}
        st = status.get("stats") or {}
        pgm = (status.get("units") or {}).get("program") or {}
        since, rec = live.get("since_unix"), live.get("recording_since_unix")
        cpu = st.get("cpu_percent")
        return {
            "On air": clock(now - since) if live.get("live") and since else "off air",
            "Recording": clock(now - rec) if rec else "not recording",
            "Program": f"{pgm['fps']:.0f} fps" if pgm.get("fps") else "—",
            "CPU": f"{js_round(cpu)} %" if cpu is not None else "—",
        }

    def render(self, change: str = "all") -> None:
        for key, text in self.rows().items():
            self.values[key].setText(text)
        st = (self.state.get("status") or {}).get("stats") or {}
        total, used = st.get("vram_total_mib"), st.get("vram_used_mib")
        if total and used is not None:
            self.gauge.set_values(
                used / total,
                (st.get("vram_own_mib") or 0) / total,
                f"GPU memory {used / 1024:.1f} / {total / 1024:.1f} GB",
            )
            self.gauge.show()
        else:
            self.gauge.hide()
