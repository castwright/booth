"""The mixer's buses: the headphones (monitor), the guest send, the show's own ``[[bus]]``es and
the strip-by-bus routing grid.

Everything here goes through the engine (``audio.monitor.set``, ``audio.guest.set``,
``audio.bus.set``, ``audio.set`` with ``sends``, and ``edit.apply`` to set a guest send up); the
booth plays no audio itself. On an engine
from before ``audio.bus.set`` (castwright/castwright#773), a ``[[bus]]``'s level and mute are
shown but read-only.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .base import muted_label, restyle
from .format import db_to_pct, vol_db

#: The co-stream walkthrough in the engine's docs.
COSTREAM_DOC = (
    "https://github.com/castwright/castwright/blob/main/docs/audio.md#setting-up-a-co-stream"
)
#: The built-in guest bus's id.
GUEST = "guest"
SEND_AFTER_MS = 60
#: A bus fader's steps: 0 to 2 in hundredths, as a strip's. The engine takes up to 4.
FADER_MAX = 200
#: Why a bus's level and mute are greyed out on an engine without ``audio.bus.set``.
OLD_ENGINE_TIP = (
    "This engine can't change a bus's level or mute: update the engine, or set it in the show file."
)
#: The routing grid's choices for one send: off, before the fader, after it.
SEND_CHOICES: tuple[tuple[str, str | None], ...] = (("—", None), ("Pre", "pre"), ("Post", "post"))


def heading(text: str) -> QLabel:
    label = QLabel(text)
    f = QFont(label.font())
    f.setBold(True)
    label.setFont(f)
    return label


class BusRow(QFrame):
    """One bus: its name, where it plays, a meter, and (when the engine can change them) a
    fader and mute. ``change(**fields)`` sends a level or mute change."""

    def __init__(
        self,
        bus_id: str,
        change: Callable[..., None] | None,
        meter_cls: type[QWidget],
    ) -> None:
        super().__init__()
        self.bus_id = bus_id
        self.setObjectName(f"bus-{bus_id}")
        self.change = change
        self.muted = False
        self.name = heading("")
        self.where = muted_label()
        self.mute = QPushButton("Mute")
        self.mute.setObjectName("mute")
        self.mute.setMinimumWidth(76)
        self.mute.clicked.connect(lambda *_: self._send(mute=not self.muted))
        self.meter = meter_cls()
        self.fader = QSlider(Qt.Orientation.Horizontal)
        self.fader.setRange(0, FADER_MAX)
        self.fader.setMinimumHeight(24)
        self.fader.valueChanged.connect(self._moved)
        self.db = muted_label()
        self.db.setWordWrap(False)
        self.db.setMinimumWidth(62)
        self.db.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(SEND_AFTER_MS)
        self._timer.timeout.connect(lambda: self._send(volume=self.fader.value() / 100))
        if change is None:
            # Shown, not changed: the engine has no call for it.
            self.set_editable(False)

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 6, 0, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        grid.addWidget(self.name, 0, 0)
        grid.addWidget(self.mute, 0, 1)
        grid.addWidget(self.where, 1, 0, 1, 2)
        grid.addWidget(self.meter, 2, 0, 1, 2)
        vol = QHBoxLayout()
        vol.setSpacing(10)
        vol.addWidget(self.fader, 1)
        vol.addWidget(self.db)
        grid.addLayout(vol, 3, 0, 1, 2)
        grid.setColumnStretch(0, 1)

    def show_bus(self, b: dict[str, Any], name: str, where: str) -> None:
        self.name.setText(name)
        self.fader.setAccessibleName(f"{name} level")
        self.where.setText(where)
        self.where.setVisible(bool(where))
        self.muted = bool(b.get("mute"))
        self.mute.setText("Muted" if self.muted else "Mute")
        self.mute.setAccessibleDescription("on" if self.muted else "off")
        restyle(self.mute, "danger" if self.muted else None)
        if not self.fader.isSliderDown() and not self._timer.isActive():
            v = float(b.get("volume") if b.get("volume") is not None else 1)
            self.fader.blockSignals(True)
            self.fader.setValue(round(v * 100))
            self.fader.blockSignals(False)
            self.db.setText(vol_db(v))
        self.meter.set_pct(db_to_pct(b.get("peak_db")))

    def set_editable(self, editable: bool) -> None:
        """Lets the fader and mute change the bus, or greys them out with :data:`OLD_ENGINE_TIP`
        (an engine without the call)."""
        tip = "" if editable else OLD_ENGINE_TIP
        for w in (self.fader, self.mute):
            w.setEnabled(editable)
            w.setToolTip(tip)

    def _moved(self, _v: int) -> None:
        self.db.setText(vol_db(self.fader.value() / 100))
        self._timer.start()

    def _send(self, **fields: Any) -> None:
        if self.change is not None:
            self.change(**fields)


class ProgramRow(QFrame):
    """What goes out: Program's true peak on a meter, with its loudness and what the limiter is
    doing. Read-only here; the master section is set in the show file."""

    def __init__(self, meter_cls: type[QWidget]) -> None:
        super().__init__()
        self.setObjectName("bus-program")
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 6, 0, 6)
        col.setSpacing(4)
        self.name = heading("Program")
        self.meter = meter_cls()
        self.meter.setAccessibleName("Program true peak")
        self.readout = muted_label()
        self.readout.setObjectName("program-readout")
        for w in (self.name, self.meter, self.readout):
            col.addWidget(w)

    def show_program(self, p: dict[str, Any]) -> None:
        """``p`` as ``audio.get``'s ``program`` or the meter push's ``@mix.program``."""
        peak = num(p.get("true_peak_db"))
        self.meter.set_pct(db_to_pct(peak))
        bits = []
        lufs = num(p.get("short_term_lufs"))
        bits.append(f"{fmt_db(lufs)} LUFS" if lufs is not None else "Silent")
        if peak is not None:
            bits.append(f"peak {fmt_db(peak)} dBTP")
        limiting = num(p.get("limiter_db"))
        if limiting is not None and limiting <= -0.1:
            bits.append(f"limiter {fmt_db(limiting)} dB")
        self.readout.setText(" · ".join(bits))


def num(v: Any) -> float | None:
    """A reading as a float, or None for silence or anything that isn't a number."""
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def fmt_db(v: float) -> str:
    """A level with one decimal and a true minus sign."""
    return f"{v:.1f}".replace("-", "−")  # noqa: RUF001


