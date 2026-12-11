"""A camera source's controls in the editor's properties (castwright/castwright#439):
exposure, white balance, focus, pan/tilt/zoom — whatever the device lists.

The engine reads and sets them at ``/sources/{id}/controls``. A slider being dragged sends
``"save": false`` so the camera follows the hand; the release saves, which is one edit, undone
like any other. Checkboxes, menus and typed numbers save at once. Buttons act once and aren't
saved.

The widgets are built once per camera and then only updated, so a drag or a typed number keeps
its focus when an answer, or another desk's change (``source.controls``), comes back. A control
an automatic mode overrides is greyed out, and turns on again when the mode is switched off.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

Ok = Callable[[Any], None]
Err = Callable[[str], None]
#: GET the controls: (source id, ok, err).
Getter = Callable[[str, Ok, Err], None]
#: POST values: (source id, values, save, ok, err).
Setter = Callable[[str, dict[str, int], bool, Ok, Err], None]

#: How often a drag sends where the slider is, at most.
DRAG_MS = 80

#: The device's groups, as people say them.
GROUPS = {"User Controls": "Picture", "Camera Controls": "Camera"}

INACTIVE_TIP = "Set by an automatic mode: switch that off to set this by hand."


def _reason(skipped: dict[str, Any]) -> str:
    reason = str(skipped.get("reason", ""))
    return "its automatic mode is on" if reason.startswith("inactive") else reason


def engine_backend(engine: Any) -> tuple[Getter, Setter]:
    """The routes on ``engine`` (an :class:`~castwright_booth.engine.Engine`)."""

    def get(source: str, ok: Ok, err: Err) -> None:
        engine.http("GET", f"/sources/{source}/controls", ok=ok, err=err)

    def post(source: str, values: dict[str, int], save: bool, ok: Ok, err: Err) -> None:
        body = {"values": values, "save": save}
        engine.http("POST", f"/sources/{source}/controls", body, ok=ok, err=err)

    return get, post


class _ScaledSpin(QSpinBox):
    """A number box for a value kept in tenths or hundredths: -6 shows as -0.6."""

    def __init__(self, decimals: int) -> None:
        super().__init__()
        self.decimals = decimals
        self.scale = 10**decimals

    def textFromValue(self, v: int) -> str:
        return f"{v / self.scale:.{self.decimals}f}"

    def valueFromText(self, text: str) -> int:
        try:
            return round(float(text.replace(self.suffix(), "").strip()) * self.scale)
        except ValueError:
            return self.value()

    def validate(self, text: str, pos: int):  # type: ignore[override]
        from PySide6.QtGui import QValidator

        body = text.replace(self.suffix(), "").strip()
        if body in ("", "-", "+", ".", "-.", "+."):
            return QValidator.State.Intermediate, text, pos
        try:
            float(body)
        except ValueError:
            return QValidator.State.Invalid, text, pos
        return QValidator.State.Acceptable, text, pos


class _Int:
    """A slider and a number box that follow each other."""

    def __init__(self, c: dict[str, Any], send: Callable[[int, bool], None]) -> None:
        self.send = send
        self.slider = QSlider(Qt.Orientation.Horizontal)
        decimals = int(c.get("decimals") or 0)
        self.box = _ScaledSpin(decimals) if decimals else QSpinBox()
        if c.get("unit"):
            self.box.setSuffix(f" {c['unit']}")
        step = max(1, int(c.get("step", 1)))
        for w in (self.slider, self.box):
            w.setRange(int(c["min"]), int(c["max"]))
            w.setSingleStep(step)
            w.setAccessibleName(c["name"])
        self.slider.setPageStep(step * 10)
        self.slider.setObjectName(f"camera-{c['id']}")
        self.box.setObjectName(f"camera-{c['id']}-value")
        self._quiet = False
        self._pending: int | None = None
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.setInterval(DRAG_MS)
        self.timer.timeout.connect(self._drag_send)
        self.slider.valueChanged.connect(self._slid)
        self.slider.sliderReleased.connect(self._released)
        self.box.editingFinished.connect(self._typed)

    @property
    def busy(self) -> bool:
        return self.slider.isSliderDown() or self.box.hasFocus()

    def show(self, value: int | None) -> None:
        if value is None or self.busy:
            return
        self._quiet = True
        self.slider.setValue(value)
        self.box.setValue(value)
        self._quiet = False

    def enable(self, on: bool) -> None:
        for w in (self.slider, self.box):
            w.setEnabled(on)
            w.setToolTip("" if on else INACTIVE_TIP)

    def _slid(self, v: int) -> None:
        if self._quiet:
            return
        self._quiet = True
        self.box.setValue(v)
        self._quiet = False
        if self.slider.isSliderDown():
            self._pending = v
            if not self.timer.isActive():
                self.timer.start()
        else:
            # A click on the track or a key: one step, saved.
            self.send(v, True)

    def _drag_send(self) -> None:
        if self._pending is not None and self.slider.isSliderDown():
            self.send(self._pending, False)
        self._pending = None

    def _released(self) -> None:
        self.timer.stop()
        self._pending = None
        self.send(self.slider.value(), True)

    def _typed(self) -> None:
        v = self.box.value()
        if v != self.slider.value():
            self._quiet = True
            self.slider.setValue(v)
            self._quiet = False
            self.send(v, True)


class CameraControls(QWidget):
    """The controls of one camera source, or nothing."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("editor-camera")
        self.get: Getter | None = None
        self.post: Setter | None = None
        self.source: str | None = None
        self.controls: dict[str, dict[str, Any]] = {}
        self.ints: dict[str, _Int] = {}
        self.others: dict[str, QWidget] = {}
        self._layout_key: tuple[str, ...] | None = None
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        self.heading = QLabel("<b>Camera</b>")
        col.addWidget(self.heading)
        self.note = QLabel()
        self.note.setObjectName("editor-camera-note")
        self.note.setWordWrap(True)
        self.note.setProperty("cwRole", "muted")
        col.addWidget(self.note)
        self.grid_box = QWidget()
        self.grid = QGridLayout(self.grid_box)
        self.grid.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self.grid_box)
        self.reset_btn = QPushButton("Reset to the camera's defaults")
        self.reset_btn.setObjectName("editor-camera-reset")
        self.reset_btn.clicked.connect(self.reset)
        col.addWidget(self.reset_btn)
        self.hide()

    def set_backend(self, get: Getter | None, post: Setter | None) -> None:
        self.get, self.post = get, post
        self.source = None

    def show_source(self, source: str | None) -> None:
        """Shows ``source``'s controls (a ``v4l2`` source), or hides for anything else. The
        same source again keeps what's drawn."""
        if source is None or self.get is None:
            self.source = None
            self.hide()
            return
        if source == self.source:
            return
        self.source = source
        self._clear()
        self.note.setText("Reading the camera…")
        self.note.show()
        self.show()
        self.refresh()

    def refresh(self) -> None:
        if self.source is None or self.get is None:
            return
        src = self.source
        self.get(src, lambda r: self._got(src, r), lambda m: self._failed(src, m))

    def take_event(self, d: dict[str, Any]) -> None:
        """``source.controls`` from the engine: someone set this camera."""
        if d.get("source") == self.source:
            self._update(d.get("controls") or [])

    # ---- answers ----

    def _got(self, src: str, reply: Any) -> None:
        if src != self.source or not isinstance(reply, dict):
            return
        controls = reply.get("controls") or []
        if not controls:
            self._clear()
            self.note.setText("This camera has no controls to set.")
            return
        self.note.hide()
        self._update(controls)
        if all(c.get("read_only") for c in controls):
            # A Mevo held by its own app answers with its status only (castwright#444).
            self.reset_btn.hide()
            self.note.setText(
                "Only the camera's status for now: another app holds its controls. "
                "Close it there to change settings here."
            )
            self.note.show()

    def _failed(self, src: str, msg: str) -> None:
        if src != self.source:
            return
        self._clear()
        self.note.setText(f"Couldn't read the camera: {msg}")
        self.note.show()

    def _answered(self, src: str, reply: Any, quiet_inactive: bool = False) -> None:
        if src != self.source or not isinstance(reply, dict):
            return
        self._update(reply.get("controls") or [])
        skipped = reply.get("skipped") or []
        if quiet_inactive:
            # A reset puts the automatic modes back, which take over their values: expected.
            skipped = [s for s in skipped if not s.get("reason", "").startswith("inactive")]
        if skipped:
            names = {c: self.controls.get(c, {}).get("name", c) for c in self.controls}
            why = "; ".join(f"{names.get(s['id'], s['id'])}: {_reason(s)}" for s in skipped)
            self.note.setText(f"Not applied — {why}")
            self.note.show()
        else:
            self.note.hide()

    def _set_failed(self, src: str, msg: str) -> None:
        if src == self.source:
            self.note.setText(f"Couldn't set the camera: {msg}")
            self.note.show()
            self.refresh()

    # ---- drawing ----

    def _clear(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().deleteLater()
        for i in self.ints.values():
            i.timer.stop()
        self.controls, self.ints, self.others = {}, {}, {}
        self._layout_key = None
        self.reset_btn.hide()

    def _update(self, controls: list[dict[str, Any]]) -> None:
        key = tuple(c["id"] for c in controls)
        if key != self._layout_key:
            self._build(controls)
        for c in controls:
            self.controls[c["id"]] = c
            on = not c.get("inactive") and not c.get("read_only")
            v = c.get("value")
            if c["id"] in self.ints:
                w = self.ints[c["id"]]
                w.show(v)
                w.enable(on)
                continue
            other = self.others.get(c["id"])
            if other is None:
                continue
            other.blockSignals(True)
            if isinstance(other, QCheckBox) and v is not None:
                other.setChecked(bool(v))
            elif isinstance(other, QComboBox) and v is not None and not other.hasFocus():
                other.setCurrentIndex(other.findData(int(v)))
            other.blockSignals(False)
            other.setEnabled(on)
            other.setToolTip("" if on else INACTIVE_TIP)

    def _build(self, controls: list[dict[str, Any]]) -> None:
        self._clear()
        self._layout_key = tuple(c["id"] for c in controls)
        row, group = 0, None
        for c in controls:
            g = c.get("group") or ""
            if g != group:
                group = g
                if g:
                    self.grid.addWidget(QLabel(f"<i>{GROUPS.get(g, g)}</i>"), row, 0, 1, 3)
                    row += 1
            cid, kind = c["id"], c.get("type")
            label = QLabel(c["name"])
            if kind == "int":
                w = _Int(c, lambda v, save, cid=cid: self._send({cid: v}, save))
                self.ints[cid] = w
                self.grid.addWidget(label, row, 0)
                self.grid.addWidget(w.slider, row, 1)
                self.grid.addWidget(w.box, row, 2)
            elif kind == "bool":
                box = QCheckBox(c["name"])
                box.setObjectName(f"camera-{cid}")
                box.toggled.connect(lambda on, cid=cid: self._send({cid: int(on)}, True))
                self.others[cid] = box
                self.grid.addWidget(box, row, 0, 1, 3)
            elif kind == "menu":
                menu = QComboBox()
                menu.setObjectName(f"camera-{cid}")
                menu.setAccessibleName(c["name"])
                for o in c.get("options") or []:
                    menu.addItem(o["label"], int(o["value"]))
                if c.get("value") is None:
                    # Write-only: what it's set to can't be read back.
                    menu.setCurrentIndex(-1)
                menu.activated.connect(
                    lambda i, cid=cid, m=menu: self._send({cid: int(m.itemData(i))}, True)
                )
                self.others[cid] = menu
                self.grid.addWidget(label, row, 0)
                self.grid.addWidget(menu, row, 1, 1, 2)
            elif kind == "button":
                btn = QPushButton(c["name"])
                btn.setObjectName(f"camera-{cid}")
                btn.clicked.connect(lambda _=False, cid=cid: self._send({cid: 1}, False))
                self.others[cid] = btn
                self.grid.addWidget(btn, row, 0, 1, 3)
            else:
                continue
            row += 1
        self.reset_btn.show()

    # ---- sending ----

    def _send(self, values: dict[str, int], save: bool, quiet_inactive: bool = False) -> None:
        if self.source is None or self.post is None:
            return
        src = self.source
        self.post(
            src,
            values,
            save,
            lambda r: self._answered(src, r, quiet_inactive),
            lambda m: self._set_failed(src, m),
        )

    def reset(self) -> None:
        """Every control back to the camera's default, modes first so the values they free take.
        One edit."""
        values = {
            cid: int(c["default"])
            for cid, c in self.controls.items()
            if c.get("default") is not None and c.get("type") != "button" and not c.get("read_only")
        }
        if values:
            self._send(values, True, quiet_inactive=True)
