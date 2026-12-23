"""The mixer's per-strip editors: its audio filter chain and its ducking.

Both are small windows that stay open beside the mixer, so a gate can be tuned while talking.
Every change goes to the engine (``audio.set``) and comes back as the strip's state, so the
window always shows what the engine has, not what was typed. The filter chain reuses the
scene editor's filter logic (:mod:`..editor.filters`): a strip has ``filters`` and
``filters_off`` exactly as a scene item does.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..editor import filters as fl
from .base import muted_label, restyle

Strip = dict[str, Any]
#: ``send(change)``: an ``audio.set`` change for this window's strip (``source`` added).
Send = Callable[[dict[str, Any]], None]

#: The ducking settings and what the engine fills in for each one left out (docs/audio.md).
DUCKING_FIELDS: tuple[tuple[str, str, float, float, float], ...] = (
    # key, label, default, min, max
    ("amount_db", "Drop by (dB)", 12, 0, 60),
    ("threshold_db", "Talking above (dBFS)", -40, -80, 0),
    ("attack_ms", "Attack (ms)", 100, 0, 5000),
    ("hold_ms", "Hold (ms)", 500, 0, 10000),
    ("release_ms", "Release (ms)", 800, 0, 10000),
)


def _button(text: str, tip: str, slot: Callable[[], Any], name: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setToolTip(tip)
    if name:
        b.setObjectName(name)
    b.clicked.connect(lambda *_: slot())
    return b


def gate_of(strip: Strip) -> Strip | None:
    """The first switched-on noise gate in a strip's chain, if it has one."""
    for f in strip.get("filters") or []:
        if isinstance(f, dict) and f.get("type") == "noise-gate":
            return f
    return None


