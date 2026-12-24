"""A lost mic, loud: the banner under the top bar while any strip's mic is gone
(castwright/castwright#611).

The engine puts ``lost: {reason, since_unix}`` on a strip while its mic is gone — a wireless
transmitter lost, a receiver pulled, a device vanished — and leaves it out once audio's back.
The booth follows that state, not the ``audio.alert`` events, so a reconnect's ``hello``
brings the banner back by itself and it clears on its own. An engine from before the field
never sends it: nothing shows.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from .engine import Engine
from .panels.base import restyle
from .panels.format import lost_of


def lost_strips(state: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``(source, lost)`` for every strip whose mic is gone, in mixer order."""
    strips = (state.get("audio") or {}).get("strips") or []
    out = []
    for s in strips:
        if isinstance(s, dict) and (lost := lost_of(s)) is not None:
            out.append((str(s.get("source") or ""), lost))
    return out


def gone_for(since_unix: Any, now: float | None = None) -> str:
    """How long it's been gone: ``42s``, ``3m 05s``, ``1h 02m``. Empty when the engine
    didn't say."""
    if not isinstance(since_unix, int | float) or isinstance(since_unix, bool):
        return ""
    secs = max(0, int((time.time() if now is None else now) - since_unix))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m {secs % 60:02d}s"
    return f"{secs // 3600}h {secs % 3600 // 60:02d}m"


def lost_line(name: str, lost: dict[str, Any], now: float | None = None) -> str:
    """``Mic: why (gone 1m 05s)``."""
    reason = str(lost.get("reason") or "its input is gone")
    gone = gone_for(lost.get("since_unix"), now)
    return f"{name}: {reason}" + (f" (gone {gone})" if gone else "")


class MicLostBanner(QWidget):
    """A red block under the top bar, a line per lost mic, ticking how long it's been gone.
    Hidden while every mic is there."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mic-lost")
        # A plain QWidget paints no style-sheet background without this.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.engine: Engine | None = None
        #: The clock, for tests.
        self.now: Callable[[], float] = time.time

        self.heading = QLabel()
        self.heading.setObjectName("mic-lost-heading")
        self.heading.setStyleSheet("font-weight: bold;")
        restyle(self.heading, "danger")
        self.body = QLabel()
        self.body.setObjectName("mic-lost-body")
        self.body.setWordWrap(True)
        restyle(self.body, "danger")
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 6, 12, 6)
        col.setSpacing(2)
        col.addWidget(self.heading)
        col.addWidget(self.body)
        restyle(self, "lost")
        #: The lines shown, for tests.
        self.lines: list[str] = []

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

    def render(self) -> None:
        e = self.engine
        lost = lost_strips(e.state) if e is not None and e.is_open else []
        now = self.now()
        self.lines = [lost_line(e.unit_name(src), why, now) for src, why in lost] if e else []
        if self.lines:
            n = len(self.lines)
            self.heading.setText("MIC LOST" if n == 1 else f"{n} MICS LOST")
            self.body.setText("\n".join(self.lines))
            self.setAccessibleName(self.heading.text())
            self.setAccessibleDescription("; ".join(self.lines))
            if not self.tick.isActive():
                self.tick.start()
        else:
            self.tick.stop()
        self.setVisible(bool(self.lines))
