"""Sources and destinations: each unit's name, a state pill and one line of health.

Destinations are the outputs and recordings; while live, the encoders feeding them are listed
first. Hovering a row shows why a unit is down. Mirrors the Tauri desk's ``HealthPanel``.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QWidget

from .base import PanelWidget, color, current_theme, muted_label
from .format import unit_meta

#: The words a pill uses for each unit state. Anything else is shown as the engine says it.
STATE_WORDS = {
    "live": "live",
    "starting": "starting",
    "stalled": "stalled",
    "offline": "offline",
    "stopped": "stopped",
}
#: The theme colours (text, fill) for a state; others are muted text in a bordered pill.
STATE_COLORS = {
    "live": ("ok", "ok-soft"),
    "starting": ("warning", "warning-soft"),
    "stalled": ("warning", "warning-soft"),
    "offline": ("danger", "danger-soft"),
}


class Pill(QWidget):
    """A unit's state, as a small rounded label with a dot."""

    #: State → the pill's words, and → its (text, fill) theme colours.
    words: dict[str, str] = STATE_WORDS
    colors: dict[str, tuple[str, str]] = STATE_COLORS
    #: The words with no state.
    blank = "off air"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state: str | None = None
        self.text = self.blank
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() * 0.85))
        f.setBold(True)
        self.setFont(f)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_state(self, state: str | None) -> None:
        text = self.words.get(state, state) if state else self.blank
        if (state, text) != (self.state, self.text):
            self.state, self.text = state, text
            self.setAccessibleName(text)
            self.updateGeometry()
            self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        h = fm.height() + 4
        return QSize(fm.horizontalAdvance(self.text) + h // 2 + 22, h)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg_key, bg_key = self.colors.get(self.state or "", ("muted", None))
        fg = color(fg_key)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = min(current_theme().radius_control, r.height() / 2)
        path = QPainterPath()
        path.addRoundedRect(r, radius, radius)
        if bg_key:
            p.fillPath(path, color(bg_key))
        else:
            p.setPen(QPen(color("border"), 1))
            p.drawPath(path)
        dot = r.height() * 0.4
        x = r.left() + 8
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fg)
        p.drawEllipse(QRectF(x, r.center().y() - dot / 2, dot, dot))
        p.setPen(fg)
        text_r = QRectF(x + dot + 5, r.top(), r.right() - x - dot - 5, r.height())
        p.drawText(text_r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text)


class Row(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.name = QLabel()
        f = QFont(self.name.font())
        f.setBold(True)
        self.name.setFont(f)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.pill = Pill()
        self.meta = muted_label()
        # Keep the line's room while it's empty: a page that repaints only on a change flips
        # between 0 and a few fps every update, and a row that grew and shrank with it made
        # the whole list below it jump.
        policy = self.meta.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.meta.setSizePolicy(policy)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 6, 0, 6)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)
        grid.addWidget(self.name, 0, 0)
        grid.addWidget(self.pill, 0, 1)
        grid.addWidget(self.meta, 1, 0, 1, 2)
        grid.setColumnStretch(0, 1)

    def show_unit(self, name: str, unit: dict[str, Any] | None, role: str) -> None:
        self.name.setText(name)
        self.pill.set_state(unit.get("state") if unit else None)
        meta = unit_meta(unit, role)
        self.meta.setText(meta)
        self.meta.setVisible(bool(meta))
        self.setToolTip(str(unit.get("reason") or "") if unit else "")


class HealthPanel(PanelWidget):
    redraw_on = ("status", "live")

    def __init__(self, which: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if which not in ("sources", "destinations"):
            raise ValueError(f"not a health panel: {which!r}")
        self.which = which
        self.setObjectName(f"panel-{which}-body")
        self.rows: list[Row] = []
        self.list_host = QWidget()
        self.list = self.column(self.list_host, margins=0, spacing=0)
        self.empty = muted_label(f"No {which} configured.")
        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addWidget(self.list_host)
        col.addWidget(self.empty)
        col.addStretch(1)
        self.column(self).addWidget(self.scrolled(inner))
        self.render("all")

    def entries(self) -> list[tuple[str, dict[str, Any] | None, str]]:
        """``(name, unit status, role)`` for each row, in order."""
        catalog = self.state.get("catalog") or {}
        units = (self.state.get("status") or {}).get("units") or {}

        def of(role: str) -> list[tuple[str, dict[str, Any] | None, str]]:
            return [
                (u.get("name") or u.get("id"), units.get(u.get("id")), role)
                for u in catalog.get("units") or []
                if u.get("role") == role
            ]

        if self.which == "sources":
            return of("source")
        # Encoders only exist while live; show them above the destinations then.
        encoders = [e for e in of("encoder") if e[1]]
        return encoders + of("output") + of("recording")

    def render(self, change: str = "all") -> None:
        entries = self.entries()
        while len(self.rows) > len(entries):
            self.rows.pop().deleteLater()
        while len(self.rows) < len(entries):
            row = Row()
            self.rows.append(row)
            self.list.addWidget(row)
        for row, (name, unit, role) in zip(self.rows, entries, strict=True):
            row.show_unit(name, unit, role)
        self.empty.setVisible(not entries)
