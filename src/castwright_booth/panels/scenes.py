"""Scenes: the program's scenes as buttons, and a cut or a fade to switch to one.

The program scene is marked PGM; the one being switched to is marked until the engine answers.
The choice of cut or fade is remembered on this booth. Mirrors the Tauri desk's ``ScenesPanel``.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QButtonGroup,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from .base import PanelWidget, color, muted_label, restyle

FADE_MS = 300
#: The narrowest a scene button gets before the grid drops a column.
TILE_MIN_W = 130
SETTING = "scenes/transition"
TRANSITIONS = (("cut", "Cut"), ("fade", "Fade"))


class SceneButton(QPushButton):
    def __init__(self, scene_id: str) -> None:
        super().__init__()
        self.scene_id = scene_id
        self.setMinimumHeight(64)
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def show_as(self, name: str, pgm: bool, pending: bool) -> None:
        # The tag line is there for every scene, so the buttons line up.
        self.setText(f"{'PGM' if pgm else ''}\n{name}")
        self.setToolTip(f"{name} (on program)" if pgm else f"Switch to {name}")
        self.setAccessibleName(name)
        restyle(self, "danger" if pgm else "accent" if pending else None)


class ScenesPanel(PanelWidget):
    redraw_on = ("program",)

    def __init__(self, settings: QSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-scenes-body")
        self.settings = settings if settings is not None else QSettings()
        t = self.settings.value(SETTING)
        self.transition = t if t in dict(TRANSITIONS) else "cut"
        self.pending: str | None = None
        self.buttons: dict[str, SceneButton] = {}

        self.seg = QButtonGroup(self)
        self.seg.setExclusive(True)
        bar = QHBoxLayout()
        bar.setSpacing(0)
        self.transition_buttons: dict[str, QPushButton] = {}
        for t_id, label in TRANSITIONS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(t_id == self.transition)
            b.setObjectName(f"transition-{t_id}")
            b.clicked.connect(lambda _=False, t_id=t_id: self.set_transition(t_id))
            self.seg.addButton(b)
            self.transition_buttons[t_id] = b
            bar.addWidget(b)
        bar.addStretch(1)

        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self.empty = muted_label("No program running.")
        self.error = QLabel()
        self.error.setObjectName("scenes-error")
        self.error.setWordWrap(True)
        self.error.setProperty("cwRole", "danger")
        self.error.hide()

        inner = QWidget()
        inner_col = self.column(inner, margins=0)
        inner_col.addWidget(self.grid_host)
        inner_col.addWidget(self.empty)
        inner_col.addWidget(self.error)
        inner_col.addStretch(1)

        col = self.column(self)
        col.addLayout(bar)
        col.addWidget(self.scrolled(inner), 1)
        self._columns = 0
        self.render("all")

    # ---- transition ----

    def set_transition(self, t: str) -> None:
        self.transition = t
        self.settings.setValue(SETTING, t)
        self.transition_buttons[t].setChecked(True)

    # ---- drawing ----

    def render(self, change: str = "all") -> None:
        p = self.state.get("program")
        scenes: list[str] = list(p.get("scenes") or []) if p else []
        self.empty.setVisible(not p)
        if list(self.buttons) != scenes:
            for b in self.buttons.values():
                b.deleteLater()
            self.buttons = {}
            for sid in scenes:
                b = SceneButton(sid)
                b.clicked.connect(lambda _=False, sid=sid: self.switch_to(sid))
                self.buttons[sid] = b
            self._columns = 0
            self._lay_out()
        on_air = p.get("scene") if p else None
        for sid, b in self.buttons.items():
            name = self.engine.scene_name(sid) if self.engine else sid
            b.show_as(name, sid == on_air, sid == self.pending and sid != on_air)

    def _lay_out(self) -> None:
        cols = max(1, (self.width() - 16 + 8) // (TILE_MIN_W + 8))
        if cols == self._columns:
            return
        self._columns = cols
        while self.grid.count():
            self.grid.takeAt(0)
        for i, b in enumerate(self.buttons.values()):
            self.grid.addWidget(b, i // cols, i % cols)
        for c in range(self.grid.columnCount()):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._lay_out()

    # ---- switching ----

    def switch_to(self, scene_id: str) -> None:
        e = self.engine
        p = self.state.get("program")
        if e is None or not p or scene_id == p.get("scene"):
            return
        self.pending = scene_id
        self.error.hide()
        self.render()
        params: dict[str, Any] = {"scene": scene_id}
        if self.transition == "fade":
            params.update(transition="fade", duration_ms=FADE_MS)

        def ok(result: Any) -> None:
            if e is not self.engine:
                return
            program = self.state.get("program")
            if program is not None and isinstance(result, dict) and result.get("scene"):
                program["scene"] = result["scene"]
            self._done()

        def failed(why: str) -> None:
            if e is not self.engine:
                return
            self.error.setText(f"Couldn't switch: {why}")
            self.error.setStyleSheet(f"color: {color('danger').name()};")
            self.error.show()
            self._done()

        e.call("program.switch", params, ok, failed)

    def _done(self) -> None:
        self.pending = None
        self.render()
