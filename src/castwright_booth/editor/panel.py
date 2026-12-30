"""The scene editor panel: a canvas of the scene at program resolution, a layer list (reorder,
show/hide, lock, rename), a transform panel with exact numbers, and the item's filters.

Every change is an engine edit op. It applies to the running engine, saves the config, and
goes into the engine's shared undo history, so undo and redo are the engine's (``edit.undo``,
``edit.redo``) and take back changes from any client. The editor reads the config again
(``edit.config``) after each ``scene.edited`` event, whoever made the change. Mirrors the
Tauri desk's ``editor/editor.ts``.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDropEvent,
    QHideEvent,
    QIcon,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..engine import OPEN, Engine
from ..panels.stills import NEEDS_FULL_TOKEN, Still, not_live_text
from . import filters as fl
from . import geometry as g
from . import ops
from .camera import CameraControls, engine_backend
from .canvas import EditorCanvas
from .model import (
    ANCHORS,
    FITS,
    Config,
    Item,
    Scene,
    camera_source,
    crop_of,
    find,
    has_picture,
    is_visible,
    item_label,
    rotation_of,
    source_has_picture,
)
from .obs_import import ObsImportDialog, WindowPass, ids_in, where
from .overlays import OverlayDialog, OverlayTokens
from .still import PreviewStill, SceneStillFeed

_KEEP = object()

# ---- icons ----


def _icon(kind: str, color: QColor) -> QIcon:
    """The layer list's eye and lock icons, drawn in the text colour."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(2, 2)
    faint = QColor(color)
    faint.setAlphaF(0.5)
    pen = QPen(color, 1.4)
    if kind in ("eye", "eye-off"):
        path = QPainterPath()
        path.moveTo(1, 8)
        path.cubicTo(3.5, 3, 12.5, 3, 15, 8)
        path.cubicTo(12.5, 13, 3.5, 13, 1, 8)
        p.setPen(QPen(color if kind == "eye" else faint, 1.4))
        p.drawPath(path)
        if kind == "eye":
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(8, 8), 2.2, 2.2)
        else:
            p.setPen(pen)
            p.drawLine(2, 14, 14, 2)
    else:
        locked = kind == "lock"
        p.setPen(pen if locked else QPen(faint, 1.4))
        if locked:
            p.setBrush(color)
        p.drawRoundedRect(3, 7, 10, 7, 1.5, 1.5)
        p.setBrush(Qt.BrushStyle.NoBrush)
        arc = QPainterPath()
        arc.moveTo(5, 7)
        arc.lineTo(5, 5)
        arc.arcTo(5, 2, 6, 6, 180, -180 if locked else -150)
        if locked:
            arc.lineTo(11, 7)
        p.drawPath(arc)
    p.end()
    return QIcon(pm)


# ---- the layer list ----

COL_EYE, COL_LOCK, COL_NAME = 0, 1, 2


class LayerTree(QTreeWidget):
    """Layers, top of the stack first. Dragging a row says ``moved(from_layer, to_layer)``;
    the list itself doesn't change until the engine's answer comes back.

    Works without a mouse too: the arrow keys (or a screen reader's select) say ``picked(row)``,
    Space says ``key_toggled(row, COL_EYE)``, L says ``key_toggled(row, COL_LOCK)``, and F2 says
    ``rename_wanted(row)``."""

    moved = Signal(int, int)
    picked = Signal(object)
    key_toggled = Signal(object, int)
    rename_wanted = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("editor-layers")
        self.setAccessibleName("Layers")
        self.setAccessibleDescription(
            "Arrow keys pick a layer. Space shows or hides it, L locks it, F2 renames it."
        )
        self.setColumnCount(3)
        # Hidden, but a screen reader reads them as the columns' names.
        self.setHeaderLabels(["Shown", "Locked", "Name"])
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setIconSize(QSize(16, 16))
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        h = self.header()
        h.setStretchLastSection(True)
        h.setSectionResizeMode(COL_EYE, QHeaderView.ResizeMode.Fixed)
        h.setSectionResizeMode(COL_LOCK, QHeaderView.ResizeMode.Fixed)
        h.resizeSection(COL_EYE, 26)
        h.resizeSection(COL_LOCK, 26)
        # A mouse click is itemClicked's (it knows the column: the eye toggles, it doesn't
        # pick). Any other change of selection is the keyboard or a screen reader picking.
        self._mouse = False
        self.itemSelectionChanged.connect(self._selection_changed)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._mouse = True
        try:
            super().mousePressEvent(event)
        finally:
            self._mouse = False

    def _selection_changed(self) -> None:
        if self._mouse or self.signalsBlocked():
            return
        rows = self.selectedItems()
        if len(rows) == 1:
            self.picked.emit(rows[0])

    def clear(self) -> None:
        """Empties the list without a word. Emptying it moves the selection from row to row as
        the rows go, and a pick heard then re-renders, emptying the list again from inside this
        clear: the rows get freed twice, and the desk crashes (booth#132)."""
        was = self.blockSignals(True)
        try:
            super().clear()
        finally:
            self.blockSignals(was)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        row = self.currentItem()
        key = event.key()
        if row is not None and not event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            if key == Qt.Key.Key_Space:
                self.key_toggled.emit(row, COL_EYE)
                return
            if key == Qt.Key.Key_L:
                self.key_toggled.emit(row, COL_LOCK)
                return
            if key == Qt.Key.Key_F2:
                self.rename_wanted.emit(row)
                return
        super().keyPressEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        src = self.currentItem()
        if src is None:
            event.ignore()
            return
        target = self.itemAt(event.position().toPoint())
        frm = self.indexOfTopLevelItem(src)
        to = self.indexOfTopLevelItem(target) if target else self.topLevelItemCount() - 1
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.ignore()
        if frm >= 0 and to >= 0 and frm != to:
            self.moved.emit(frm, to)


# ---- small form pieces ----


def _spin(lo: float, hi: float, decimals: int = 2) -> QDoubleSpinBox | QSpinBox:
    s: QDoubleSpinBox | QSpinBox
    if decimals:
        s = QDoubleSpinBox()
        s.setDecimals(decimals)
    else:
        s = QSpinBox()
    s.setRange(lo, hi)
    s.setKeyboardTracking(False)
    s.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    s.setAccelerated(True)
    return s


