"""The mixer: a strip per audio source, with its meter, mute and fader, its headphone (monitor)
mode, its filter chain and its ducking; then the headphones, the buses, the guest send and the
strip-by-bus routing grid.

Strips are kept and updated in place, so a fader being dragged isn't pulled out from under the
mouse; they're only rebuilt when the sources change. Fader moves are sent after a short pause
(:data:`SEND_AFTER_MS`), not every pixel. Every meter — strips, buses, headphones, the guest
send, Program — plus how far a strip is ducked and whether its gate is open come from the
``audio.meters`` push (its ``@mix`` key, castwright/castwright#773). An engine from before that
push has the buses' meters and ducking only in ``audio.get``, so on one the panel reads it again
every :data:`POLL_MS` while it's on screen and there's something to show. Everything goes
through the engine; the booth plays no audio.

The fader moves in dB, as on a hardware desk (booth#125): off at the bottom stop, then
:data:`FADER_FLOOR_DB` up to :data:`FADER_KNEE_DB` in 1 dB steps and on up to
:data:`FADER_TOP_DB` in 0.5 dB steps. The engine's volume stays linear (0 to 2): the strip
converts both ways.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QWidget,
)

from ..engine import is_unknown_method
from .base import PanelWidget, color, muted_label, restyle
from .format import db_to_pct, lost_of, vol_db
from .mixer_buses import (
    GUEST,
    BusRow,
    DevicePicker,
    GuestHelp,
    ProgramRow,
    RoutingGrid,
    heading,
    num,
)
from .mixer_dialogs import DuckingDialog, FilterChainDialog, gate_of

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
#: How often the panel reads the mixer again for the buses' meters and ducking, ms: only on an
#: engine whose meter push has no ``@mix``.
POLL_MS = 500
#: A strip's monitor modes, as the engine names them, and how its button reads.
MONITOR_MODES: tuple[tuple[str, str, str], ...] = (
    ("off", "Phones off", "Not in the headphones; on stream"),
    ("monitor-only", "Phones only", "In the headphones, and taken off the stream"),
    ("monitor-and-output", "Phones + stream", "In the headphones and on stream"),
)
#: Source kinds that capture a voice: turning their monitoring on asks first.
VOICE_KINDS = frozenset({"pipewire-audio", "audio-input"})
#: Ducked by less than this (dB) reads as not ducking.
DUCKED_AT_DB = 0.5
#: The meter push's key for the whole mix: a reserved id, never a strip.
MIX_KEY = "@mix"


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
        #: Thin marks across the meter, as widths 0 to 100: a gate's open and close levels.
        self.marks: list[float] = []
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_pct(self, pct: float) -> None:
        if pct != self.pct:
            self.pct = pct
            self.update()

    def set_marks(self, marks: list[float]) -> None:
        if marks != self.marks:
            self.marks = marks
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        radius = r.height() / 2
        track = QPainterPath()
        track.addRoundedRect(r, radius, radius)
        p.fillPath(track, color("track"))
        if self.pct > 0:
            self._fill(p, r, track)
        if self.marks:
            p.setClipping(False)
            p.setPen(QPen(color("fg"), 1.5))
            for m in self.marks:
                x = r.left() + r.width() * m / 100
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))

    def _fill(self, p: QPainter, r: QRectF, track: QPainterPath) -> None:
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
    """One source's row: name and mute; the meter; the fader; then its headphone mode, filters
    and ducking."""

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

        self.mode = "off"
        self.monitor = QPushButton()
        self.monitor.setObjectName("monitor")
        menu = QMenu(self.monitor)
        self.mode_actions: dict[str, QAction] = {}
        for mode, label, tip in MONITOR_MODES:
            a = menu.addAction(label)
            a.setToolTip(tip)
            a.setCheckable(True)
            a.triggered.connect(
                lambda _c=False, mode=mode: self.panel.set_monitor_mode(self.source, mode)
            )
            self.mode_actions[mode] = a
        self.monitor.setMenu(menu)
        self.filters = QPushButton("Filters")
        self.filters.setObjectName("filters")
        self.filters.setToolTip(
            "The strip's filter chain: noise gate, noise suppression, compressor"
        )
        self.filters.clicked.connect(lambda *_: self.panel.open_filters(self.source))
        self.ducking = QPushButton("Ducking")
        self.ducking.setObjectName("ducking")
        self.ducking.setToolTip("Drop this strip while others talk")
        self.ducking.clicked.connect(lambda *_: self.panel.open_ducking(self.source))
        self.duck_on = QPushButton("Duck")
        self.duck_on.setObjectName("duck-on")
        self.duck_on.setCheckable(True)
        self.duck_on.setToolTip("Turn ducking on or off; the settings are kept")
        self.duck_on.clicked.connect(
            lambda *_: self.panel.duck(self.source, self.duck_on.isChecked())
        )
        self.ducked = QLabel()
        self.ducked.setObjectName("ducked")
        #: Whether a gate is set up (from ``audio.get``), and how far it has the strip ducked.
        self.has_gate = False
        self.has_ducking = False
        self.gate_state = QLabel()
        self.gate_state.setObjectName("gate-state")
        self.gate_state.setVisible(False)
        #: Its mic is gone (castwright/castwright#611): the strip turns red and says why.
        self.lost = QLabel()
        self.lost.setObjectName("mic-lost")
        self.lost.setWordWrap(True)
        self.lost.setVisible(False)
        restyle(self.lost, "danger")
        self.is_lost = False
        self.warning = QLabel()
        self.warning.setObjectName("filters-dropped")
        self.warning.setWordWrap(True)
        restyle(self.warning, "danger")

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 6, 0, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)
        grid.addWidget(self.name, 0, 0)
        grid.addWidget(self.mute, 0, 1)
        grid.addWidget(self.lost, 1, 0, 1, 2)
        level = QHBoxLayout()
        level.setSpacing(8)
        level.addWidget(self.meter, 1)
        level.addWidget(self.gate_state)
        grid.addLayout(level, 2, 0, 1, 2)
        vol = QHBoxLayout()
        vol.setSpacing(10)
        vol.addWidget(self.fader, 1)
        vol.addWidget(self.db)
        grid.addLayout(vol, 3, 0, 1, 2)
        tools = QHBoxLayout()
        tools.setSpacing(6)
        for w in (self.monitor, self.filters, self.ducking):
            tools.addWidget(w)
        tools.addStretch(1)
        grid.addLayout(tools, 4, 0, 1, 2)
        duck = QHBoxLayout()
        duck.setSpacing(10)
        duck.addWidget(self.duck_on)
        duck.addWidget(self.ducked, 1)
        grid.addLayout(duck, 5, 0, 1, 2)
        grid.addWidget(self.warning, 6, 0, 1, 2)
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
        self._show_monitor(str(s.get("monitor") or "off"), name)
        on = [f for f in s.get("filters") or [] if isinstance(f, dict)]
        self.filters.setText(f"Filters · {len(on)}" if on else "Filters")
        self.filters.setAccessibleName(f"{name} filters")
        dropped = [d for d in s.get("filters_dropped") or [] if d]
        self.warning.setText("Filter not running: " + "; ".join(dropped) if dropped else "")
        self.warning.setVisible(bool(dropped))
        restyle(self.filters, "danger" if dropped else ("accent" if on else None))
        gate = gate_of(s)
        self.has_gate = gate is not None
        if gate is None:
            self.meter.set_marks([])
            self.meter.setToolTip("")
        else:
            open_db = float(gate.get("open_db", -40))
            close_db = float(gate.get("close_db", -48))
            self.meter.set_marks([db_to_pct(close_db), db_to_pct(open_db)])
            self.meter.setToolTip(
                f"Noise gate: opens above {open_db:g} dB, closes below {close_db:g} dB (the marks)"
            )
        # Until the meter push says, `audio.get`'s reading (an engine from before #773 has none).
        self.show_gate(s.get("gate_open"))
        d = s.get("ducking") if isinstance(s.get("ducking"), dict) else None
        self.has_ducking = d is not None
        self.duck_on.setVisible(d is not None)
        enabled = bool(d and d.get("enabled", True))
        self.duck_on.setChecked(enabled)
        self.duck_on.setText("Duck on" if enabled else "Duck off")
        self.duck_on.setAccessibleName(f"{name} ducking on")
        restyle(self.ducking, "accent" if d else None)
        self.show_ducked(num(s.get("ducked_db")))
        self.show_lost(lost_of(s), name)

    def show_lost(self, lost: dict[str, Any] | None, name: str) -> None:
        """Red with the reason while its mic is gone; back to normal once it's there."""
        self.is_lost = lost is not None
        why = str((lost or {}).get("reason") or "its input is gone")
        self.lost.setText(f"Mic lost: {why}" if lost else "")
        self.lost.setVisible(self.is_lost)
        self.setAccessibleDescription(f"{name} mic lost: {why}" if lost else "")
        side = 8 if lost else 0
        self.layout().setContentsMargins(side, 6, side, 6)
        restyle(self, "lost" if lost else None)

    def show_ducked(self, ducked: float | None) -> None:
        """How far ducking has the strip down right now, in dB."""
        ducked = ducked or 0.0
        now = self.has_ducking and ducked >= DUCKED_AT_DB
        self.ducked.setText(f"Ducking now −{ducked:.1f} dB" if now else "")  # noqa: RUF001
        self.ducked.setVisible(now)

    def show_gate(self, is_open: Any) -> None:
        """Whether the gate lets sound through right now, beside its marks on the meter. Hidden
        with no gate running, or on an engine that doesn't say."""
        shown = self.has_gate and isinstance(is_open, bool)
        self.gate_state.setVisible(shown)
        if not shown:
            return
        text = "Gate open" if is_open else "Gate shut"
        self.gate_state.setText(text)
        self.gate_state.setAccessibleName(f"{self.name.text()} noise gate")
        self.gate_state.setAccessibleDescription("open" if is_open else "shut")
        self.gate_state.setToolTip(
            "The noise gate is letting sound through"
            if is_open
            else "The noise gate has the strip shut: it's under the close level"
        )
        restyle(self.gate_state, "accent" if is_open else None)

    def _show_monitor(self, mode: str, name: str) -> None:
        self.mode = mode
        label, tip = next(((lb, t) for m, lb, t in MONITOR_MODES if m == mode), (mode, ""))
        self.monitor.setText(label)
        self.monitor.setToolTip(tip)
        self.monitor.setAccessibleName(f"{name} headphones")
        self.monitor.setAccessibleDescription(label)
        for m, a in self.mode_actions.items():
            a.setChecked(m == mode)
        # Off the stream is the one to notice; in the headphones and on stream, an accent.
        restyle(
            self.monitor,
            {"monitor-only": "danger", "monitor-and-output": "accent"}.get(mode),
        )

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
        #: Source id → its kind (``pipewire-audio``…), from ``edit.config``; empty until read.
        self.kinds: dict[str, str] = {}
        #: The engine's audio devices (``audio.devices``), for the headphone picker.
        self.devices: list[dict[str, Any]] = []
        self.filter_kinds: list[dict[str, Any]] | None = None
        self.filter_dialogs: dict[str, FilterChainDialog] = {}
        self.ducking_dialogs: dict[str, DuckingDialog] = {}
        #: ``confirm(title, text)``: asks before something easy to regret. Tests swap it.
        self.confirm: Callable[[str, str], bool] = self._confirm
        self.list_host = QWidget()
        self.list = self.column(self.list_host, margins=0, spacing=0)
        self.empty = muted_label("No audio sources in this show.")

        self.monitor_box = QWidget()
        self.monitor_box.setObjectName("monitor-section")
        mcol = self.column(self.monitor_box, margins=0, spacing=4)
        mcol.addWidget(heading("Headphones"))
        self.device = DevicePicker(self.set_monitor_device, self.load_devices)
        mcol.addWidget(self.device)
        self.monitor_bus = BusRow("monitor", self.set_monitor, Meter)
        mcol.addWidget(self.monitor_bus)

        self.buses_box = QWidget()
        self.buses_box.setObjectName("buses-section")
        self.buses_col = self.column(self.buses_box, margins=0, spacing=0)
        self.buses_col.addWidget(heading("Buses"))
        self.bus_rows: dict[str, BusRow] = {}
        #: The engine answered ``audio.bus.set`` with "no method": buses stay read-only.
        self.bus_api_refused = False
        self._bus_editable: bool | None = None
        self.program_row = ProgramRow(Meter)
        self.guest_bus = BusRow(GUEST, self.set_guest, Meter)
        self.guest_help = GuestHelp(self.add_guest)

        self.routing_box = QWidget()
        self.routing_box.setObjectName("routing-section")
        rcol = self.column(self.routing_box, margins=0, spacing=4)
        rcol.addWidget(heading("Routing"))
        rcol.addWidget(
            muted_label("Program gets every strip after its fader. These are the other buses.")
        )
        self.routing = RoutingGrid(self.set_send)
        rcol.addWidget(self.routing)

        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addWidget(self.list_host)
        col.addWidget(self.empty)
        col.addWidget(self.program_row)
        col.addWidget(self.monitor_box)
        col.addWidget(self.buses_box)
        col.addWidget(self.guest_bus)
        col.addWidget(self.guest_help)
        col.addWidget(self.routing_box)
        col.addStretch(1)
        outer = self.column(self)
        outer.addWidget(self.scrolled(inner))

        self._polling = False
        self.poll = QTimer(self)
        self.poll.setInterval(POLL_MS)
        self.poll.timeout.connect(self._poll)
        self.poll.start()
        self.render("all")

    # ---- drawing ----

    def render(self, change: str = "all") -> None:
        if change == "meters":
            self.meters()
            return
        audio = self.state.get("audio") or {}
        # `@mix` is reserved for the meter push; a strip by that name would be a bad engine.
        strips = [s for s in (audio.get("strips") or []) if s and s.get("source") != MIX_KEY]
        if change == "all":
            # A new connection: maybe another engine, so ask about `audio.bus.set` again.
            self.bus_api_refused = False
            # Strips carry their `kind` on an engine with #773; an older one needs the config.
            if not all("kind" in s for s in strips):
                self._read_kinds()
            self.load_devices()
        sources = [s.get("source") for s in strips]
        if list(self.strips) != sources:
            for w in self.strips.values():
                w.deleteLater()
            self.strips = {}
            for src in sources:
                w = Strip(self, src)
                self.strips[src] = w
                self.list.addWidget(w)
        for s in strips:
            src = s.get("source")
            self.strips[src].show_strip(s, self.name_of(src))
            if src in self.filter_dialogs:
                self.filter_dialogs[src].show_strip(s)
        self.empty.setVisible(not strips)
        self._render_buses(audio, strips)
        self.meters()

    def _render_buses(self, audio: dict[str, Any], strips: list[dict[str, Any]]) -> None:
        program = audio.get("program") if isinstance(audio.get("program"), dict) else None
        self.program_row.setVisible(program is not None and bool(strips))
        if program is not None:
            self.program_row.show_program(program)

        monitor = audio.get("monitor") if isinstance(audio.get("monitor"), dict) else None
        # An engine from before the headphones has no `monitor`: no section for it.
        self.monitor_box.setVisible(monitor is not None and bool(strips))
        if monitor is not None:
            self.device.show_devices(self.devices, monitor.get("device"))
            self.monitor_bus.show_bus(monitor, "Headphone mix", "")

        buses = [b for b in audio.get("buses") or [] if isinstance(b, dict) and b.get("id")]
        ids = [b["id"] for b in buses]
        if list(self.bus_rows) != ids:
            for w in self.bus_rows.values():
                w.deleteLater()
            self.bus_rows = {}
            self._bus_editable = None
            for bus_id in ids:
                row = BusRow(
                    bus_id,
                    lambda bus_id=bus_id, **change: self.set_bus(bus_id, **change),
                    Meter,
                )
                self.bus_rows[bus_id] = row
                self.buses_col.addWidget(row)
        self._show_bus_api()
        for b in buses:
            dev = b.get("device")
            self.bus_rows[b["id"]].show_bus(
                b, b.get("name") or b["id"], f"Plays on {dev}" if dev else "Plays nowhere"
            )
        self.buses_box.setVisible(bool(buses))

        guest = audio.get("guest") if isinstance(audio.get("guest"), dict) else None
        self.guest_bus.setVisible(guest is not None)
        if guest is not None:
            self.guest_bus.show_bus(guest, "Guest send", "A mix-minus for a guest on a call")
        left_out = [
            self.name_of(s.get("source"))
            for s in strips
            if not (isinstance(s.get("sends"), dict) and s["sends"].get(GUEST))
        ]
        # Only voices to begin with. An app's strip might be the music or the guest, and one of
        # those must never go in unasked.
        self.guest_help.offer(
            [
                (src, self.name_of(src), self.is_voice(src))
                for src in (s.get("source") for s in strips)
            ]
        )
        self.guest_help.show_guest(guest, left_out)
        # Only an engine that knows about the guest send says `guest` (null or not).
        self.guest_help.setVisible("guest" in audio and bool(strips))

        cols = [(b["id"], b.get("name") or b["id"]) for b in buses]
        if guest is not None:
            cols.append((GUEST, "Guest"))
        self.routing_box.setVisible(bool(cols) and bool(strips))
        if cols:
            self.routing.show_routing(
                [
                    (s.get("source"), self.name_of(s.get("source")), s.get("sends") or {})
                    for s in strips
                ],
                cols,
            )

    def meters(self) -> None:
        levels = self.state.get("meters") or {}
        for src, w in self.strips.items():
            w.meter.set_pct(db_to_pct(num(levels.get(src))))
        mix = self.mix()
        if mix is None:
            # An engine from before `@mix`: the rest comes from `audio.get` (see `_poll`).
            return
        self._show_bus_api()
        ducked = mix.get("ducked_db") if isinstance(mix.get("ducked_db"), dict) else {}
        gates = mix.get("gate_open") if isinstance(mix.get("gate_open"), dict) else {}
        for src, w in self.strips.items():
            w.show_ducked(num(ducked.get(src)))
            w.show_gate(gates.get(src))
        buses = mix.get("buses") if isinstance(mix.get("buses"), dict) else {}
        for bus_id, row in self.bus_rows.items():
            row.meter.set_pct(db_to_pct(num(buses.get(bus_id))))
        self.monitor_bus.meter.set_pct(db_to_pct(num(mix.get("monitor"))))
        self.guest_bus.meter.set_pct(db_to_pct(num(mix.get("guest"))))
        if isinstance(mix.get("program"), dict):
            self.program_row.show_program(mix["program"])

    def mix(self) -> dict[str, Any] | None:
        """The meter push's ``@mix``, or None on an engine that doesn't send it."""
        mix = self.state.get("mix")
        return mix if isinstance(mix, dict) else None

    def bus_api(self) -> bool:
        """Whether the engine has ``audio.bus.set``. It came with ``@mix`` and strip ``kind``
        (castwright/castwright#773), so either says yes, unless the engine said no."""
        if self.bus_api_refused:
            return False
        strips = (self.state.get("audio") or {}).get("strips") or []
        return self.mix() is not None or any(s and "kind" in s for s in strips)

    def _show_bus_api(self) -> None:
        editable = self.bus_api()
        if editable != self._bus_editable:
            self._bus_editable = editable
            for row in self.bus_rows.values():
                row.set_editable(editable)

    def name_of(self, source: str) -> str:
        e = self.engine
        return e.unit_name(source) if e else source

    def strip_state(self, source: str) -> dict[str, Any] | None:
        for s in (self.state.get("audio") or {}).get("strips") or []:
            if s and s.get("source") == source:
                return s
        return None

    # ---- reading ----

    def _needs_poll(self) -> bool:
        if self.mix() is not None:
            # The meter push carries all of it.
            return False
        audio = self.state.get("audio") or {}
        return bool(
            audio.get("buses")
            or audio.get("monitor")
            or audio.get("guest")
            or any(s and s.get("ducking") for s in audio.get("strips") or [])
        )

    def _poll(self) -> None:
        e = self.engine
        if self._polling or e is None or not e.is_open or not self.isVisible():
            return
        if not self._needs_poll():
            return
        self._polling = True

        def done() -> None:
            self._polling = False

        e.refresh_audio(done)

    def _read_kinds(self) -> None:
        """Which sources are voices, so turning their monitoring on can ask first."""
        e = self.engine
        if e is None or not e.is_open:
            return

        def got(cfg: Any) -> None:
            srcs = cfg.get("sources") if isinstance(cfg, dict) else None
            if isinstance(srcs, list):
                self.kinds = {
                    s["id"]: str(s.get("kind") or "")
                    for s in srcs
                    if isinstance(s, dict) and s.get("id")
                }

        e.call("edit.config", ok=got, err=lambda _why: None)

    def load_devices(self) -> None:
        e = self.engine
        if e is None or not e.is_open:
            return

        def got(r: Any) -> None:
            d = r.get("devices") if isinstance(r, dict) else None
            self.devices = d if isinstance(d, list) else []
            self.render("audio")

        e.call("audio.devices", ok=got, err=lambda _why: None)

    def load_filter_kinds(self, done: Callable[[list[dict[str, Any]]], None]) -> None:
        if self.filter_kinds is not None:
            done(self.filter_kinds)
            return
        e = self.engine
        if e is None:
            return

        def got(r: Any) -> None:
            k = r.get("filters") if isinstance(r, dict) else None
            self.filter_kinds = k if isinstance(k, list) else []
            done(self.filter_kinds)

        e.call("audio.filters", ok=got, err=lambda _why: None)

    def is_voice(self, source: str) -> bool:
        """A mic or other captured input, by the strip's ``kind`` (or, on an older engine, the
        config's). Before either says, any strip with an input state (except an idle app)
        counts, to be on the safe side."""
        s = self.strip_state(source) or {}
        if isinstance(s.get("kind"), str):
            return s["kind"] in VOICE_KINDS
        if source in self.kinds:
            return self.kinds[source] in VOICE_KINDS
        return "input" in s and s.get("input") != "idle"

    # ---- changes ----

    def _call(self, method: str, params: dict[str, Any]) -> None:
        if self.engine is not None:
            # A failure shows as the control staying as the engine has it.
            self.engine.call(method, params, err=lambda _why: None)

    def set_audio(self, source: str, **change: Any) -> None:
        self._call("audio.set", {"source": source, **change})

    def set_send(self, source: str, bus: str, point: str | None) -> None:
        self.set_audio(source, sends={bus: point})

    def set_monitor_mode(self, source: str, mode: str) -> None:
        w = self.strips.get(source)
        before = w.mode if w else "off"
        if (
            mode != "off"
            and before == "off"
            and self.is_voice(source)
            and not self.confirm(
                "Hear yourself?",
                f"Put {self.name_of(source)} in the headphones? You'll hear yourself a moment "
                "late, which is usually worse than not hearing yourself at all.",
            )
        ):
            if w:
                w._show_monitor(before, self.name_of(source))
            return
        self._call("audio.monitor.mode", {"source": source, "mode": mode})

    def set_monitor(self, **change: Any) -> None:
        self._call("audio.monitor.set", change)

    def set_monitor_device(self, device: str | None) -> None:
        self.set_monitor(device=device)

    def set_bus(self, bus: str, **change: Any) -> None:
        e = self.engine
        if e is None:
            return

        def failed(why: str) -> None:
            if is_unknown_method(why):
                # An engine from before #773 after all: read-only, saying why.
                self.bus_api_refused = True
            # Back to the engine's level and mute.
            self.render("audio")

        e.call("audio.bus.set", {"bus": bus, **change}, err=failed)

    def set_guest(self, **change: Any) -> None:
        self._call("audio.guest.set", change)

    def add_guest(self, sends: dict[str, str]) -> None:
        """Sets up the guest send. The engine's ``scene.edited`` brings it into view."""
        e = self.engine
        if e is None or not e.is_open:
            self.guest_help.show_problem("Not connected to the engine.")
            return

        def done(result: Any) -> None:
            change = result.get("change") if isinstance(result, dict) else None
            why = change.get("save_error") if isinstance(change, dict) else None
            if why:
                self.guest_help.show_problem(
                    f"Set up, but not saved to the show file: {why}", set_up=True
                )
            else:
                self.guest_help.show_problem("")

        def failed(why: str) -> None:
            if "add-guest" in why:
                # "unknown variant `add-guest`": an engine from before it.
                why = (
                    "this engine is too old for it. Update the engine, or add an [audio.guest] "
                    "table to the show file."
                )
            self.guest_help.show_problem(f"Couldn't set it up: {why}")

        e.call("edit.apply", {"op": "add-guest", "guest": {"sends": sends}}, ok=done, err=failed)

    def duck(self, source: str, enabled: bool) -> None:
        self._call("audio.duck", {"source": source, "enabled": enabled})

    def open_filters(self, source: str) -> None:
        s = self.strip_state(source)
        if s is None:
            return
        dlg = self.filter_dialogs.get(source)
        if dlg is None:
            dlg = FilterChainDialog(
                self.name_of(source),
                s,
                lambda change, source=source: self.set_audio(source, **change),
                self.load_filter_kinds,
                self,
            )
            dlg.finished.connect(lambda _r, source=source: self.filter_dialogs.pop(source, None))
            self.filter_dialogs[source] = dlg
        dlg.show()
        dlg.raise_()

    def open_ducking(self, source: str) -> None:
        s = self.strip_state(source)
        if s is None:
            return
        dlg = self.ducking_dialogs.get(source)
        if dlg is None:
            others = [(o, self.name_of(o)) for o in self.strips if o != source]
            dlg = DuckingDialog(
                self.name_of(source),
                s,
                others,
                lambda change, source=source: self.set_audio(source, **change),
                self,
            )
            dlg.finished.connect(lambda _r, source=source: self.ducking_dialogs.pop(source, None))
            self.ducking_dialogs[source] = dlg
        else:
            dlg.show_strip(s)
        dlg.show()
        dlg.raise_()

    def _confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes
