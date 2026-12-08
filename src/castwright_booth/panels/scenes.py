"""Scenes: the program's scenes as buttons, and a cut or a fade to switch to one.

The program scene is marked PGM; the one being switched to is marked until the engine answers.
The choice of cut or fade is remembered on this booth. Mirrors the Tauri desk's ``ScenesPanel``.

Each button shows a thumbnail of its scene (castwright/booth#62), on program or not, from the
engine's ``scene.still`` (see :mod:`.stills`). A badge marks a scene whose sources aren't all
live. The name is always shown under the thumbnail, cut short with an ellipsis when it's too
long; the tooltip has it whole.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QSettings, QSize, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..engine import Engine
from .base import PanelWidget, color, muted_label, restyle
from .stills import NEEDS_FULL_TOKEN, Still, ThumbnailFeed, not_live_text, thumb_pixmap

FADE_MS = 300
#: The narrowest a scene button gets before the grid drops a column.
TILE_MIN_W = 130
SETTING = "scenes/transition"
TRANSITIONS = (("cut", "Cut"), ("fade", "Fade"))
#: How wide a still the panel asks the engine for (the issue's suggestion), and the tile.
STILL_W = 160
THUMB = QSize(TILE_MIN_W - 16, (TILE_MIN_W - 16) * 9 // 16)


class ElidedLabel(QLabel):
    """One line of text, cut short with an ellipsis when it doesn't fit."""

    def __init__(self) -> None:
        super().__init__()
        self.full = ""
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def set_full(self, text: str) -> None:
        self.full = text
        self._elide()

    def _elide(self) -> None:
        self.setText(
            self.fontMetrics().elidedText(self.full, Qt.TextElideMode.ElideRight, self.width())
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._elide()


class SceneButton(QToolButton):
    """A scene: its thumbnail over its name, laid out by the button itself rather than by the
    style, so no style clips the name. The program scene wears a PGM tag beside its name."""

    MARGIN = 6
    SPACING = 4

    def __init__(self, scene_id: str) -> None:
        super().__init__()
        self.scene_id = scene_id
        self.still: Still | None = None
        self.thumbs = False
        self.pgm = False
        self._drawn = False
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.thumb = QLabel()
        self.thumb.setObjectName("scene-thumb")
        self.thumb.setFixedSize(THUMB)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.hide()
        self.tag = QLabel("PGM")
        self.tag.setObjectName("scene-pgm")
        self.tag.hide()
        self.name = ElidedLabel()
        self.name.setObjectName("scene-name")
        for w in (self.thumb, self.tag, self.name):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(self.SPACING)
        row.addWidget(self.tag)
        row.addWidget(self.name, 1)
        col = QVBoxLayout(self)
        # The layout mustn't set the button's minimum size: _fit() does.
        col.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        m = self.MARGIN
        col.setContentsMargins(m, m, m, m)
        col.setSpacing(self.SPACING)
        col.addWidget(self.thumb, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addLayout(row)

    def sizeHint(self) -> QSize:
        # The layout's own size: a thumbnail (when shown) and a line of text, with room for the
        # stylesheet's border. QToolButton's would come from the style and ignore the labels.
        h = self.layout().totalSizeHint().height() + 2
        return QSize(THUMB.width() + 2 * self.MARGIN + 2, max(h, 40))

    def minimumSizeHint(self) -> QSize:
        return QSize(80, self.sizeHint().height())

    def _fit(self) -> None:
        """Hold the button at its full height. The theme's ``min-height`` sets a smaller minimum
        each time the button is restyled, and a grid takes a set minimum over sizeHint()."""
        self.setMinimumHeight(self.sizeHint().height())
        self.updateGeometry()

    def shown_name(self) -> str:
        """What the button reads, as drawn: the tag (on program) and the name, maybe elided."""
        return f"{self.tag.text()} {self.name.text()}" if self.pgm else self.name.text()

    def show_as(self, name: str, pgm: bool, pending: bool, not_live: str = "") -> None:
        self.pgm = pgm
        self.name.set_full(name)
        self.tag.setVisible(pgm)
        # Beside the tag the name reads on from it; alone it sits under the thumbnail's middle.
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        self.name.setAlignment(left if pgm else Qt.AlignmentFlag.AlignCenter)
        tip = f"{name} (on program)" if pgm else f"Switch to {name}"
        self.setToolTip(f"{tip}\n{not_live}" if not_live else tip)
        self.setAccessibleName(f"{name}, on program" if pgm else name)
        self.setAccessibleDescription(not_live)
        role = "danger" if pgm else "accent" if pending else None
        restyle(self, role)
        fg = color("danger") if pgm else None
        sheet = f"color: {fg.name()};" if fg else ""
        self.name.setStyleSheet(sheet)
        self.tag.setStyleSheet(f"{sheet} font-weight: bold;")
        self._fit()

    def show_still(self, still: Still | None, thumbs: bool) -> None:
        """The scene's thumbnail (an empty frame until one comes); none when ``thumbs`` is off."""
        if self._drawn and thumbs == self.thumbs and still is self.still:
            return
        self._drawn = True
        self.still, self.thumbs = still, thumbs
        if not thumbs:
            self.thumb.clear()
            self.thumb.hide()
        else:
            dpr = self.devicePixelRatioF() or 1.0
            self.thumb.setPixmap(thumb_pixmap(still, THUMB.width(), THUMB.height(), dpr))
            self.thumb.show()
        self._fit()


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
        self.thumbs_note = muted_label()
        self.thumbs_note.setObjectName("scenes-thumbs-note")
        self.thumbs_note.hide()
        self.feed = ThumbnailFeed(STILL_W, self)
        self.feed.updated.connect(self._still_updated)

        inner = QWidget()
        inner_col = self.column(inner, margins=0)
        inner_col.addWidget(self.grid_host)
        inner_col.addWidget(self.empty)
        inner_col.addWidget(self.error)
        inner_col.addWidget(self.thumbs_note)
        inner_col.addStretch(1)

        col = self.column(self)
        col.addLayout(bar)
        col.addWidget(self.scrolled(inner), 1)
        self._columns = 0
        self.render("all")

    def set_engine(self, engine: Engine | None) -> None:
        self.feed.set_engine(engine)
        super().set_engine(engine)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.feed.show()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.feed.hide()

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
        self.feed.set_scenes(scenes)
        on_air = p.get("scene") if p else None
        for sid, b in self.buttons.items():
            self._draw(sid, b, on_air)
        self.thumbs_note.setText(
            "Scene thumbnails need the engine's full API token."
            if self.feed.unavailable == NEEDS_FULL_TOKEN
            else ""
        )
        self.thumbs_note.setVisible(bool(self.thumbs_note.text()))

    def _draw(self, sid: str, b: SceneButton, on_air: str | None) -> None:
        name = self.engine.scene_name(sid) if self.engine else sid
        still = self.feed.stills.get(sid)
        b.show_as(
            name,
            sid == on_air,
            sid == self.pending and sid != on_air,
            not_live_text(still, self._source_names()),
        )
        b.show_still(still, self.feed.available)

    def _source_names(self) -> dict[str, str]:
        units = self.state.get("catalog", {}).get("units", [])
        return {
            u["id"]: u.get("name") or u["id"] for u in units if isinstance(u, dict) and "id" in u
        }

    def _still_updated(self, scene: str) -> None:
        if scene and scene in self.buttons:
            p = self.state.get("program")
            self._draw(scene, self.buttons[scene], p.get("scene") if p else None)
        else:
            self.render("all")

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