def _button(text: str, tip: str, slot: Callable[[], Any], name: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setToolTip(tip)
    if name:
        b.setObjectName(name)
    b.clicked.connect(lambda *_: slot())
    return b


class AddDialog(QDialog):
    """Put an existing source or scene in the scene, or make a new source for it."""

    def __init__(
        self,
        cfg: Config,
        scene: Scene,
        parent: QWidget | None = None,
        load_devices: Callable[[Callable[[list[dict[str, Any]]], None]], None] | None = None,
    ) -> None:
        """``load_devices(done)`` asks the engine what audio it can capture and calls ``done``
        with the list; without it, the audio picker offers System audio and typing a node."""
        super().__init__(parent)
        self.setWindowTitle("Add to the scene")
        self._load_devices = load_devices
        self.devices: list[dict[str, Any]] = []
        self._devices_asked = False
        #: Which source already captures each node, so the picker can say so.
        self.used_by = {
            s["node"]: s.get("name") or s["id"]
            for s in cfg.get("sources", [])
            if s.get("kind") == "pipewire-audio" and s.get("node")
        }
        self.setMinimumWidth(560)
        self.choice: tuple[str, Any] | None = None
        col = QVBoxLayout(self)

        col.addWidget(QLabel("<b>Existing</b>"))
        row = QHBoxLayout()
        self.existing = QComboBox()
        self.existing.setAccessibleName("Existing source or scene")
        for s in cfg.get("sources", []):
            self.existing.addItem(s.get("name") or s["id"], f"source:{s['id']}")
        for s in cfg.get("scenes", []):
            if s["id"] != scene["id"]:
                self.existing.addItem(f"Scene: {s.get('name') or s['id']}", f"scene:{s['id']}")
        add = _button("Add", "Put it on top of this scene", self._take_existing)
        add.setProperty("cwRole", "accent")
        add.setEnabled(self.existing.count() > 0)
        row.addWidget(self.existing, 1)
        row.addWidget(add)
        col.addLayout(row)

        col.addWidget(QLabel("<b>New source</b>"))
        row2 = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.setAccessibleName("Kind of source")
        for k, v in ops.NEW_SOURCE_KINDS.items():
            self.kind.addItem(v.label, k)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Name")
        self.name.setAccessibleName("New source's name")
        create = _button("Create", "Make the source and put it on top of this scene", self._create)
        create.setProperty("cwRole", "accent")
        row2.addWidget(self.kind)
        row2.addWidget(self.name, 1)
        row2.addWidget(create)
        col.addLayout(row2)
        self.fields_box = QWidget()
        self.fields = QFormLayout(self.fields_box)
        self.fields.setContentsMargins(0, 0, 0, 0)
        col.addWidget(self.fields_box)
        self.inputs: dict[str, QWidget] = {}
        self.kind.currentIndexChanged.connect(self._draw_fields)
        self._draw_fields()

        col.addWidget(QLabel("<b>Overlay</b>"))
        row3 = QHBoxLayout()
        about = QLabel("A page the engine serves on stream, like the gifter leaderboard")
        about.setWordWrap(True)
        self.overlay_btn = _button(
            "Overlay…", "Pick one of the engine's overlay pages and set it up", self._overlay
        )
        row3.addWidget(about, 1)
        row3.addWidget(self.overlay_btn)
        col.addLayout(row3)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)

    def _draw_fields(self) -> None:
        while self.fields.rowCount():
            self.fields.removeRow(0)
        self.inputs = {}
        for f in ops.NEW_SOURCE_KINDS[self.kind.currentData()].fields:
            w: QWidget
            if f.type == "checkbox":
                w = QCheckBox()
                w.setChecked(bool(f.value))
            elif f.type == "number":
                w = QSpinBox()
                w.setRange(0, 100_000)
                w.setValue(int(f.value))
            elif f.type == "audio-device":
                w = QComboBox()
                w.setEditable(True)
                w.setSizeAdjustPolicy(
                    QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
                )
                w.setMinimumContentsLength(40)
                w.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
                w.lineEdit().setPlaceholderText("Pick a device, or type a PipeWire node name")
                self._fill_devices(w)
                self._ask_devices()
            else:
                w = QLineEdit(str(f.value))
                if f.type == "color":
                    w.setPlaceholderText("#rrggbb")
            w.setAccessibleName(f.label)
            self.fields.addRow(f.label, w)
            self.inputs[f.key] = w

    def _ask_devices(self) -> None:
        if self._devices_asked or self._load_devices is None:
            return
        self._devices_asked = True

        def got(devices: list[dict[str, Any]]) -> None:
            self.devices = [d for d in devices if isinstance(d, dict) and d.get("node")]
            w = self.inputs.get("node")
            if isinstance(w, QComboBox):
                self._fill_devices(w)

        self._load_devices(got)

    def _fill_devices(self, w: QComboBox) -> None:
        """System audio first, then inputs, then outputs. Keeps what's picked or typed."""
        keep = self._combo_value(w) if w.count() else ops.SYSTEM_AUDIO
        w.clear()
        devices = self.devices or [
            {"kind": "system", "node": ops.SYSTEM_AUDIO, "name": "System audio"}
        ]
        last_kind = None
        for d in devices:
            if last_kind is not None and d.get("kind") != last_kind:
                w.insertSeparator(w.count())
            last_kind = d.get("kind")
            label = ops.device_label(d)
            if d["node"] in self.used_by:
                label += f" · already the source {self.used_by[d['node']]}"
            w.addItem(label, d["node"])
        i = w.findData(keep)
        if i >= 0:
            w.setCurrentIndex(i)
        else:
            w.setEditText(keep)
        # Show a long label from its start, not its end.
        w.lineEdit().setCursorPosition(0)

    @staticmethod
    def _combo_value(w: QComboBox) -> str:
        """The picked device's node, or what was typed."""
        i = w.currentIndex()
        if i >= 0 and w.itemText(i) == w.currentText() and w.itemData(i):
            return str(w.itemData(i))
        return w.currentText().strip()

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, w in self.inputs.items():
            if isinstance(w, QComboBox):
                out[k] = self._combo_value(w)
            elif isinstance(w, QCheckBox):
                out[k] = w.isChecked()
            elif isinstance(w, QSpinBox):
                out[k] = w.value()
            elif isinstance(w, QLineEdit):
                out[k] = w.text()
        return out

    def _take_existing(self) -> None:
        if self.existing.currentData():
            self.choice = ("existing", self.existing.currentData())
            self.accept()

    def _overlay(self) -> None:
        self.choice = ("overlay", None)
        self.accept()

    def _create(self) -> None:
        kind = self.kind.currentData()
        values = self.values()
        name = self.name.text().strip()
        if not name and kind == "pipewire-audio":
            name = ops.device_name(values.get("node", ""), self.devices)
        name = name or ops.NEW_SOURCE_KINDS[kind].label
        self.choice = ("new", (kind, name, values))
        self.accept()


# ---- the panel ----


