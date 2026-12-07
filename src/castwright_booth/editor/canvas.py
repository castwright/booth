"""The scene editor's canvas: the scene at program resolution, each item a box.

A :class:`QGraphicsView` over a :class:`QGraphicsScene` whose coordinates are canvas pixels, so
the view's transform is the only scaling and ``mapToScene`` gives canvas positions directly.
Drag a box to move it, a handle to resize it (corners keep the shape unless Shift is held),
and Alt-drag a handle to crop. Edges snap to the canvas and to the other boxes unless Ctrl is
held. Arrow keys nudge (Shift for 10 px).

The canvas only shows and measures: what a drag means is worked out in :mod:`.geometry`, and
a finished change goes out as ``committed(index, patch)`` for the panel to send. One drag is
one edit, sent on release, and a run of arrow-key nudges is one edit too, so the engine's
undo history stays useful.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QResizeEvent,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QWidget,
)

from . import geometry as g
from .model import Config, Scene, crop_of, has_picture, is_visible, item_label, rotation_of

#: How close, in screen pixels, a dragged edge has to come to a line to snap to it.
SNAP_PX = 8
#: Arrow-key nudges commit as one edit once the keys rest this long.
NUDGE_COMMIT_MS = 400
#: A press has to move this far, in screen pixels, before it's a drag.
DRAG_START_PX = 2
#: Handle size on screen.
HANDLE_PX = 9
#: Room around the canvas inside the view, in screen pixels.
MARGIN_PX = 12

LABEL_Z = 5e4  # box labels: above the boxes (z = index), under the handles (1e5)
LABEL_PAD_X, LABEL_PAD_Y = 4, 1  # screen pixels between a box label and its backing's edge
ROLE = 0  # QGraphicsItem.data key: ("box", index) or ("handle", name)

CURSORS = {
    "n": Qt.CursorShape.SizeVerCursor,
    "s": Qt.CursorShape.SizeVerCursor,
    "e": Qt.CursorShape.SizeHorCursor,
    "w": Qt.CursorShape.SizeHorCursor,
    "nw": Qt.CursorShape.SizeFDiagCursor,
    "se": Qt.CursorShape.SizeFDiagCursor,
    "ne": Qt.CursorShape.SizeBDiagCursor,
    "sw": Qt.CursorShape.SizeBDiagCursor,
}


def handle_point(r: g.Rect, h: str) -> tuple[float, float]:
    x = r.x if "w" in h else r.right if "e" in h else r.x + r.w / 2
    y = r.y if "n" in h else r.bottom if "s" in h else r.y + r.h / 2
    return x, y


@dataclass
class Drag:
    kind: str  # "move", "resize" or "crop"
    index: int
    handle: str | None
    start: QPointF
    start_rect: g.Rect
    rect: g.Rect
    crop: dict[str, int]
    size: g.Size | None
    moved: bool = False


@dataclass
class Nudge:
    index: int
    rect: g.Rect


class EditorCanvas(QGraphicsView):
    """The canvas. The panel hands it the config, the scene and the selection with
    :meth:`show_scene`; it says what the user did with the signals."""

    #: An item was clicked (its config index), or the empty canvas (None).
    selected = Signal(object)
    #: A drag or nudge finished: (index, set-item patch).
    committed = Signal(int, dict)
    #: Delete or Backspace on the selection.
    remove_wanted = Signal()
    #: Something to tell the user that isn't an error.
    info = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("editor-canvas")
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(160, 90)
        self.setAccessibleName("Scene canvas")
        self.gs = QGraphicsScene(self)
        self.setScene(self.gs)
        self.cfg: Config | None = None
        self.scene_: Scene | None = None
        self.sel: int | None = None
        self.drag: Drag | None = None
        self.nudged: Nudge | None = None
        self._nudge_timer = QTimer(self)
        self._nudge_timer.setSingleShot(True)
        self._nudge_timer.timeout.connect(self.flush_nudge)
        self._boxes: dict[int, QGraphicsRectItem] = {}
        self._labels: dict[int, QGraphicsRectItem] = {}
        self._handles: list[QGraphicsRectItem] = []
        self._frame = QGraphicsRectItem()
        self._frame.setZValue(-3)
        self._frame.setPen(QPen(Qt.PenStyle.NoPen))
        self.gs.addItem(self._frame)
        self._still = QGraphicsPixmapItem()
        self._still.setZValue(-2)
        self._still.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._still.setVisible(False)
        self.gs.addItem(self._still)
        self._gx = QGraphicsLineItem()
        self._gy = QGraphicsLineItem()
        for line in (self._gx, self._gy):
            line.setZValue(1e6)
            line.setVisible(False)
            self.gs.addItem(line)

    # ---- what's shown ----

    @property
    def scale_(self) -> float:
        """Screen pixels per canvas pixel."""
        return self.transform().m11() or 1.0

    def show_scene(self, cfg: Config | None, scene: Scene | None, sel: int | None) -> None:
        """Draws ``scene``. A drag or nudge in progress keeps its box where the user has it."""
        self.cfg, self.scene_, self.sel = cfg, scene, sel
        if cfg is None:
            self._clear_boxes()
            self._frame.setRect(QRectF())
            return
        c = cfg["canvas"]
        canvas = QRectF(0, 0, c["width"], c["height"])
        if self._frame.rect() != canvas:
            self._frame.setRect(canvas)
            self.gs.setSceneRect(canvas)
            self._fit()
        self._frame.setBrush(QBrush(self._colors()["canvas"]))
        self._rebuild()

    def set_still(self, image: QImage | None) -> None:
        """The program picture behind the boxes, stretched over the canvas; None hides it."""
        if image is None or image.isNull() or self.cfg is None:
            self._still.setVisible(False)
            self._still.setPixmap(QPixmap())
            return
        c = self.cfg["canvas"]
        self._still.setPixmap(QPixmap.fromImage(image))
        self._still.setTransform(
            QTransform.fromScale(c["width"] / image.width(), c["height"] / image.height())
        )
        self._still.setVisible(True)

    @property
    def still_shown(self) -> bool:
        return self._still.isVisible()

    def _colors(self) -> dict[str, QColor]:
        pal = self.palette()
        hl = pal.color(QPalette.ColorRole.Highlight)
        fg = pal.color(QPalette.ColorRole.WindowText)
        base = pal.color(QPalette.ColorRole.Base)
        win = pal.color(QPalette.ColorRole.Window)
        return {
            "canvas": base.darker(130) if base.lightness() > 60 else base.darker(160),
            "box": fg,
            "fill": QColor(hl.red(), hl.green(), hl.blue(), 28),
            "sel": hl,
            # The window colour, mostly opaque: dark under the dark theme's light text and
            # light under the light theme's dark text.
            "label_bg": QColor(win.red(), win.green(), win.blue(), 200),
            "guide": QColor("#ff3d9a"),
        }

    def _fit(self) -> None:
        r = self._frame.rect()
        if r.isEmpty() or self.viewport().width() <= 0:
            return
        vw = max(1, self.viewport().width() - 2 * MARGIN_PX)
        vh = max(1, self.viewport().height() - 2 * MARGIN_PX)
        k = min(vw / r.width(), vh / r.height())
        self.setTransform(QTransform.fromScale(k, k))
        self.centerOn(r.center())
        # Handles and labels ignore the view's scale, so their placement depends on it.
        self._place_handles()
        for i in self._labels:
            self._place_label(i, self.rect_of(i))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _clear_boxes(self) -> None:
        for b in self._boxes.values():
            self.gs.removeItem(b)
        self._boxes.clear()
        for lb in self._labels.values():
            self.gs.removeItem(lb)
        self._labels.clear()
        for h in self._handles:
            self.gs.removeItem(h)
        self._handles.clear()

    def rect_of(self, index: int) -> g.Rect:
        """Where box ``index`` is drawn now: mid-drag or mid-nudge, or from the config."""
        if self.drag and self.drag.index == index:
            return self.drag.rect
        if self.nudged and self.nudged.index == index:
            return self.nudged.rect
        assert self.scene_ is not None and self.cfg is not None
        return g.item_rect(self.scene_["items"][index], self.cfg)

    def _rebuild(self) -> None:
        self._clear_boxes()
        cfg, scene = self.cfg, self.scene_
        if cfg is None or scene is None:
            return
        col = self._colors()
        for i, item in enumerate(scene["items"]):
            if not has_picture(item, cfg):
                continue  # sound only: nothing to place
            r = self.rect_of(i)
            box = QGraphicsRectItem(QRectF(0, 0, r.w, r.h))
            box.setPos(r.x, r.y)
            box.setZValue(i)
            box.setData(ROLE, ("box", i))
            selected = i == self.sel
            locked = bool(item.get("locked"))
            pen = QPen(col["sel"] if selected else col["box"], 2 if selected else 1)
            pen.setCosmetic(True)
            if locked:
                pen.setStyle(Qt.PenStyle.DashLine)
            box.setPen(pen)
            box.setBrush(QBrush(col["fill"]) if selected else QBrush(Qt.BrushStyle.NoBrush))
            if not is_visible(item):
                box.setOpacity(0.35)
            box.setCursor(Qt.CursorShape.ArrowCursor if locked else Qt.CursorShape.SizeAllCursor)
            t = item.get("transform") or {}
            if t.get("fit") == "contain":
                size = g.source_size(item, cfg)
                if size:
                    vw, vh = g.visible_size(size, crop_of(item), rotation_of(item))
                    p = g.picture_rect(g.Rect(0, 0, r.w, r.h), t, vw / vh)
                    pic = QGraphicsRectItem(QRectF(p.x, p.y, p.w, p.h), box)
                    pp = QPen(col["box"], 1, Qt.PenStyle.DotLine)
                    pp.setCosmetic(True)
                    pic.setPen(pp)
            self._add_label(i, r, item_label(item, cfg), selected, col)
            if not is_visible(item):
                self._labels[i].setOpacity(0.35)
            self.gs.addItem(box)
            self._boxes[i] = box
        self._place_handles()

    def _add_label(self, index: int, r: g.Rect, text: str, selected: bool, col) -> None:
        """The box's name in its top-left corner, on a backing so it reads over any picture.
        Labels sit above every box, the selected one's on top, so a box that starts at the
        same corner can't cover it. They carry no ROLE: a click goes through to the boxes.
        Both stay a fixed screen size whatever the zoom."""
        back = QGraphicsRectItem()
        back.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        back.setPen(QPen(Qt.PenStyle.NoPen))
        back.setBrush(QBrush(col["label_bg"]))
        back.setZValue(LABEL_Z + (len(self.scene_["items"]) if selected else index))
        label = QGraphicsSimpleTextItem(text, back)
        label.setBrush(QBrush(col["sel"] if selected else col["box"]))
        label.setPos(LABEL_PAD_X, LABEL_PAD_Y)
        tr = label.boundingRect()
        back.setRect(QRectF(0, 0, tr.width() + 2 * LABEL_PAD_X, tr.height() + 2 * LABEL_PAD_Y))
        self.gs.addItem(back)
        self._labels[index] = back
        self._place_label(index, r)

    def _place_label(self, index: int, r: g.Rect) -> None:
        self._labels[index].setPos(r.x + 2 / self.scale_, r.y + 2 / self.scale_)

    def _place_handles(self) -> None:
        for h in self._handles:
            self.gs.removeItem(h)
        self._handles.clear()
        if self.sel is None or self.scene_ is None or self.sel not in self._boxes:
            return
        if self.scene_["items"][self.sel].get("locked"):
            return
        r = self.rect_of(self.sel)
        col = self._colors()
        half = HANDLE_PX / 2
        for name in g.HANDLES:
            x, y = handle_point(r, name)
            h = QGraphicsRectItem(QRectF(-half, -half, HANDLE_PX, HANDLE_PX))
            h.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
            h.setPos(x, y)
            h.setZValue(1e5)
            h.setBrush(QBrush(col["sel"]))
            h.setPen(QPen(col["canvas"], 1))
            h.setData(ROLE, ("handle", name))
            h.setCursor(CURSORS[name])
            self.gs.addItem(h)
            self._handles.append(h)

    def _move_box(self, index: int, r: g.Rect) -> None:
        box = self._boxes.get(index)
        if box is None:
            return
        box.setPos(r.x, r.y)
        box.setRect(QRectF(0, 0, r.w, r.h))
        if index in self._labels:
            self._place_label(index, r)
        if index == self.sel:
            self._place_handles()

    def _show_guides(self, guides: g.Guides) -> None:
        if self.cfg is None:
            return
        c = self.cfg["canvas"]
        pen = QPen(self._colors()["guide"], 1)
        pen.setCosmetic(True)
        for line, at, vertical in ((self._gx, guides.x, True), (self._gy, guides.y, False)):
            line.setVisible(at is not None)
            if at is None:
                continue
            line.setPen(pen)
            if vertical:
                line.setLine(at, 0, at, c["height"])
            else:
                line.setLine(0, at, c["width"], at)

    @property
    def guides(self) -> g.Guides:
        """The guides on show, for tests."""
        return g.Guides(
            self._gx.line().x1() if self._gx.isVisible() else None,
            self._gy.line().y1() if self._gy.isVisible() else None,
        )

    # ---- pointer ----

    def hit(self, pos) -> tuple[str, Any] | None:
        """What's under a view position: ("handle", name), ("box", index) or None."""
        for it in self.items(pos):
            while it is not None:
                role = it.data(ROLE)
                if role:
                    return tuple(role)
                it = it.parentItem()
        return None

    def view_point(self, x: float, y: float):
        """A canvas position in view coordinates (for tests and the bench)."""
        return self.mapFromScene(QPointF(x, y))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self.cfg is None or not self.scene_:
            return super().mousePressEvent(event)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        hit = self.hit(event.position().toPoint())
        if hit is None:
            self.flush_nudge()
            self.selected.emit(None)
            return
        if hit[0] == "handle":
            index, handle = self.sel, hit[1]
        else:
            index, handle = hit[1], None
        if index is None:
            return
        item = self.scene_["items"][index]
        if index != self.sel:
            self.flush_nudge()
            self.selected.emit(index)
        if item.get("locked"):
            return
        size = g.source_size(item, self.cfg)
        kind = "move"
        if handle:
            kind = "crop" if event.modifiers() & Qt.KeyboardModifier.AltModifier else "resize"
        if kind == "crop" and not size:
            self.info.emit(
                "The engine hasn't seen a frame from this source yet, so it can't be cropped "
                "by dragging. Use the crop numbers."
            )
            kind = "resize"
        rect = g.item_rect(item, self.cfg)
        self.drag = Drag(
            kind,
            index,
            handle,
            self.mapToScene(event.position().toPoint()),
            rect,
            rect,
            crop_of(item),
            size,
        )
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        d = self.drag
        if d is None or self.cfg is None or self.scene_ is None:
            return super().mouseMoveEvent(event)
        p = self.mapToScene(event.position().toPoint())
        dx, dy = p.x() - d.start.x(), p.y() - d.start.y()
        if not d.moved and (dx * dx + dy * dy) ** 0.5 * self.scale_ < DRAG_START_PX:
            return
        d.moved = True
        mods = event.modifiers()
        snap = not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier))
        guides = g.NO_GUIDES
        if d.kind == "move":
            r = g.move_rect(d.start_rect, dx, dy)
            d.rect, guides = self._snap_move(r, d.index) if snap else (r, g.NO_GUIDES)
        elif d.kind == "resize":
            assert d.handle is not None
            keep = g.is_corner(d.handle) and not (mods & Qt.KeyboardModifier.ShiftModifier)
            r = g.resize_rect(d.start_rect, d.handle, dx, dy, keep_aspect=keep)
            if snap:
                lines, threshold = self._lines(d.index)
                d.rect, guides = g.snap_resize(r, d.handle, lines, threshold, keep)
            else:
                d.rect = r
        else:
            assert d.handle is not None and d.size is not None
            item = self.scene_["items"][d.index]
            d.crop, d.rect = g.crop_drag(item, d.start_rect, d.size, d.handle, dx, dy)
        self._move_box(d.index, d.rect)
        self._show_guides(guides)

    def _lines(self, index: int) -> tuple[g.SnapLines, float]:
        assert self.cfg is not None and self.scene_ is not None
        others = [
            g.item_rect(it, self.cfg)
            for j, it in enumerate(self.scene_["items"])
            if j != index and is_visible(it) and has_picture(it, self.cfg)
        ]
        return g.snap_lines(self.cfg["canvas"], others), SNAP_PX / self.scale_

    def _snap_move(self, r: g.Rect, index: int) -> tuple[g.Rect, g.Guides]:
        lines, threshold = self._lines(index)
        return g.snap_move(r, lines, threshold)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        d = self.drag
        if d is None or event.button() != Qt.MouseButton.LeftButton:
            return super().mouseReleaseEvent(event)
        self.drag = None
        self._show_guides(g.NO_GUIDES)
        if not d.moved or self.scene_ is None or d.index >= len(self.scene_["items"]):
            self._rebuild()
            return
        item = self.scene_["items"][d.index]
        patch: dict[str, Any] = {"transform": g.transform_for(d.rect, item.get("transform"))}
        if d.kind == "crop":
            patch["crop"] = d.crop
        self.committed.emit(d.index, patch)

    def cancel_drag(self) -> None:
        if self.drag is not None:
            self.drag = None
            self._show_guides(g.NO_GUIDES)
            self._rebuild()

    # ---- keys ----

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        K = Qt.Key
        if self.sel is None or self.cfg is None or self.scene_ is None:
            return super().keyPressEvent(event)
        if key in (K.Key_Delete, K.Key_Backspace):
            self.remove_wanted.emit()
            return
        if key == K.Key_Escape:
            self.flush_nudge()
            self.selected.emit(None)
            return
        direction = {
            K.Key_Left: "left",
            K.Key_Right: "right",
            K.Key_Up: "up",
            K.Key_Down: "down",
        }.get(K(key))
        if direction is None or self.sel >= len(self.scene_["items"]):
            return super().keyPressEvent(event)
        if self.scene_["items"][self.sel].get("locked"):
            return
        start = self.nudged.rect if self.nudged and self.nudged.index == self.sel else None
        if start is None:
            start = g.item_rect(self.scene_["items"][self.sel], self.cfg)
        step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        r = g.nudge(start, direction, step)
        assert r is not None
        self.nudged = Nudge(self.sel, r)
        self._nudge_timer.start(NUDGE_COMMIT_MS)
        self._move_box(self.sel, r)

    def flush_nudge(self) -> None:
        """Sends arrow-key moves as one edit."""
        n, self.nudged = self.nudged, None
        self._nudge_timer.stop()
        if n is None or self.scene_ is None or n.index >= len(self.scene_["items"]):
            return
        item = self.scene_["items"][n.index]
        self.committed.emit(n.index, {"transform": g.transform_for(n.rect, item.get("transform"))})
