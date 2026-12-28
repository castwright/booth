"""Talking into a muted mic, loud: the banner under the top bar while any strip has someone
talking into it muted (castwright/castwright#874).

The engine puts ``muted_talking: {since_unix}`` on a strip while it's muted and someone's
talking into it, live or recording, and leaves it out once that's over. The booth follows that
state, not the ``audio.alert`` events, so a reconnect's ``hello`` brings the banner back by
itself and it clears on its own. An engine from before the field never sends it: nothing shows.

Each strip gets an Unmute button: the same ``audio.set`` the mixer's mute button sends.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .engine import Engine
from .mic_lost import gone_for
from .panels.base import restyle
from .panels.format import muted_talking_of

HEADING = "Mic muted: you're talking"


def talking_strips(state: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``(source, muted_talking)`` for every strip someone's talking into muted, in mixer
    order."""
    strips = (state.get("audio") or {}).get("strips") or []
    out = []
    for s in strips:
        if isinstance(s, dict) and (talking := muted_talking_of(s)) is not None:
            out.append((str(s.get("source") or ""), talking))
    return out


def talking_line(name: str, talking: dict[str, Any], now: float | None = None) -> str:
    """``Mic (talking for 12s)``."""
    since = gone_for(talking.get("since_unix"), now)
    return name + (f" (talking for {since})" if since else "")


class MutedTalkingBanner(QWidget):
    """A red block under the top bar: the heading, then a row per strip with its name, how long
    it's been, and an Unmute button. Hidden while nobody's talking into a muted mic."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("muted-talking")
        # A plain QWidget paints no style-sheet background without this.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.engine: Engine | None = None
        #: The clock, for tests.
        self.now: Callable[[], float] = time.time

        self.heading = QLabel(HEADING)
        self.heading.setObjectName("muted-talking-heading")
        self.heading.setStyleSheet("font-weight: bold;")
        restyle(self.heading, "danger")
        self.rows_box = QVBoxLayout()
        self.rows_box.setContentsMargins(0, 0, 0, 0)
        self.rows_box.setSpacing(2)
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 6, 12, 6)
        col.setSpacing(2)
        col.addWidget(self.heading)
        col.addLayout(self.rows_box)
        restyle(self, "muted-talking")
        #: The lines shown, for tests.
        self.lines: list[str] = []
        #: Each strip's row: its label and Unmute button, by source id.
        self.rows: dict[str, tuple[QWidget, QLabel, QPushButton]] = {}

        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self.render)
        self.render()

    def set_engine(self, engine: Engine | None) -> None:
        self.engine = engine
        self.render()

    def on_change(self, change: str) -> None:
        if change in ("all", "phase", "audio"):
            self.render()

    def unmute(self, source: str) -> None:
        if self.engine is not None:
            # A failure shows as the banner staying: the strip's still muted.
            self.engine.call("audio.set", {"source": source, "mute": False}, err=lambda _w: None)

    def _row(self, source: str) -> tuple[QWidget, QLabel, QPushButton]:
        if source not in self.rows:
            row = QWidget()
            label = QLabel()
            label.setWordWrap(True)
            restyle(label, "danger")
            button = QPushButton("Unmute")
            button.setObjectName("muted-talking-unmute")
            restyle(button, "danger")
            button.clicked.connect(lambda: self.unmute(source))
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(label, 1)
            line.addWidget(button)
            self.rows_box.addWidget(row)
            self.rows[source] = (row, label, button)
        return self.rows[source]

    def render(self) -> None:
        e = self.engine
        talking = talking_strips(e.state) if e is not None and e.is_open else []
        now = self.now()
        self.lines = []
        for i, (src, t) in enumerate(talking):
            name = e.unit_name(src) if e else src
            line = talking_line(name, t, now)
            self.lines.append(line)
            row, label, button = self._row(src)
            label.setText(line)
            button.setAccessibleName(f"Unmute {name}")
            # In mixer order, whichever strip raised first.
            if self.rows_box.indexOf(row) != i:
                self.rows_box.removeWidget(row)
                self.rows_box.insertWidget(i, row)
        raised = {src for src, _ in talking}
        for src in [s for s in self.rows if s not in raised]:
            row, _label, _button = self.rows.pop(src)
            self.rows_box.removeWidget(row)
            row.deleteLater()
        if self.lines:
            self.setAccessibleName(HEADING)
            self.setAccessibleDescription("; ".join(self.lines))
            if not self.tick.isActive():
                self.tick.start()
        else:
            self.tick.stop()
        self.setVisible(bool(self.lines))