class FilterChainDialog(QDialog):
    """A strip's filter chain: add, reorder, switch off (kept with its settings) and remove.

    The kinds and their settings come from the engine (``audio.filters``), so a new filter
    needs no booth release."""

    def __init__(
        self,
        name: str,
        strip: Strip,
        send: Send,
        load_kinds: Callable[[Callable[[list[dict[str, Any]]], None]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(f"filters-{strip.get('source')}")
        self.setWindowTitle(f"{name} filters")
        self.setMinimumWidth(380)
        self.strip = strip
        self.send = send
        self.kinds: list[dict[str, Any]] | None = None
        self._key: str | None = None
        col = QVBoxLayout(self)
        intro = muted_label(
            "Filters run in order, before the fader: the meter, sends and ducking all hear "
            "the processed strip. A filter switched off keeps its settings."
        )
        col.addWidget(intro)
        self.dropped = QLabel()
        self.dropped.setObjectName("filters-dropped")
        self.dropped.setWordWrap(True)
        restyle(self.dropped, "danger")
        col.addWidget(self.dropped)
        self.message = muted_label()
        col.addWidget(self.message)
        self.rows_host = QWidget()
        self.rows = QVBoxLayout(self.rows_host)
        self.rows.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self.rows_host)
        col.addStretch(1)
        load_kinds(self._got_kinds)
        self.render()

    def _got_kinds(self, kinds: list[dict[str, Any]]) -> None:
        self.kinds = kinds
        self._key = None
        self.render()

    def show_strip(self, strip: Strip) -> None:
        self.strip = strip
        self.render()

    def render(self) -> None:
        """Rebuilt only when the chain (or the kinds) change, so a field being typed in keeps
        its focus while the meters tick."""
        dropped = [d for d in self.strip.get("filters_dropped") or [] if d]
        self.dropped.setText(
            "Not running, the strip plays on without it: " + "; ".join(dropped) if dropped else ""
        )
        self.dropped.setVisible(bool(dropped))
        key = json.dumps(
            [self.strip.get("filters"), self.strip.get("filters_off"), self.kinds is not None],
            sort_keys=True,
            default=str,
        )
        if key == self._key:
            return
        self._key = key
        focused = self.focusWidget()
        focus_name = (
            focused.objectName() if focused and self.rows_host.isAncestorOf(focused) else ""
        )
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        kinds = self.kinds or []
        kind_of = {k["type"]: k for k in kinds}
        es = fl.entries(self.strip)
        if not es:
            self.rows.addWidget(QLabel("No filters."))
        ons = sum(1 for e in es if e.on)
        for e in es:
            key_ = f"filter-{'on' if e.on else 'off'}-{e.index}"
            row = QWidget()
            row.setObjectName(key_)
            rc = QVBoxLayout(row)
            rc.setContentsMargins(0, 2, 0, 2)
            head = QHBoxLayout()
            on = QCheckBox(fl.kind_label(e.filter.get("type", "?")))
            on.setObjectName(f"{key_}-on")
            on.setChecked(e.on)
            on.setToolTip(
                "Switch this filter off (kept with its settings)" if e.on else "Switch it on"
            )
            on.toggled.connect(lambda _c, e=e: self.send(fl.toggle_filter(self.strip, e)))
            head.addWidget(on, 1)
            up = _button(
                "↑", "Earlier: runs before the filters below it", lambda e=e: self._move(e, -1)
            )
            up.setEnabled(e.on and e.index > 0)
            down = _button(
                "↓", "Later: runs after the filters above it", lambda e=e: self._move(e, 1)
            )
            down.setEnabled(e.on and e.index < ons - 1)
            rm = _button(
                "✕", "Remove this filter", lambda e=e: self.send(fl.remove_filter(self.strip, e))
            )
            for b, name in ((up, "Earlier"), (down, "Later"), (rm, "Remove filter")):
                b.setAccessibleName(name)
                b.setObjectName(f"{key_}-{name.split()[0].lower()}")
                b.setMaximumWidth(40)
                head.addWidget(b)
            rc.addLayout(head)
            kind = kind_of.get(e.filter.get("type"))
            if kind and kind.get("about"):
                row.setToolTip(kind["about"])
            if kind and kind.get("params"):
                grid = QFormLayout()
                for p in kind["params"]:
                    grid.addRow(p["name"], self._field(e, p, key_))
                rc.addLayout(grid)
            self.rows.addWidget(row)
        add = QWidget()
        ar = QHBoxLayout(add)
        ar.setContentsMargins(0, 4, 0, 0)
        self.pick = QComboBox()
        self.pick.setObjectName("filter-add-kind")
        self.pick.setAccessibleName("Kind of filter")
        for k in kinds:
            self.pick.addItem(fl.kind_label(k["type"]), k["type"])
            self.pick.setItemData(
                self.pick.count() - 1, k.get("about", ""), Qt.ItemDataRole.ToolTipRole
            )
        self.pick.setEnabled(bool(kinds))
        add_btn = _button(
            "Add filter",
            "Add it after the strip's other filters",
            lambda: self.add_filter(self.pick.currentData()),
            "filter-add",
        )
        add_btn.setEnabled(bool(kinds))
        ar.addWidget(self.pick, 1)
        ar.addWidget(add_btn)
        self.rows.addWidget(add)
        if focus_name:
            w = self.rows_host.findChild(QWidget, focus_name)
            if w is not None:
                w.setFocus()

    def _field(self, e: fl.Entry, p: dict[str, Any], key: str) -> QLineEdit:
        edit = QLineEdit(fl.param_value(e.filter, p))
        edit.setObjectName(f"{key}-{p['name']}")
        edit.setAccessibleName(p["name"])
        rng = ""
        if p.get("kind") == "number" and p.get("min") is not None and p.get("max") is not None:
            rng = f" ({p['min']} to {p['max']})"
        default = f", default {p['default']}" if p.get("default") is not None else ""
        edit.setToolTip(f"{p['name']}{rng}{default}")

        def changed() -> None:
            if edit.text() == fl.param_value(e.filter, p):
                return
            patch = fl.set_param(self.strip, e, p, edit.text())
            if patch is None:
                self.message.setText(f"{p['name']} wants a number{rng}.")
                edit.setText(fl.param_value(e.filter, p))
            else:
                self.message.setText("")
                self.send(patch)

        edit.editingFinished.connect(changed)
        return edit

    def _move(self, e: fl.Entry, by: int) -> None:
        p = fl.move_filter(self.strip, e, by)
        if p is not None:
            self.send(p)

    def add_filter(self, kind_type: str | None) -> None:
        kind = next((k for k in self.kinds or [] if k["type"] == kind_type), None)
        if kind is not None:
            self.send(fl.add_filter(self.strip, fl.new_filter(kind)))


class DuckingDialog(QDialog):
    """A strip's ducking: which strips push it down, how far, and how fast."""

    def __init__(
        self,
        name: str,
        strip: Strip,
        others: list[tuple[str, str]],
        send: Send,
        parent: QWidget | None = None,
    ) -> None:
        """``others`` is every other strip as ``(source, name)``: the triggers to pick from."""
        super().__init__(parent)
        self.setObjectName(f"ducking-{strip.get('source')}")
        self.setWindowTitle(f"{name} ducking")
        self.setMinimumWidth(340)
        self.strip = strip
        self.send = send
        col = QVBoxLayout(self)
        col.addWidget(
            muted_label(
                f"{name} drops while any strip ticked here is talking, and comes back once "
                "they've been quiet for the hold time. Triggers are heard after their fader, "
                "so a muted mic ducks nothing."
            )
        )
        col.addWidget(QLabel("<b>Triggers</b>"))
        self.triggers: dict[str, QCheckBox] = {}
        for src, label in others:
            box = QCheckBox(label)
            box.setObjectName(f"trigger-{src}")
            self.triggers[src] = box
            col.addWidget(box)
        if not others:
            col.addWidget(muted_label("No other strips to duck under."))
        form = QFormLayout()
        self.fields: dict[str, QDoubleSpinBox] = {}
        for key, label, default, lo, hi in DUCKING_FIELDS:
            spin = QDoubleSpinBox()
            spin.setObjectName(key)
            spin.setAccessibleName(label)
            spin.setRange(lo, hi)
            spin.setDecimals(0)
            spin.setValue(default)
            self.fields[key] = spin
            form.addRow(label, spin)
        self.enabled = QCheckBox("On")
        self.enabled.setObjectName("enabled")
        self.enabled.setToolTip("Off keeps the settings and leaves the strip at its fader")
        form.addRow("", self.enabled)
        col.addLayout(form)
        self.message = muted_label()
        col.addWidget(self.message)
        row = QHBoxLayout()
        self.clear = _button("Clear", "Take ducking off this strip", self._clear, "ducking-clear")
        self.save = _button("Save", "Send these settings to the engine", self.apply, "ducking-save")
        self.save.setDefault(True)
        row.addWidget(self.clear)
        row.addStretch(1)
        row.addWidget(self.save)
        col.addLayout(row)
        self.show_strip(strip)

    def show_strip(self, strip: Strip) -> None:
        """Fills the form from the engine's settings. Only on open and after a save: the meters'
        refresh mustn't overwrite what's being typed."""
        self.strip = strip
        d = strip.get("ducking") if isinstance(strip.get("ducking"), dict) else None
        on = set((d or {}).get("triggers") or [])
        for src, box in self.triggers.items():
            box.setChecked(src in on)
        for key, _label, default, _lo, _hi in DUCKING_FIELDS:
            v = (d or {}).get(key)
            self.fields[key].setValue(float(v) if isinstance(v, int | float) else default)
        self.enabled.setChecked(bool((d or {}).get("enabled", True)))
        self.clear.setEnabled(d is not None)

    def settings(self) -> dict[str, Any] | None:
        """The ``ducking`` to send, or None (with a message) when no trigger is ticked."""
        triggers = [src for src, box in self.triggers.items() if box.isChecked()]
        if not triggers:
            self.message.setText("Pick at least one strip to duck under, or Clear.")
            return None
        out: dict[str, Any] = {"triggers": triggers, "enabled": self.enabled.isChecked()}
        for key, *_ in DUCKING_FIELDS:
            v = self.fields[key].value()
            out[key] = int(v) if key.endswith("_ms") or math.isclose(v, round(v)) else v
        return out

    def apply(self) -> None:
        d = self.settings()
        if d is not None:
            self.message.setText("")
            self.send({"ducking": d})

    def _clear(self) -> None:
        self.message.setText("")
        self.send({"ducking": None})