class DevicePicker(QWidget):
    """The headphones' output: none, or one of the engine's output devices."""

    def __init__(self, pick: Callable[[str | None], None], refresh: Callable[[], None]) -> None:
        super().__init__()
        self.pick_cb = pick
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        self.combo.setObjectName("monitor-device")
        self.combo.setAccessibleName("Headphone output")
        # A long device name mustn't widen the whole mixer.
        self.combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.combo.setMinimumContentsLength(8)
        self.combo.setToolTip(
            "Where the headphone mix plays. The engine never falls back to the room speakers."
        )
        self.combo.activated.connect(self._picked)
        self.refresh = QPushButton("↻")
        self.refresh.setObjectName("monitor-devices-refresh")
        self.refresh.setAccessibleName("Look for outputs again")
        self.refresh.setToolTip("Ask the engine for its outputs again")
        self.refresh.clicked.connect(lambda *_: refresh())
        row.addWidget(self.combo, 1)
        row.addWidget(self.refresh)
        self._key: str | None = None

    def show_devices(self, devices: list[dict[str, Any]], current: str | None) -> None:
        outputs = [
            (d.get("name") or d.get("node"), d.get("node"))
            for d in devices
            if isinstance(d, dict) and d.get("kind") == "output" and d.get("node")
        ]
        items: list[tuple[str, str | None]] = [("Plays nowhere", None), *outputs]
        if current and current not in {n for _l, n in outputs}:
            # Set in the show file, or on another machine: keep it, say it isn't listed.
            items.append((f"{current} (not listed)", current))
        key = json.dumps([items, current])
        if key == self._key or self.combo.view().isVisible():
            return
        self._key = key
        self.combo.blockSignals(True)
        self.combo.clear()
        for label, node in items:
            self.combo.addItem(label, node)
        self.combo.setCurrentIndex(max(0, self.combo.findData(current)) if current else 0)
        self.combo.blockSignals(False)

    def _picked(self, i: int) -> None:
        self.pick_cb(self.combo.itemData(i))


