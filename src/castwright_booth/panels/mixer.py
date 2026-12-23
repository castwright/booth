"""The mixer: a strip per audio source, with its meter, mute and fader.

Strips are kept and updated in place, so a fader being dragged isn't pulled out from under the
mouse; they're only rebuilt when the sources change. Fader moves are sent after a short pause
(:data:`SEND_AFTER_MS`), not every pixel. Mirrors the Tauri desk's ``MixerPanel``.

The fader moves in dB, as on a hardware desk (booth#125): off at the bottom stop, then
:data:`FADER_FLOOR_DB` up to :data:`FADER_KNEE_DB` in 1 dB steps and on up to
:data:`FADER_TOP_DB` in 0.5 dB steps. The engine's volume stays linear (0 to 2): the strip
converts both ways.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QFont, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QWidget,
)

from .base import PanelWidget, color, muted_label, restyle
from .format import db_to_pct, vol_db

SEND_AFTER_MS = 60
#: The fader's range in dB, and where its steps go from 1 dB to 0.5 dB. Position 0 is off.
FADER_FLOOR_DB = -60
FADER_KNEE_DB = -20
FADER_TOP_DB = 6
#: The fader's positions: 0 (off), the 1 dB steps to the knee, then the 0.5 dB steps.
KNEE = 1 + (FADER_KNEE_DB - FADER_FLOOR_DB)
FADER_MAX = KNEE + 2 * (FADER_TOP_DB - FADER_KNEE_DB)
#: Where the meter's colours change, as fractions of its width: the Tauri desk's 70 % and 88 %.
WARN_AT = 0.70
HOT_AT = 0.88


def fader_to_volume(pos: int) -> float:
    """A fader position as the engine's linear volume."""
    if pos <= 0:
        return 0.0
    db = FADER_FLOOR_DB + (pos - 1) if pos <= KNEE else FADER_KNEE_DB + (pos - KNEE) / 2
    # Four significant figures: a short number on the wire that still keeps each step apart.
    return float(f"{min(2.0, 10 ** (db / 20)):.4g}")


def volume_to_fader(v: float) -> int:
    """The engine's linear volume as the nearest fader position. Anything quieter than the
    floor but not off sits on the floor's step, not on off."""
    if v <= 0:
        return 0
    db = 20 * math.log10(v)
    if db <= FADER_KNEE_DB:
        return max(1, round(db - FADER_FLOOR_DB) + 1)
    return min(FADER_MAX, KNEE + round((db - FADER_KNEE_DB) * 2))