class SceneEditor(QWidget):
    """The scene editor dock's body."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("scene-editor")
        self.engine: Engine | None = None
        self.overlay_tokens: OverlayTokens | None = None
        self.cfg: Config | None = None
        self.scene_id: str | None = None
        self.sel: int | None = None
        self.filter_kinds: list[dict[str, Any]] | None = None
        self._kinds_asked = False
        self._reading = False
        self._dirty = False
        self._waiters: list[Callable[[], None]] = []
        self._shown = False
        self._filters_key: str | None = None
        self._updating = False
        #: Counts messages shown, so an edit's answer only clears what was there when it went.
        self._said = 0
        #: The open Import from OBS dialog, if any.
        self.obs_dialog: ObsImportDialog | None = None

        col = QVBoxLayout(self)
        col.setContentsMargins(6, 6, 6, 6)
        col.setSpacing(6)

        # Scenes, and undo/redo.
        top = QHBoxLayout()
        self.scene_pick = QComboBox()
        self.scene_pick.setObjectName("editor-scene")
        self.scene_pick.setAccessibleName("Scene to edit")
        self.scene_pick.setMinimumContentsLength(14)
        self.scene_pick.activated.connect(self._scene_picked)
        top.addWidget(self.scene_pick, 1)
        self.new_btn = _button("New", "Add an empty scene", self._ask_new_scene)
        self.dup_scene_btn = _button(
            "Duplicate", "Copy this scene, items and all", self.duplicate_scene
        )
        self.rename_btn = _button("Rename", "Rename this scene", self._ask_rename_scene)
        self.delete_btn = _button(
            "Delete", "Remove this scene (Undo brings it back)", self.delete_scene
        )
        self.obs_btn = _button(
            "From OBS…", "Import an OBS scene collection (booth#58)", self.show_obs_import
        )
        for b in (self.new_btn, self.dup_scene_btn, self.rename_btn, self.delete_btn):
            top.addWidget(b)
        top.addWidget(self.obs_btn)
        top.addSpacing(12)
        self.undo_btn = _button(
            "Undo",
            "Undo the last change (Ctrl+Z), whoever made it",
            lambda: self.history("edit.undo"),
        )
        self.redo_btn = _button("Redo", "Redo (Ctrl+Shift+Z)", lambda: self.history("edit.redo"))
        top.addWidget(self.undo_btn)
        top.addWidget(self.redo_btn)
        col.addLayout(top)

        self.message = QLabel()
        self.message.setObjectName("editor-message")
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.message.hide()
        col.addWidget(self.message)

        self.window_pass = WindowPass()
        self.window_pass.show_wanted.connect(lambda sid: self.focus("", sid))
        col.addWidget(self.window_pass)

        # Canvas | side.
        split = QSplitter(Qt.Orientation.Horizontal)
        self.canvas = EditorCanvas()
        self.canvas.selected.connect(self.select)
        self.canvas.committed.connect(self.patch)
        self.canvas.remove_wanted.connect(self.remove_selected)
        self.canvas.info.connect(lambda t: self.show_message(t, "info"))
        split.addWidget(self.canvas)

        # Layers and Transform: beside the canvas, one over the other, when the editor is
        # wide; under it, side by side, when it's tall and narrow (see _fit_split).
        side = QWidget()
        self._side = QBoxLayout(QBoxLayout.Direction.TopToBottom, side)
        self._side.setContentsMargins(0, 0, 0, 0)
        layers_box = QWidget()
        sc = QVBoxLayout(layers_box)
        sc.setContentsMargins(0, 0, 0, 0)
        sc.addWidget(self._heading("Layers"))
        self.layers = LayerTree()
        self.layers.itemClicked.connect(self._layer_clicked)
        self.layers.picked.connect(self._layer_picked)
        self.layers.key_toggled.connect(self._layer_clicked)
        self.layers.rename_wanted.connect(lambda row: self._layer_double_clicked(row, COL_NAME))
        self.layers.itemDoubleClicked.connect(self._layer_double_clicked)
        self.layers.itemChanged.connect(self._layer_renamed)
        self.layers.moved.connect(self.move_layer)
        self.layers.setMinimumHeight(120)
        sc.addWidget(self.layers, 1)
        bar = QHBoxLayout()
        bar.setSpacing(3)
        self.add_btn = _button("Add…", "Put a source or another scene in this scene", self.show_add)
        self.dup_btn = _button("Duplicate", "Copy the selected item", self.duplicate_selected)
        self.remove_btn = _button(
            "Remove", "Take the selected item out of the scene (Delete)", self.remove_selected
        )
        self.step_btns = {
            "up": _button("▲", "Raise", lambda: self.step("up")),
            "down": _button("▼", "Lower", lambda: self.step("down")),
            "top": _button("⤒", "To the top", lambda: self.step("top")),
            "bottom": _button("⤓", "To the bottom", lambda: self.step("bottom")),
        }
        for b in (self.add_btn, self.dup_btn, self.remove_btn, *self.step_btns.values()):
            bar.addWidget(b)
        for name, b in self.step_btns.items():
            b.setAccessibleName(
                {"up": "Raise", "down": "Lower", "top": "To the top", "bottom": "To the bottom"}[
                    name
                ]
            )
        bar.addStretch(1)
        sc.addLayout(bar)
        self._side.addWidget(layers_box, 1)
        self._layers_box = layers_box

        props_box = QWidget()
        sc = QVBoxLayout(props_box)
        sc.setContentsMargins(0, 0, 0, 0)
        sc.addWidget(self._heading("Transform"))
        self.props_scroll = QScrollArea()
        self.props_scroll.setWidgetResizable(True)
        self.props_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.props = QWidget()
        self.props_col = QVBoxLayout(self.props)
        self.props_col.setContentsMargins(0, 0, 4, 0)
        self._build_props()
        self.props_scroll.setWidget(self.props)
        sc.addWidget(self.props_scroll, 1)
        self._side.addWidget(props_box, 2)
        self._props_box = props_box
        split.addWidget(side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([640, 340])
        split.setChildrenCollapsible(False)
        self.split = split
        col.addWidget(split, 1)

        # Under the canvas: what the picture behind the boxes can't show yet.
        self.preview_note = QLabel()
        self.preview_note.setObjectName("editor-preview-note")
        self.preview_note.setProperty("cwRole", "muted")
        self.preview_note.setWordWrap(True)
        self.preview_note.hide()
        col.addWidget(self.preview_note)

        self.still = PreviewStill(self)
        self.still.frame.connect(self.canvas.set_still)
        self.scene_still = SceneStillFeed(self)
        self.scene_still.frame.connect(self._scene_still_came)
        self.scene_still.availability.connect(lambda: self._note_preview(None))

        self.render()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Undo and redo, for keys nothing inside took: a text field or spin box keeps its own
        Ctrl+Z, the way the Tauri desk leaves an input's undo alone."""
        redo = event.matches(QKeySequence.StandardKey.Redo) or (
            event.key() == Qt.Key.Key_Z
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
            and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        )
        if redo:
            self.history("edit.redo")
        elif event.matches(QKeySequence.StandardKey.Undo):
            self.history("edit.undo")
        else:
            super().keyPressEvent(event)

    # ---- fitting the window ----

    #: How wide Layers and Transform need to be beside the canvas, and how tall under it.
    SIDE_WIDTH = 340
    UNDER_HEIGHT = 240

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_split()

    def _fit_split(self) -> None:
        """Puts Layers and Transform where the canvas's 16:9 picture comes out bigger:
        beside it on a wide editor, under it on a tall, narrow one (a dock on a small
        display, booth#24)."""
        w, h = self.split.width(), self.split.height()
        if w <= 0 or h <= 0:
            return
        lw = self._layers_box.minimumSizeHint().width()
        pw = self._props_box.minimumSizeHint().width()
        side_w = max(self.SIDE_WIDTH, lw, pw)
        beside = min(w - side_w, h * 16 / 9)
        under = min(w, (h - self.UNDER_HEIGHT) * 16 / 9)
        fits_under = h - self.UNDER_HEIGHT >= 200 and w >= lw + pw
        want = (
            Qt.Orientation.Vertical if fits_under and under > beside else Qt.Orientation.Horizontal
        )
        if want == self.split.orientation():
            return
        self.split.setOrientation(want)
        if want == Qt.Orientation.Vertical:
            self._side.setDirection(QBoxLayout.Direction.LeftToRight)
            self.split.setSizes([h - self.UNDER_HEIGHT, self.UNDER_HEIGHT])
        else:
            self._side.setDirection(QBoxLayout.Direction.TopToBottom)
            self.split.setSizes([w - side_w, side_w])

    @staticmethod
    def _heading(text: str) -> QLabel:
        h = QLabel(f"<b>{text}</b>")
        return h

    # ---- the engine ----

    def set_engine(self, engine: Engine | None) -> None:
        if self.engine is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self.engine.changed.disconnect(self._engine_changed)
        self.engine = engine
        self.window_pass.stop()
        if self.obs_dialog is not None:
            self.obs_dialog.reject()
        self.cfg = None
        self.scene_id = None
        self.sel = None
        self.filter_kinds = None
        self._kinds_asked = False
        self._reading = False
        if engine is not None:
            engine.changed.connect(self._engine_changed)
            self.camera.set_backend(*engine_backend(engine))
        else:
            self.camera.set_backend(None, None)
        self.refresh()

    @property
    def is_open(self) -> bool:
        return self.engine is not None and self.engine.phase == OPEN

    def _engine_changed(self, change: str) -> None:
        if change in ("all", "edited", "profile"):
            self.refresh()
        elif change == "phase":
            if not self.is_open:
                self._reading = False
            self.refresh()
        elif change == "program":
            self.render()
        elif change == "controls" and self.engine is not None:
            self.camera.take_event(self.engine.state.get("source_controls") or {})
        elif change == "imported" and self.obs_dialog is None and self.engine is not None:
            # Someone else's import: say so, as the scenes change under the editor.
            d = self.engine.state.get("obs_import") or {}
            sc = d.get("scenes")
            n = sc if isinstance(sc, int) else len(ids_in(sc, "add", "replace"))
            how = "replaced the scenes with" if d.get("mode") == "replace" else "merged in"
            name = d.get("name")
            self.show_message(
                f"An OBS import{f' of {name}' if name else ''} {how} {n} scenes.", "info"
            )

    def refresh(self, then: Callable[[], None] | None = None) -> None:
        """Reads the config again. Calls that land while a read is out fold into one more read,
        and ``then`` runs once the newest one is in."""
        if then is not None:
            self._waiters.append(then)
        if not self.is_open:
            self.render()
            self._run_waiters()
            return
        if self._reading:
            self._dirty = True
            return
        self._read()

    def _read(self) -> None:
        assert self.engine is not None
        self._reading = True
        self._dirty = False
        self.engine.call("edit.config", ok=self._got_config, err=self._read_failed)

    def _got_config(self, cfg: Any) -> None:
        if self._dirty and self.is_open:
            self._read()
            return
        self._reading = False
        if isinstance(cfg, dict) and "canvas" in cfg:
            self.cfg = cfg
        if self.canvas.drag is None and self.canvas.nudged is None:
            self.render()
        self._run_waiters()

    def _read_failed(self, msg: str) -> None:
        self._reading = False
        if "no method" in msg or "unknown method" in msg:
            self.show_message("This engine is too old for the scene editor.")
        elif self.is_open:
            self.show_message(f"Couldn't read the scenes: {msg}")
        self._run_waiters()

    def _run_waiters(self) -> None:
        waiters, self._waiters = self._waiters, []
        for w in waiters:
            w()

    def apply(
        self,
        op: ops.Op,
        select: Any = _KEEP,
        select_scene: str | None = None,
        local: Callable[[Scene], None] | None = None,
    ) -> None:
        """Sends one op. ``local`` shows its effect straight away; the engine's answer (or the
        next read) replaces it. ``select_scene`` is "new" to go to the scene the op added, or
        "none" to pick again."""
        if self.engine is None:
            return
        scene = self.scene()
        if local is not None and scene is not None:
            local(scene)
            self.render()
        before = {s["id"] for s in (self.cfg or {}).get("scenes", [])}
        said = self._said

        def done(result: Any) -> None:
            if select is not _KEEP:
                self.sel = select
            change = (result or {}).get("change") if isinstance(result, dict) else None
            save_error = change.get("save_error") if isinstance(change, dict) else None
            if save_error:
                self.show_message(
                    f"Changed on the engine, but not saved to the config: {save_error}", "warn"
                )
            elif said == self._said:
                # Clear an old error, but not one said since this edit went out.
                self.show_message("")

            def after() -> None:
                if select_scene == "new":
                    added = next(
                        (s for s in (self.cfg or {}).get("scenes", []) if s["id"] not in before),
                        None,
                    )
                    if added:
                        self.scene_id = added["id"]
                        self.sel = None
                elif select_scene == "none":
                    self.scene_id = None
                    self.sel = None
                self.render()

            self.refresh(after)

        def failed(msg: str) -> None:
            self.show_message(f"The engine refused that: {msg}")
            self.refresh()

        self.engine.call("edit.apply", op, ok=done, err=failed)

    def history(self, method: str) -> None:
        if self.engine is None:
            return
        self.canvas.flush_nudge()

        def failed(msg: str) -> None:
            self.show_message(msg)
            self.refresh()

        self.engine.call(method, ok=lambda _r: (self.show_message(""), self.refresh()), err=failed)

    def patch(self, index: int, patch: dict[str, Any]) -> None:
        s = self.scene()
        if s is None or index >= len(s["items"]):
            return

        def local(sc: Scene) -> None:
            sc["items"][index] = ops.patch_item(sc["items"][index], patch)

        self.apply(ops.set_item(s["id"], index, patch), local=local)

    # ---- what's shown ----

    def scene(self) -> Scene | None:
        if self.cfg is None:
            return None
        return find(self.cfg.get("scenes", []), self.scene_id)

    def item(self) -> Item | None:
        s = self.scene()
        if s is None or self.sel is None or self.sel >= len(s["items"]):
            return None
        return s["items"][self.sel]

    def program_scene(self) -> str | None:
        if self.engine is None:
            return None
        p = self.engine.state.get("program")
        return p.get("scene") if isinstance(p, dict) else None

    def on_program(self) -> bool:
        return bool(self.scene_id) and self.program_scene() == self.scene_id

    def show_message(self, text: str, kind: str = "error") -> None:
        self._said += 1
        self.message.setText(text)
        self.message.setProperty("cwRole", "muted" if kind == "info" else kind)
        self.message.setStyleSheet("font-weight: bold;" if kind == "error" else "")
        self.message.setVisible(bool(text))

    def render(self) -> None:
        cfg = self.cfg
        if not self.is_open or cfg is None:
            self.scene_pick.clear()
            self.canvas.show_scene(None, None, None)
            self.layers.clear()
            placeholder = QTreeWidgetItem(
                ["", "", "Reading the scenes…" if self.is_open else "Not connected"]
            )
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.layers.addTopLevelItem(placeholder)
            for b in (
                self.new_btn,
                self.obs_btn,
                self.dup_scene_btn,
                self.rename_btn,
                self.delete_btn,
                self.undo_btn,
                self.redo_btn,
                self.add_btn,
                self.dup_btn,
                self.remove_btn,
                *self.step_btns.values(),
            ):
                b.setEnabled(False)
            self._render_props()
            self._render_still()
            return
        scenes = cfg.get("scenes", [])
        if self.scene() is None:
            pgm = self.program_scene()
            self.scene_id = pgm if find(scenes, pgm) else (scenes[0]["id"] if scenes else None)
        scene = self.scene()
        # A selection past the end waits for the read in flight: it may be the item just added.
        out_of_range = scene is None or (self.sel is not None and self.sel >= len(scene["items"]))
        if self.sel is not None and out_of_range and not self._reading:
            self.sel = None
        self.undo_btn.setEnabled(bool(cfg.get("can_undo")))
        self.redo_btn.setEnabled(bool(cfg.get("can_redo")))
        self.new_btn.setEnabled(True)
        self.obs_btn.setEnabled(True)
        for b in (self.dup_scene_btn, self.rename_btn, self.delete_btn, self.add_btn):
            b.setEnabled(scene is not None)
        self._render_scenes()
        if self.obs_dialog is not None:
            self.obs_dialog._render()
        if self.canvas.drag is None:
            self.canvas.show_scene(cfg, scene, self.sel)
        self._render_layers()
        self._describe_canvas()
        self._render_props()
        self._render_still()

    def _describe_canvas(self) -> None:
        """The canvas draws its boxes itself, so a screen reader can't see them: say what's on
        it, top of the stack first, and what's selected. The layer list is the way to pick one."""
        scene, cfg = self.scene(), self.cfg or {}
        if scene is None:
            self.canvas.setAccessibleDescription("No scene picked.")
            return
        items = scene["items"]
        names = [item_label(items[i], cfg) for i in reversed(range(len(items)))]
        picked = (
            f"Selected: {item_label(items[self.sel], cfg)}."
            if self.sel is not None and self.sel < len(items)
            else "Nothing selected."
        )
        listed = ", ".join(names) if names else "nothing"
        self.canvas.setAccessibleDescription(
            f"{len(items)} items, top first: {listed}. {picked} Pick an item in the layer list."
        )

    def _render_scenes(self) -> None:
        cfg = self.cfg
        assert cfg is not None
        pgm = self.program_scene()
        self.scene_pick.blockSignals(True)
        self.scene_pick.clear()
        for s in cfg.get("scenes", []):
            name = s.get("name") or s["id"]
            self.scene_pick.addItem(f"● {name} (on program)" if s["id"] == pgm else name, s["id"])
        i = self.scene_pick.findData(self.scene_id)
        self.scene_pick.setCurrentIndex(i)
        self.scene_pick.blockSignals(False)

    def _scene_picked(self, i: int) -> None:
        sid = self.scene_pick.itemData(i)
        if sid and sid != self.scene_id:
            self.canvas.flush_nudge()
            self.scene_id = sid
            self.sel = None
            self.canvas.set_still(None)
            self.render()

    def _render_still(self) -> None:
        """The picture behind the boxes: the program while this scene is on it, else the scene's
        own still, so a scene can be laid out against what it will look like (booth#188)."""
        showing = self._shown and self.is_open and bool(self.scene_id)
        dpr = self.devicePixelRatioF() or 1.0
        width = int(max(320, self.canvas.viewport().width()) * dpr)
        if showing and self.on_program():
            self.scene_still.want(None, None, 0)
            self.still.want(self.engine, width)
            self._note_preview(None)
        elif showing:
            self.still.want(None, 0)
            self.scene_still.want(self.engine, self.scene_id, width)
            self._note_preview(None)
        else:
            self.still.want(None, 0)
            self.scene_still.want(None, None, 0)
            self.canvas.set_still(None)
            self._note_preview(None)

    def _scene_still_came(self, still: Still) -> None:
        if still.scene != self.scene_id or self.on_program() or not self._shown:
            return
        self.canvas.set_still(still.image)
        self._note_preview(still)

    def _note_preview(self, still: Still | None) -> None:
        """Says which sources a scene's still couldn't show live: a still never starts one."""
        unavailable = self.scene_still.unavailable if self.scene_still.scene else None
        if unavailable == NEEDS_FULL_TOKEN:
            text = "No preview of scenes off program: it needs the engine's full API token."
        elif unavailable is not None:
            text = "No preview of scenes off program: this engine is too old to draw one."
        else:
            names = {s["id"]: s.get("name") or s["id"] for s in (self.cfg or {}).get("sources", [])}
            missing = not_live_text(still, names)
            text = f"Preview (off program). {missing}" if missing else ""
        self.preview_note.setText(text)
        self.preview_note.setVisible(bool(text))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._shown = True
        self._render_still()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._shown = False
        self._render_still()

    # ---- layers ----

    def _render_layers(self) -> None:
        cfg, scene = self.cfg, self.scene()
        assert cfg is not None
        fg = self.palette().color(QPalette.ColorRole.Text)
        icons = {k: _icon(k, fg) for k in ("eye", "eye-off", "lock", "unlock")}
        self.layers.blockSignals(True)
        self.layers.clear()
        if scene is None:
            text = "Pick a scene." if cfg.get("scenes") else "No scenes yet: add one."
            row = QTreeWidgetItem(["", "", text])
            row.setFlags(Qt.ItemFlag.NoItemFlags)
            self.layers.addTopLevelItem(row)
        else:
            n = len(scene["items"])
            for layer in range(n):
                i = ops.layer_to_index(layer, n)
                item = scene["items"][i]
                shown = is_visible(item)
                label = item_label(item, cfg) + ("  (scene)" if item.get("scene") else "")
                row = QTreeWidgetItem(["", "", label])
                row.setData(COL_NAME, Qt.ItemDataRole.UserRole, i)
                locked = bool(item.get("locked"))
                row.setIcon(COL_EYE, icons["eye" if shown else "eye-off"])
                row.setToolTip(
                    COL_EYE, "Shown: click to hide" if shown else "Hidden: click to show"
                )
                row.setIcon(COL_LOCK, icons["lock" if locked else "unlock"])
                row.setToolTip(
                    COL_LOCK,
                    "Locked: click to unlock" if locked else "Click to lock in place",
                )
                row.setToolTip(COL_NAME, "Double-click to rename")
                # What a screen reader says for each cell: the action, with the layer's name.
                text_role = Qt.ItemDataRole.AccessibleTextRole
                desc_role = Qt.ItemDataRole.AccessibleDescriptionRole
                row.setData(COL_EYE, text_role, f"{'Hide' if shown else 'Show'} {label}")
                row.setData(COL_EYE, desc_role, "Shown" if shown else "Hidden")
                row.setData(COL_LOCK, text_role, f"{'Unlock' if locked else 'Lock'} {label}")
                row.setData(COL_LOCK, desc_role, "Locked" if locked else "Not locked")
                row.setData(
                    COL_NAME,
                    desc_role,
                    ("Hidden. " if not shown else "")
                    + ("Locked. " if locked else "")
                    + "F2 renames",
                )
                row.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsDragEnabled
                    | Qt.ItemFlag.ItemIsEditable
                )
                if not shown:
                    faint = QColor(fg)
                    faint.setAlphaF(0.5)
                    row.setForeground(COL_NAME, faint)
                self.layers.addTopLevelItem(row)
                if i == self.sel:
                    self.layers.setCurrentItem(row)
            if n == 0:
                row = QTreeWidgetItem(["", "", "This scene is empty."])
                row.setFlags(Qt.ItemFlag.NoItemFlags)
                self.layers.addTopLevelItem(row)
        if self.sel is None:
            self.layers.setCurrentItem(None)
            self.layers.clearSelection()
        self.layers.blockSignals(False)
        none = self.sel is None
        for b in (self.dup_btn, self.remove_btn, *self.step_btns.values()):
            b.setEnabled(not none)

    def layer_row(self, index: int) -> QTreeWidgetItem | None:
        """The layer list's row for config index ``index``."""
        for r in range(self.layers.topLevelItemCount()):
            row = self.layers.topLevelItem(r)
            if row.data(COL_NAME, Qt.ItemDataRole.UserRole) == index:
                return row
        return None

    def _layer_clicked(self, row: QTreeWidgetItem, column: int) -> None:
        i = row.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if i is None:
            return
        if column == COL_EYE:
            self.toggle_visible(i)
        elif column == COL_LOCK:
            self.toggle_lock(i)
        else:
            self.select(i)

    def _layer_picked(self, row: QTreeWidgetItem) -> None:
        """The keyboard or a screen reader chose a layer: select it, like a click on its name."""
        i = row.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if i is not None:
            self.select(i)

    def _layer_double_clicked(self, row: QTreeWidgetItem, column: int) -> None:
        i = row.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if i is None or column != COL_NAME:
            return
        item = self.scene()["items"][i]  # type: ignore[index]
        self.layers.blockSignals(True)
        row.setText(COL_NAME, item.get("name") or item_label(item, self.cfg or {}))
        self.layers.blockSignals(False)
        self.layers.editItem(row, COL_NAME)

    def _layer_renamed(self, row: QTreeWidgetItem, column: int) -> None:
        i = row.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if column == COL_NAME and i is not None:
            self.rename_layer(i, row.text(COL_NAME))

    def toggle_visible(self, i: int) -> None:
        s = self.scene()
        if s is not None:
            self.patch(i, {"visible": not is_visible(s["items"][i])})

    def toggle_lock(self, i: int) -> None:
        s = self.scene()
        if s is not None:
            self.patch(i, {"locked": not s["items"][i].get("locked")})

    def rename_layer(self, i: int, text: str) -> None:
        """A layer's own label. Blank, or back to the source's own name, clears it."""
        s = self.scene()
        if s is None or self.cfg is None:
            return
        item = s["items"][i]
        v = text.strip()
        fallback = item_label({k: x for k, x in item.items() if k != "name"}, self.cfg)
        want = None if not v or v == fallback else v
        if want != item.get("name"):
            self.patch(i, {"name": want})
        else:
            self.render()

    def move_layer(self, from_layer: int, to_layer: int) -> None:
        s = self.scene()
        if s is None:
            return
        op = ops.reorder_layers(s, from_layer, to_layer)
        if op is not None:
            self._move_to(op["from"], op["to"])

    def _move_to(self, frm: int, to: int) -> None:
        s = self.scene()
        if s is None:
            return
        sel = None if self.sel is None else ops.index_after_move(self.sel, frm, to)

        def local(sc: Scene) -> None:
            it = sc["items"].pop(frm)
            sc["items"].insert(to, it)
            self.sel = sel

        self.apply(ops.move_item(s["id"], frm, to), select=sel, local=local)

    def step(self, step: str) -> None:
        s = self.scene()
        if s is None or self.sel is None:
            return
        op = ops.step_item(s, self.sel, step)
        if op is not None:
            self._move_to(op["from"], op["to"])

    def select(self, i: int | None) -> None:
        if i == self.sel:
            return
        self.canvas.flush_nudge()
        self.sel = i
        self.render()

    def duplicate_selected(self) -> None:
        s = self.scene()
        if s is not None and self.sel is not None:
            self.apply(ops.duplicate_item(s, self.sel), select=self.sel + 1)

    def remove_selected(self) -> None:
        s = self.scene()
        if s is None or self.sel is None:
            return
        i = self.sel

        def local(sc: Scene) -> None:
            sc["items"].pop(i)
            self.sel = None

        self.apply(ops.remove_item(s["id"], i), select=None, local=local)

    # ---- scenes ----

    def ask_text(self, title: str, label: str, value: str = "") -> str | None:
        """Asks for a line of text; None when cancelled or blank. Tests replace it."""
        text, ok = QInputDialog.getText(self, title, label, QLineEdit.EchoMode.Normal, value)
        return text.strip() if ok and text.strip() else None

    def _ask_new_scene(self) -> None:
        name = self.ask_text("New scene", "Name")
        if name:
            self.add_scene(name)

    def _ask_rename_scene(self) -> None:
        s = self.scene()
        if s is None:
            return
        name = self.ask_text("Rename scene", "Name", s.get("name") or s["id"])
        if name:
            self.rename_scene(name)

    def add_scene(self, name: str) -> None:
        if self.cfg is not None:
            self.apply(ops.add_scene(self.cfg.get("scenes", []), name), select_scene="new")

    def duplicate_scene(self) -> None:
        if self.cfg is not None and self.scene_id:
            self.apply(ops.duplicate_scene(self.cfg["scenes"], self.scene_id), select_scene="new")

    def rename_scene(self, name: str) -> None:
        if self.scene_id:
            self.apply(ops.rename_scene(self.scene_id, name))

    def delete_scene(self) -> None:
        if self.scene_id:
            self.apply(ops.remove_scene(self.scene_id), select_scene="none")

    # ---- importing from OBS (booth#58) ----

    def show_obs_import(self) -> ObsImportDialog | None:
        """Opens Import from OBS…, or brings the open one forward. It doesn't block the
        editor, so a note's Show can be looked at with the dialog still up."""
        if not self.is_open or self.engine is None:
            return None
        if self.obs_dialog is not None:
            self.obs_dialog.raise_()
            self.obs_dialog.activateWindow()
            return self.obs_dialog
        d = ObsImportDialog(self.engine, lambda: self.cfg, lambda: self.history("edit.undo"), self)
        d.show_wanted.connect(self.focus)
        d.windows_wanted.connect(self.walk_windows)

        def closed() -> None:
            if self.obs_dialog is d:
                self.obs_dialog = None
            d.deleteLater()

        d.finished.connect(closed)
        self.obs_dialog = d
        d.show()
        return d

    def walk_windows(self, ids: list[str]) -> None:
        """The guided pass over window captures: each shown in turn, above the canvas."""
        names = {s["id"]: s.get("name") or s["id"] for s in (self.cfg or {}).get("sources", [])}
        self.refresh(lambda: self.window_pass.start(ids, names))

    def focus(self, scene_id: str, source_id: str) -> None:
        """Shows ``scene_id`` (or the first scene ``source_id`` is in) with that source's item
        selected, once the config read after the change is in."""

        def go() -> None:
            sid, index = where(self.cfg, scene_id or None, source_id or None)
            if not sid:
                name = source_id or scene_id
                self.show_message(f"`{name}` isn't in any scene.", "info")
                return
            self.scene_id, self.sel = sid, index
            self.render()
            self._raise_dock()

        self.refresh(go)

    def _raise_dock(self) -> None:
        w = self.parentWidget()
        while w is not None and not isinstance(w, QDockWidget):
            w = w.parentWidget()
        if w is not None:
            w.show()
            w.raise_()

    # ---- adding items ----

    def place_new(self, size: g.Size | None) -> dict[str, Any]:
        """Where a new item goes: at its own size, centred, when it fits; else fitted to the
        canvas."""
        assert self.cfg is not None
        c = self.cfg["canvas"]
        if size and size[0] <= c["width"] and size[1] <= c["height"]:
            r = g.Rect((c["width"] - size[0]) / 2, (c["height"] - size[1]) / 2, size[0], size[1])
            return g.transform_for(r, None)
        return g.transform_for(g.fit_to_canvas(c, size[0] / size[1] if size else None), None)

    def show_add(self) -> None:
        cfg, s = self.cfg, self.scene()
        if cfg is None or s is None:
            return
        d = AddDialog(cfg, s, self, load_devices=self.load_audio_devices)
        if d.exec() != QDialog.DialogCode.Accepted or d.choice is None:
            return
        what, value = d.choice
        if what == "existing":
            self.add_existing(value)
        elif what == "overlay":
            self.show_overlay()
        else:
            self.create_source(*value)

    def show_overlay(self, select: tuple[str, dict[str, Any]] | None = None) -> None:
        """The Overlay picker (booth#42): one of the engine's overlay pages as a browser source.
        ``select`` opens it on that page and options (the totals panel's goals, booth#27).
        With no scene open it still opens, for Copy URL, with Add turned off."""
        if self.engine is None:
            return
        can_add = self.is_open and self.scene() is not None
        if select is None and not can_add:
            return
        d = self.overlay_dialog(select=select, can_add=can_add)
        accepted = d.exec() == QDialog.DialogCode.Accepted
        choice = d.choice
        d.deleteLater()
        if accepted and choice is not None and self.is_open and self.scene() is not None:
            self.add_overlay(*choice)

    def overlay_dialog(self, **kw: Any) -> OverlayDialog:
        assert self.engine is not None
        if self.overlay_tokens is None or self.overlay_tokens.engine is not self.engine:
            self.overlay_tokens = OverlayTokens(self.engine)
        return OverlayDialog(self.engine, self.overlay_tokens, self, **kw)

    def add_overlay(self, name: str, values: dict[str, Any]) -> None:
        """A browser source on the overlay page's URL, on top of this scene."""
        self.create_source("browser", name, values)

    def load_audio_devices(self, done: Callable[[list[dict[str, Any]]], None]) -> None:
        """What the engine can capture, for the Add dialog's audio picker. An engine without
        ``audio.devices`` leaves the picker at System audio and typing a node."""
        if self.engine is None or not self.is_open:
            return

        def got(r: Any) -> None:
            devices = r.get("devices") if isinstance(r, dict) else None
            done(devices if isinstance(devices, list) else [])

        self.engine.call("audio.devices", ok=got, err=lambda _msg: done([]))

    def add_existing(self, value: str) -> None:
        """``source:<id>`` or ``scene:<id>`` on top of this scene."""
        cfg, s = self.cfg, self.scene()
        if cfg is None or s is None:
            return
        what, _, ident = value.partition(":")
        if not ident:
            return
        item: Item = {"scene": ident} if what == "scene" else {"source": ident}
        # A mic or an audio file has no picture: it goes in without a box.
        t = self.place_new(g.source_size(item, cfg)) if has_picture(item, cfg) else None
        op = ops.add_existing(
            s, None if what == "scene" else ident, ident if what == "scene" else None, t
        )
        self.apply(op, select=len(s["items"]))

    def create_source(self, kind: str, name: str, values: dict[str, Any]) -> None:
        cfg, s = self.cfg, self.scene()
        if cfg is None or s is None:
            return
        src = ops.new_source(kind, name, values, (x["id"] for x in cfg.get("sources", [])))
        w, h = src.get("width"), src.get("height")
        size = (w, h) if isinstance(w, int) and isinstance(h, int) else None
        t = self.place_new(size) if source_has_picture(src) else None
        self.apply(ops.add_new_source(s, cfg.get("sources", []), src, t), select=len(s["items"]))

    # ---- the transform panel ----

    def _build_props(self) -> None:
        c = self.props_col
        self.info = QLabel()
        self.info.setObjectName("editor-info")
        self.info.setWordWrap(True)
        self.info.setProperty("cwRole", "muted")
        c.addWidget(self.info)
        self.remove_box_btn = _button(
            "Remove box",
            "It draws nothing; take its position and size out of the scene",
            lambda: self._patch_sel({"transform": None}),
        )
        c.addWidget(self.remove_box_btn)

        self.form = QWidget()
        f = QGridLayout(self.form)
        f.setContentsMargins(0, 0, 0, 0)
        self.rect_fields: dict[str, QDoubleSpinBox] = {}
        for n, (key, label) in enumerate((("x", "X"), ("y", "Y"), ("w", "Width"), ("h", "Height"))):
            s = _spin(-1e6, 1e6)
            s.setObjectName(f"editor-{key}")
            s.setAccessibleName(label)
            s.valueChanged.connect(lambda v, k=key: self.set_rect(k, v))
            self.rect_fields[key] = s  # type: ignore[assignment]
            f.addWidget(QLabel(label), n // 2, (n % 2) * 2)
            f.addWidget(s, n // 2, (n % 2) * 2 + 1)
        row = 2
        self.rotation = QComboBox()
        for r in (0, 90, 180, 270):
            self.rotation.addItem(f"{r}°", r)
        self.rotation.setAccessibleName("Rotation")
        self.rotation.activated.connect(
            lambda i: self._patch_sel({"rotation": self.rotation.itemData(i)})
        )
        self.opacity = _spin(0, 100, 0)
        self.opacity.setAccessibleName("Opacity %")
        self.opacity.setSuffix(" %")
        self.opacity.valueChanged.connect(self.set_opacity)
        f.addWidget(QLabel("Rotation"), row, 0)
        f.addWidget(self.rotation, row, 1)
        f.addWidget(QLabel("Opacity"), row, 2)
        f.addWidget(self.opacity, row, 3)
        row += 1
        self.fit = QComboBox()
        self.fit.addItem("Stretch to the box", "stretch")
        self.fit.addItem("Fit inside the box", "contain")
        self.fit.setAccessibleName("Fit")
        self.fit.activated.connect(lambda i: self.set_fit(self.fit.itemData(i)))
        self.anchor = QComboBox()
        for a in ANCHORS:
            self.anchor.addItem(a.replace("-", " "), a)
        self.anchor.setAccessibleName("Anchor")
        self.anchor.activated.connect(lambda i: self.set_anchor(self.anchor.itemData(i)))
        f.addWidget(QLabel("Fit"), row, 0)
        f.addWidget(self.fit, row, 1)
        f.addWidget(QLabel("Anchor"), row, 2)
        f.addWidget(self.anchor, row, 3)
        row += 1
        f.addWidget(QLabel("<b>Crop</b>"), row, 0, 1, 4)
        row += 1
        self.crop_fields: dict[str, QSpinBox] = {}
        for n, side in enumerate(("left", "top", "right", "bottom")):
            s = _spin(0, 100_000, 0)
            s.setObjectName(f"editor-crop-{side}")
            s.setAccessibleName(f"Crop {side}")
            s.valueChanged.connect(lambda v, sd=side: self.set_crop(sd, v))
            self.crop_fields[side] = s  # type: ignore[assignment]
            f.addWidget(QLabel(side.capitalize()), row + n // 2, (n % 2) * 2)
            f.addWidget(s, row + n // 2, (n % 2) * 2 + 1)
        row += 2
        actions = QGridLayout()
        actions.addWidget(
            _button(
                "Fit to canvas", "Biggest box of the picture's shape, centred", self.fit_canvas
            ),
            0,
            0,
        )
        actions.addWidget(_button("Fill canvas", "The whole canvas", self.fill_canvas), 0, 1)
        actions.addWidget(
            _button("Source size", "The picture's own size, where it is now", self.source_size),
            1,
            0,
        )
        actions.addWidget(_button("Reset crop", "Show the whole picture", self.reset_crop), 1, 1)
        f.addLayout(actions, row, 0, 1, 4)
        c.addWidget(self.form)

        self.filters_heading = QLabel("<b>Filters</b>")
        c.addWidget(self.filters_heading)
        self.filters_box = QWidget()
        self.filters_box.setObjectName("editor-filters")
        self.filters_col = QVBoxLayout(self.filters_box)
        self.filters_col.setContentsMargins(0, 0, 0, 0)
        c.addWidget(self.filters_box)
        # The camera behind the item, when it's one with controls (castwright#439).
        self.camera = CameraControls()
        c.addWidget(self.camera)
        c.addStretch(1)

    def _render_props(self) -> None:
        cfg, item = self.cfg, self.item()
        if cfg is None or item is None or self.sel is None:
            self.info.setText("Select an item on the canvas or in the layers.")
            for w in (self.remove_box_btn, self.form, self.filters_heading, self.filters_box):
                w.hide()
            self._filters_key = None
            self.camera.show_source(None)
            return
        label = item_label(item, cfg)
        if not has_picture(item, cfg):
            # Sound only: nothing to place. A box left over from before can go.
            self.info.setText(f"{label} · sound only, no picture: it's in this scene for the mix.")
            self.remove_box_btn.setVisible(bool(item.get("transform")))
            for w in (self.form, self.filters_heading, self.filters_box):
                w.hide()
            self._filters_key = None
            self.camera.show_source(None)
            return
        self.remove_box_btn.hide()
        self.camera.show_source(camera_source(item, cfg))
        self.form.show()
        self.filters_heading.show()
        self.filters_box.show()
        size = g.source_size(item, cfg)
        r = (
            self.canvas.rect_of(self.sel)
            if self.canvas.scene_ is self.scene()
            else g.item_rect(item, cfg)
        )
        crop = crop_of(item)
        t = item.get("transform") or {}
        bits = [label + (" (nested scene)" if item.get("scene") else "")]
        bits.append(f"picture {size[0]}×{size[1]}" if size else "picture size not known yet")  # noqa: RUF001
        if item.get("locked"):
            bits.append("locked on the canvas")
        self.info.setText(" · ".join(bits))
        self._updating = True
        try:
            for key, v in (("x", r.x), ("y", r.y), ("w", r.w), ("h", r.h)):
                s = self.rect_fields[key]
                # Don't wipe what's being typed when an unrelated edit comes back.
                if not (s.hasFocus() and round(s.value(), 2) == round(v, 2)):
                    s.setValue(v)
            for side, s in self.crop_fields.items():
                s.setValue(crop[side])
            self.rotation.setCurrentIndex(self.rotation.findData(rotation_of(item)))
            self.opacity.setValue(round(float(item.get("alpha", 1.0)) * 100))
            fit = t.get("fit") or "stretch"
            self.fit.setCurrentIndex(self.fit.findData(fit if fit in FITS else "stretch"))
            self.anchor.setCurrentIndex(self.anchor.findData(t.get("anchor") or "center"))
            self.anchor.setEnabled(fit == "contain")
        finally:
            self._updating = False
        self._render_filters(item)

    def _patch_sel(self, patch: dict[str, Any]) -> None:
        if self.sel is not None and not self._updating:
            self.patch(self.sel, patch)

    def _sel_rect(self) -> tuple[Item, g.Rect] | None:
        item = self.item()
        if item is None or self.cfg is None:
            return None
        return item, g.item_rect(item, self.cfg)

    def set_rect(self, key: str, v: float) -> None:
        """One of X, Y, Width, Height typed in."""
        if self._updating:
            return
        got = self._sel_rect()
        if got is None:
            return
        item, r = got
        if key in ("w", "h"):
            v = max(1.0, v)
        nxt = replace(r, **{key: v})
        if nxt == r:
            return
        self._patch_sel({"transform": g.transform_for(nxt, item.get("transform"))})

    def set_crop(self, side: str, v: int) -> None:
        if self._updating:
            return
        item = self.item()
        if item is None or self.cfg is None:
            return
        crop = crop_of(item)
        nxt = {**crop, side: max(0, int(v))}
        if nxt == crop:
            return
        size = g.source_size(item, self.cfg)
        if size and (
            nxt["left"] + nxt["right"] >= size[0] or nxt["top"] + nxt["bottom"] >= size[1]
        ):
            self.show_message("That crop leaves nothing of the picture.")
            self.render()
            return
        self._patch_sel({"crop": nxt})

    def set_opacity(self, v: int) -> None:
        if not self._updating:
            self._patch_sel({"alpha": min(1.0, max(0.0, v / 100))})

    def set_fit(self, fit: str) -> None:
        got = self._sel_rect()
        if got is not None:
            item, r = got
            self._patch_sel(
                {"transform": {**g.transform_for(r, item.get("transform")), "fit": fit}}
            )

    def set_anchor(self, anchor: str) -> None:
        got = self._sel_rect()
        if got is not None:
            item, r = got
            t = {**g.transform_for(r, item.get("transform")), "anchor": anchor}
            self._patch_sel({"transform": t})

    def _aspect(self, item: Item) -> float | None:
        assert self.cfg is not None
        size = g.source_size(item, self.cfg)
        if not size:
            return None
        vw, vh = g.visible_size(size, crop_of(item), rotation_of(item))
        return vw / vh

    def fit_canvas(self) -> None:
        got = self._sel_rect()
        if got is not None and self.cfg is not None:
            item, _ = got
            r = g.fit_to_canvas(self.cfg["canvas"], self._aspect(item))
            self._patch_sel({"transform": g.transform_for(r, item.get("transform"))})

    def fill_canvas(self) -> None:
        got = self._sel_rect()
        if got is not None and self.cfg is not None:
            item, _ = got
            c = self.cfg["canvas"]
            r = g.Rect(0, 0, c["width"], c["height"])
            self._patch_sel({"transform": g.transform_for(r, item.get("transform"))})

    def source_size(self) -> None:
        got = self._sel_rect()
        if got is None or self.cfg is None:
            return
        item, r = got
        size = g.source_size(item, self.cfg)
        if not size:
            self.show_message(
                "The engine hasn't seen a frame from this source yet, so its size isn't known."
            )
            return
        vw, vh = g.visible_size(size, crop_of(item), rotation_of(item))
        self._patch_sel(
            {"transform": g.transform_for(g.Rect(r.x, r.y, vw, vh), item.get("transform"))}
        )

    def reset_crop(self) -> None:
        self._patch_sel({"crop": {"left": 0, "top": 0, "right": 0, "bottom": 0}})

    # ---- filters ----

    def _load_filter_kinds(self) -> None:
        if self._kinds_asked or self.engine is None or not self.is_open:
            return
        self._kinds_asked = True

        def got(r: Any) -> None:
            self.filter_kinds = (r or {}).get("filters") or [] if isinstance(r, dict) else []
            self._filters_key = None
            item = self.item()
            if item is not None:
                self._render_filters(item)

        def failed(msg: str) -> None:
            self._kinds_asked = False
            self.show_message(f"Couldn't read the filter kinds: {msg}")

        self.engine.call("filters.list", ok=got, err=failed)

    def _render_filters(self, item: Item) -> None:
        """Rebuilt only when the item's filters (or the kinds) change, so a field being typed
        in keeps its focus through unrelated edits."""
        self._load_filter_kinds()
        key = json.dumps(
            [
                self.scene_id,
                self.sel,
                item.get("scene"),
                item.get("filters"),
                item.get("filters_off"),
                self.filter_kinds is not None,
            ],
            sort_keys=True,
            default=str,
        )
        if key == self._filters_key:
            return
        self._filters_key = key
        focused = self.focusWidget()
        focus_name = (
            focused.objectName() if focused and self.filters_box.isAncestorOf(focused) else ""
        )
        while self.filters_col.count():
            w = self.filters_col.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        if item.get("scene"):
            self.filters_col.addWidget(
                QLabel("A nested scene has no filters of its own; put them on its items.")
            )
            return
        kinds = self.filter_kinds or []
        kind_of = {k["type"]: k for k in kinds}
        es = fl.entries(item)
        if not es:
            self.filters_col.addWidget(QLabel("No filters."))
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
                "Switch this filter off (kept, not drawn)" if e.on else "Switch this filter on"
            )
            on.toggled.connect(
                lambda _c, e=e: self._patch_sel(fl.toggle_filter(self.item() or {}, e))
            )
            head.addWidget(on, 1)
            up = _button(
                "↑",
                "Earlier: drawn before the filters below it",
                lambda e=e: self._move_filter(e, -1),
            )
            up.setEnabled(e.on and e.index > 0)
            down = _button(
                "↓", "Later: drawn after the filters above it", lambda e=e: self._move_filter(e, 1)
            )
            down.setEnabled(e.on and e.index < ons - 1)
            rm = _button(
                "✕",
                "Remove this filter",
                lambda e=e: self._patch_sel(fl.remove_filter(self.item() or {}, e)),
            )
            for b, name in ((up, "Earlier"), (down, "Later"), (rm, "Remove filter")):
                b.setAccessibleName(name)
                head.addWidget(b)
            rc.addLayout(head)
            kind = kind_of.get(e.filter.get("type"))
            if kind and kind.get("about"):
                row.setToolTip(kind["about"])
            if kind and kind.get("params"):
                grid = QFormLayout()
                for p in kind["params"]:
                    grid.addRow(p["name"], self._filter_field(e, p, key_))
                rc.addLayout(grid)
            self.filters_col.addWidget(row)
        add = QWidget()
        ar = QHBoxLayout(add)
        ar.setContentsMargins(0, 4, 0, 0)
        pick = QComboBox()
        pick.setObjectName("filter-add-kind")
        pick.setAccessibleName("Kind of filter")
        for k in kinds:
            pick.addItem(fl.kind_label(k["type"]), k["type"])
            pick.setItemData(pick.count() - 1, k.get("about", ""), Qt.ItemDataRole.ToolTipRole)
        pick.setEnabled(bool(kinds))
        add_btn = _button(
            "Add filter",
            "Add it after the item's other filters",
            lambda: self.add_filter(pick.currentData()),
            "filter-add",
        )
        add_btn.setEnabled(bool(kinds))
        ar.addWidget(pick, 1)
        ar.addWidget(add_btn)
        self.filters_col.addWidget(add)
        if focus_name:
            w = self.filters_box.findChild(QWidget, focus_name)
            if w is not None:
                w.setFocus()

    def _filter_field(self, e: fl.Entry, p: dict[str, Any], key: str) -> QLineEdit:
        edit = QLineEdit(fl.param_value(e.filter, p))
        edit.setObjectName(f"{key}-{p['name']}")
        edit.setAccessibleName(p["name"])
        rng = ""
        if p.get("kind") == "number" and p.get("min") is not None and p.get("max") is not None:
            rng = f" ({p['min']} to {p['max']})"
        default = f", default {p['default']}" if p.get("default") is not None else ""
        edit.setToolTip(f"{p['name']}{rng}{default}")
        if p.get("kind") == "color":
            edit.setPlaceholderText("#rrggbb")

        def changed() -> None:
            if edit.text() == fl.param_value(e.filter, p):
                return
            patch = fl.set_param(self.item() or {}, e, p, edit.text())
            if patch is None:
                self.show_message(f"{p['name']} wants a number{rng}.")
                edit.setText(fl.param_value(e.filter, p))
            else:
                self._patch_sel(patch)

        edit.editingFinished.connect(changed)
        return edit

    def _move_filter(self, e: fl.Entry, by: int) -> None:
        p = fl.move_filter(self.item() or {}, e, by)
        if p is not None:
            self._patch_sel(p)

    def add_filter(self, kind_type: str | None, path: str | None = None) -> None:
        """Adds a filter of ``kind_type`` after the item's others. A mask or LUT needs its file
        first: ``path``, or asked for."""
        item = self.item()
        kind = next((k for k in self.filter_kinds or [] if k["type"] == kind_type), None)
        if item is None or kind is None:
            return
        need = fl.needs_path(kind)
        values: dict[str, Any] = {}
        if need:
            v = path or self.ask_text(
                fl.kind_label(kind["type"]), f"{need['name']} on the engine's machine"
            )
            if not v:
                return
            values[need["name"]] = v
        self._patch_sel(fl.add_filter(item, fl.new_filter(kind, values)))