class RoutingGrid(QWidget):
    """Strips down the side, buses across the top; each cell is that strip's send to that bus:
    off, pre-fader or post-fader. The guest column is a mix-minus: a strip it leaves out reads
    "Left out", so it's plain why a guest doesn't hear themselves."""

    def __init__(self, set_send: Callable[[str, str, str | None], None]) -> None:
        super().__init__()
        self.setObjectName("routing")
        self.set_send = set_send
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(4)
        self.cells: dict[tuple[str, str], QComboBox] = {}
        self._key: str | None = None

    def show_routing(
        self,
        strips: list[tuple[str, str, dict[str, Any]]],
        buses: list[tuple[str, str]],
    ) -> None:
        """``strips`` as ``(source, name, sends)``, ``buses`` as ``(id, name)``."""
        key = json.dumps([[s for s, n, _ in strips], [n for _s, n, _ in strips], buses])
        if key != self._key:
            self._key = key
            while self.grid.count():
                w = self.grid.takeAt(0).widget()
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()
            self.cells = {}
            for c, (bus_id, bus_name) in enumerate(buses, start=1):
                head = QLabel(f"{bus_name}\n(mix-minus)" if bus_id == GUEST else bus_name)
                head.setAlignment(Qt.AlignmentFlag.AlignCenter)
                if bus_id == GUEST:
                    head.setToolTip(
                        "The guest hears only the strips sent here. Leave their own strip "
                        "(Discord) out, so they never hear themselves come back late."
                    )
                self.grid.addWidget(head, 0, c)
            for r, (src, name, _sends) in enumerate(strips, start=1):
                self.grid.addWidget(QLabel(name), r, 0)
                for c, (bus_id, bus_name) in enumerate(buses, start=1):
                    cell = QComboBox()
                    cell.setObjectName(f"send-{src}-{bus_id}")
                    cell.setAccessibleName(f"{name} to {bus_name}")
                    for label, value in SEND_CHOICES:
                        if value is None and bus_id == GUEST:
                            label = "Left out"
                        cell.addItem(label, value)
                    cell.setToolTip(
                        "Pre: before the fader, so the fader doesn't move it. "
                        "Post: what Program gets, after the fader, mute and ducking."
                    )
                    cell.activated.connect(
                        lambda i, src=src, bus_id=bus_id, cell=cell: self.set_send(
                            src, bus_id, cell.itemData(i)
                        )
                    )
                    self.cells[(src, bus_id)] = cell
                    self.grid.addWidget(cell, r, c)
            self.grid.setColumnStretch(0, 1)
        for src, _name, sends in strips:
            for bus_id, _bus_name in buses:
                cell = self.cells[(src, bus_id)]
                if cell.view().isVisible():
                    continue
                want = sends.get(bus_id) if isinstance(sends, dict) else None
                cell.blockSignals(True)
                cell.setCurrentIndex(max(0, cell.findData(want)) if want else 0)
                cell.blockSignals(False)
                left_out = bus_id == GUEST and not want
                restyle(cell, "accent" if left_out else None)