class Meter(QWidget):
    """A peak meter, filled to :attr:`pct`. The colours sit at fixed points along the whole
    meter, so a louder peak reaches further into warn and hot rather than recolouring."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.pct = 0.0
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_pct(self, pct: float) -> None:
        if pct != self.pct:
            self.pct = pct
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        radius = r.height() / 2
        track = QPainterPath()
        track.addRoundedRect(r, radius, radius)
        p.fillPath(track, color("track"))
        if self.pct <= 0:
            return
        g = QLinearGradient(r.left(), 0, r.right(), 0)
        ok, warn, hot = color("meter-ok"), color("meter-warn"), color("meter-hot")
        g.setColorAt(0, ok)
        g.setColorAt(WARN_AT - 1e-4, ok)
        g.setColorAt(WARN_AT, warn)
        g.setColorAt(HOT_AT - 1e-4, warn)
        g.setColorAt(HOT_AT, hot)
        g.setColorAt(1, hot)
        p.setClipPath(track)
        p.fillRect(QRectF(r.left(), r.top(), r.width() * self.pct / 100, r.height()), g)


class Strip(QFrame):
    """One source's row."""

    def __init__(self, panel: MixerPanel, source: str) -> None:
        super().__init__()
        self.panel = panel
        self.source = source
        self.setObjectName(f"strip-{source}")
        self.muted = False

        self.name = QLabel()
        f = QFont(self.name.font())
        f.setBold(True)
        self.name.setFont(f)
        self.mute = QPushButton("Mute")
        self.mute.setObjectName("mute")
        self.mute.setMinimumWidth(76)
        self.mute.clicked.connect(self._toggle_mute)
        self.meter = Meter()
        self.fader = QSlider(Qt.Orientation.Horizontal)
        self.fader.setRange(0, FADER_MAX)
        self.fader.setMinimumHeight(26)
        self.fader.valueChanged.connect(self._moved)
        self.db = muted_label()
        self.db.setWordWrap(False)
        self.db.setMinimumWidth(62)
        self.db.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._send = QTimer(self)
        self._send.setSingleShot(True)
        self._send.setInterval(SEND_AFTER_MS)
        self._send.timeout.connect(self._send_volume)

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 6, 0, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)
        grid.addWidget(self.name, 0, 0)
        grid.addWidget(self.mute, 0, 1)
        grid.addWidget(self.meter, 1, 0, 1, 2)
        vol = QHBoxLayout()
        vol.setSpacing(10)
        vol.addWidget(self.fader, 1)
        vol.addWidget(self.db)
        grid.addLayout(vol, 2, 0, 1, 2)
        grid.setColumnStretch(0, 1)

    def show_strip(self, s: dict[str, Any], name: str) -> None:
        self.name.setText(name)
        self.fader.setAccessibleName(f"{name} volume")
        self.muted = bool(s.get("mute"))
        self.mute.setText("Muted" if self.muted else "Mute")
        self.mute.setAccessibleDescription("on" if self.muted else "off")
        restyle(self.mute, "danger" if self.muted else None)
        # Leave a fader alone while it's held or its move is still on the way.
        if not self.fader.isSliderDown() and not self._send.isActive():
            v = float(s.get("volume") or 0)
            self.fader.blockSignals(True)
            self.fader.setValue(volume_to_fader(v))
            self.fader.blockSignals(False)
            self.db.setText(vol_db(v))

    def volume(self) -> float:
        return fader_to_volume(self.fader.value())

    def _moved(self, _value: int) -> None:
        self.db.setText(vol_db(self.volume()))
        self._send.start()

    def _send_volume(self) -> None:
        self.panel.set_audio(self.source, volume=self.volume())

    def _toggle_mute(self) -> None:
        self.panel.set_audio(self.source, mute=not self.muted)


class MixerPanel(PanelWidget):
    redraw_on = ("audio", "meters")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-mixer-body")
        self.strips: dict[str, Strip] = {}
        self.list_host = QWidget()
        self.list = self.column(self.list_host, margins=0, spacing=0)
        self.empty = muted_label("No audio sources in this show.")
        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addWidget(self.list_host)
        col.addWidget(self.empty)
        col.addStretch(1)
        outer = self.column(self)
        outer.addWidget(self.scrolled(inner))
        self.render("all")

    def render(self, change: str = "all") -> None:
        if change == "meters":
            self.meters()
            return
        strips = [s for s in ((self.state.get("audio") or {}).get("strips") or []) if s]
        sources = [s.get("source") for s in strips]
        if list(self.strips) != sources:
            for w in self.strips.values():
                w.deleteLater()
            self.strips = {}
            for src in sources:
                w = Strip(self, src)
                self.strips[src] = w
                self.list.addWidget(w)
        e = self.engine
        for s in strips:
            src = s.get("source")
            self.strips[src].show_strip(s, e.unit_name(src) if e else src)
        self.empty.setVisible(not strips)
        self.meters()

    def meters(self) -> None:
        levels = self.state.get("meters") or {}
        for src, w in self.strips.items():
            w.meter.set_pct(db_to_pct(levels.get(src)))

    def set_audio(self, source: str, **change: Any) -> None:
        if self.engine is not None:
            # A failure shows as the strip staying as the engine has it.
            self.engine.call("audio.set", {"source": source, **change}, err=lambda _why: None)