class GuestHelp(QWidget):
    """What to pick in Discord, who the guest send leaves out, and the co-stream guide. In a show
    with no guest send, the strips to put in one and a button that sets it up."""

    def __init__(self, set_up: Callable[[dict[str, str]], None]) -> None:
        """``set_up(sends)`` asks the engine for a guest send with these strips."""
        super().__init__()
        self.set_up = set_up
        self.setObjectName("guest-help")
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        self.pick = QLabel()
        self.pick.setObjectName("guest-pick")
        self.pick.setWordWrap(True)
        self.pick.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.left_out = muted_label()
        self.left_out.setObjectName("guest-left-out")
        self.doc = QLabel(f'<a href="{COSTREAM_DOC}">Co-stream setup guide</a>')
        self.doc.setObjectName("guest-doc")
        self.doc.setOpenExternalLinks(True)
        self.doc.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        #: The strips the guest would hear, by source id. Only shown while there's no send.
        self.choices: dict[str, QCheckBox] = {}
        self._offered: list[tuple[str, str]] | None = None
        self.choices_box = QWidget()
        self.choices_col = QVBoxLayout(self.choices_box)
        self.choices_col.setContentsMargins(0, 0, 0, 0)
        self.choices_col.setSpacing(2)
        self.add = QPushButton("Set up a guest send")
        self.add.setObjectName("guest-add")
        self.add.setToolTip("Saved to the show. Undo in the scene editor takes it out again.")
        self.add.clicked.connect(lambda *_: self._add())
        self._problem_stays = False
        self.problem = muted_label()
        self.problem.setObjectName("guest-problem")
        self.problem.setVisible(False)
        restyle(self.problem, "danger")
        for w in (self.pick, self.choices_box, self.add, self.problem, self.left_out, self.doc):
            col.addWidget(w)

    def offer(self, strips: list[tuple[str, str, bool]]) -> None:
        """The strips to choose from, as ``(source, name, ticked to begin with)``. Ticks already
        changed stay while the strips are the same."""
        offered = [(src, name) for src, name, _on in strips]
        if offered == self._offered:
            return
        self._offered = offered
        was = {src: box.isChecked() for src, box in self.choices.items()}
        for box in self.choices.values():
            self.choices_col.removeWidget(box)
            box.setParent(None)
            box.deleteLater()
        self.choices = {}
        for src, name, on in strips:
            box = QCheckBox(name)
            box.setObjectName(f"guest-hears-{src}")
            box.setAccessibleName(f"The guest hears {name}")
            box.setChecked(was.get(src, on))
            self.choices[src] = box
            self.choices_col.addWidget(box)

    def _add(self) -> None:
        self.show_problem("")
        # Not twice while the engine is at it.
        self.add.setEnabled(False)
        self.set_up({src: "post" for src, box in self.choices.items() if box.isChecked()})

    def show_problem(self, why: str, set_up: bool = False) -> None:
        """What went wrong. With ``set_up`` the guest send is there all the same, so it stays up
        once the send comes into view."""
        self._problem_stays = set_up
        self.add.setEnabled(True)
        self.problem.setText(why)
        self.problem.setVisible(bool(why))

    def show_guest(self, guest: dict[str, Any] | None, left_out: list[str]) -> None:
        for w in (self.choices_box, self.add):
            w.setVisible(guest is None)
        if guest is not None and not self._problem_stays:
            self.show_problem("")
        if guest is None:
            self.pick.setText(
                "No guest send in this show. Tick what a guest on a call should hear: your mic "
                "and the music, but <b>not the guest's own strip</b> (Discord), or they'll hear "
                "themselves come back late."
            )
            self.left_out.setVisible(False)
            return
        device = guest.get("device")
        if device:
            self.pick.setText(
                "In Discord, <b>Settings → Voice &amp; Video</b>: set <b>Input Device</b> to "
                "<b>Castwright guest</b>, and turn Discord's own noise suppression, echo "
                f"cancellation and gain control off. (PipeWire name: <code>{device}</code>)"
            )
        else:
            self.pick.setText(
                "This engine has no guest mic (it's Linux-only): the guest send mixes and "
                "meters but plays nowhere."
            )
        self.left_out.setText(
            "Left out of the guest send: " + ", ".join(left_out)
            if left_out
            else "Every strip is in the guest send. Leave the guest's own strip out, or they'll "
            "hear themselves."
        )
        self.left_out.setVisible(True)
