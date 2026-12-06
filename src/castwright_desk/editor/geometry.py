"""The scene editor's geometry, all in canvas pixels: where an item sits, moving and resizing
its box, snapping to the canvas and to other items, and cropping by dragging an edge.

Pure functions, so the canvas only turns pointer positions into calls here. Mirrors the Tauri
desk's ``editor/geometry.ts`` number for number, so both desks place things the same way.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

from .model import Config, Item, crop_of, rotation_of


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h


Size = tuple[int, int]

#: Resize handles, by the edges they move.
HANDLES = ("nw", "n", "ne", "e", "se", "s", "sw", "w")

#: The smallest box the editor will make, in canvas pixels.
MIN_SIZE = 8


def js_round(v: float) -> float:
    """JavaScript's ``Math.round``: halves go up, not to even."""
    return math.floor(v + 0.5)


def moves_left(h: str) -> bool:
    return "w" in h


def moves_right(h: str) -> bool:
    return "e" in h


def moves_top(h: str) -> bool:
    return "n" in h


def moves_bottom(h: str) -> bool:
    return "s" in h


def is_corner(h: str) -> bool:
    return len(h) == 2


# ---- where things are ----


def source_size(item: Item, cfg: Config) -> Size | None:
    """A source's frame size: measured on the running engine, else what its settings say. A
    nested scene is the canvas size. None when nothing says."""
    canvas = cfg["canvas"]
    if item.get("scene"):
        return (canvas["width"], canvas["height"])
    sid = item.get("source")
    if not sid:
        return None
    measured = (cfg.get("sizes") or {}).get(sid)
    if measured:
        return (int(measured[0]), int(measured[1]))
    for s in cfg.get("sources", []):
        if s.get("id") == sid:
            w, h = s.get("width"), s.get("height")
            if isinstance(w, int | float) and isinstance(h, int | float):
                return (int(w), int(h))
    return None


def visible_size(size: Size, crop: dict[str, int], rotation: int) -> Size:
    """The part of the source that's drawn, after the crop and the rotation."""
    w = max(1, size[0] - crop.get("left", 0) - crop.get("right", 0))
    h = max(1, size[1] - crop.get("top", 0) - crop.get("bottom", 0))
    return (h, w) if rotation in (90, 270) else (w, h)


def item_rect(item: Item, cfg: Config) -> Rect:
    """The item's box on the canvas. Without a transform the engine draws it at its own size
    from the top-left; an item of unknown size is shown filling the canvas."""
    t = item.get("transform")
    if t:
        return Rect(t["x"], t["y"], t["width"], t["height"])
    size = source_size(item, cfg)
    if not size:
        return Rect(0, 0, cfg["canvas"]["width"], cfg["canvas"]["height"])
    w, h = visible_size(size, crop_of(item), rotation_of(item))
    return Rect(0, 0, w, h)


def anchor_fractions(a: str) -> tuple[float, float]:
    fx = 0.0 if a.endswith("left") else 1.0 if a.endswith("right") else 0.5
    fy = 0.0 if a.startswith("top") else 1.0 if a.startswith("bottom") else 0.5
    return fx, fy


def picture_rect(box: Rect, t: dict[str, Any] | None, aspect: float | None) -> Rect:
    """Where the picture lands inside its box: the whole box when stretched, else scaled to
    fit and pinned at the anchor. ``aspect`` is the visible picture's width / height."""
    if not t or (t.get("fit") or "stretch") == "stretch" or not aspect or aspect <= 0:
        return box
    scale = min(box.w / aspect, box.h)
    w, h = scale * aspect, scale
    fx, fy = anchor_fractions(t.get("anchor") or "center")
    return Rect(box.x + (box.w - w) * fx, box.y + (box.h - h) * fy, w, h)


# ---- move and resize ----


def move_rect(r: Rect, dx: float, dy: float) -> Rect:
    return replace(r, x=r.x + dx, y=r.y + dy)


def _place(r: Rect, handle: str, w: float, h: float, from_center: bool) -> Rect:
    """A box w wide and h high that keeps ``r``'s fixed edges (or centre) for ``handle``."""
    if from_center:
        return Rect(r.x + (r.w - w) / 2, r.y + (r.h - h) / 2, w, h)
    if moves_left(handle):
        x = r.right - w
    elif moves_right(handle):
        x = r.x
    else:
        x = r.x + (r.w - w) / 2
    if moves_top(handle):
        y = r.bottom - h
    elif moves_bottom(handle):
        y = r.y
    else:
        y = r.y + (r.h - h) / 2
    return Rect(x, y, w, h)


def resize_rect(
    r: Rect,
    handle: str,
    dx: float,
    dy: float,
    keep_aspect: bool = False,
    from_center: bool = False,
) -> Rect:
    """``r`` resized by dragging ``handle`` by (dx, dy). The opposite edge stays put (the
    centre does with ``from_center``), and the box never shrinks below :data:`MIN_SIZE` or
    flips. ``keep_aspect`` keeps the width/height ratio on corner handles."""
    k = 2 if from_center else 1
    w, h = r.w, r.h
    if moves_right(handle):
        w += dx * k
    if moves_left(handle):
        w -= dx * k
    if moves_bottom(handle):
        h += dy * k
    if moves_top(handle):
        h -= dy * k
    w = max(MIN_SIZE, w)
    h = max(MIN_SIZE, h)
    if keep_aspect and is_corner(handle) and r.w > 0 and r.h > 0:
        aspect = r.w / r.h
        # Follow whichever side the pointer moved further, relative to the box.
        if abs(w / r.w - 1) >= abs(h / r.h - 1):
            h = w / aspect
        else:
            w = h * aspect
        if w < MIN_SIZE:
            w = MIN_SIZE
            h = w / aspect
        if h < MIN_SIZE:
            h = MIN_SIZE
            w = h * aspect
    return _place(r, handle, w, h, from_center)


# ---- snapping ----


@dataclass(frozen=True)
class SnapLines:
    """Lines things snap to: x positions of vertical lines, y positions of horizontal ones."""

    xs: tuple[float, ...]
    ys: tuple[float, ...]


@dataclass(frozen=True)
class Guides:
    """The lines a snap lined up with, to draw while dragging."""

    x: float | None = None
    y: float | None = None


NO_GUIDES = Guides()


def snap_lines(canvas: dict[str, Any], others: list[Rect]) -> SnapLines:
    """The canvas's edges and centre lines, and each other box's edges and centre."""
    xs = [0.0, canvas["width"] / 2, float(canvas["width"])]
    ys = [0.0, canvas["height"] / 2, float(canvas["height"])]
    for o in others:
        xs += [o.x, o.x + o.w / 2, o.right]
        ys += [o.y, o.y + o.h / 2, o.bottom]
    return SnapLines(tuple(xs), tuple(ys))


def _nearest(
    points: list[float], lines: tuple[float, ...], threshold: float
) -> tuple[float, float] | None:
    """The shift that lines one of ``points`` up with the nearest of ``lines`` within
    ``threshold``, and the line it hit."""
    best: tuple[float, float] | None = None
    for p in points:
        for line in lines:
            d = line - p
            if abs(d) <= threshold and (best is None or abs(d) < abs(best[0])):
                best = (d, line)
    return best


def snap_move(r: Rect, lines: SnapLines, threshold: float) -> tuple[Rect, Guides]:
    """A moved box pulled onto the nearest line: its left, centre or right edge in x, and its
    top, middle or bottom in y, each axis on its own."""
    sx = _nearest([r.x, r.x + r.w / 2, r.right], lines.xs, threshold)
    sy = _nearest([r.y, r.y + r.h / 2, r.bottom], lines.ys, threshold)
    rect = replace(r, x=r.x + (sx[0] if sx else 0), y=r.y + (sy[0] if sy else 0))
    return rect, Guides(sx[1] if sx else None, sy[1] if sy else None)


def snap_resize(
    r: Rect, handle: str, lines: SnapLines, threshold: float, keep_aspect: bool = False
) -> tuple[Rect, Guides]:
    """A resized box with the edges ``handle`` moves pulled onto the nearest line. With
    ``keep_aspect`` on a corner, the side that snapped wins and the other follows the ratio."""
    sx = (
        _nearest([r.x], lines.xs, threshold)
        if moves_left(handle)
        else _nearest([r.right], lines.xs, threshold)
        if moves_right(handle)
        else None
    )
    sy = (
        _nearest([r.y], lines.ys, threshold)
        if moves_top(handle)
        else _nearest([r.bottom], lines.ys, threshold)
        if moves_bottom(handle)
        else None
    )
    x, y, w, h = r.x, r.y, r.w, r.h
    if sx and moves_left(handle):
        x += sx[0]
        w -= sx[0]
    if sx and moves_right(handle):
        w += sx[0]
    if sy and moves_top(handle):
        y += sy[0]
        h -= sy[0]
    if sy and moves_bottom(handle):
        h += sy[0]
    gx, gy = (sx[1] if sx else None), (sy[1] if sy else None)
    if keep_aspect and is_corner(handle) and (sx or sy) and w >= MIN_SIZE and h >= MIN_SIZE:
        aspect = r.w / r.h
        x_wins = bool(sx) and (not sy or abs(sx[0]) <= abs(sy[0]))
        if x_wins:
            h = w / aspect
            gy = None
        else:
            w = h * aspect
            gx = None
        return _place(r, handle, w, h, False), Guides(gx, gy)
    if w < MIN_SIZE or h < MIN_SIZE:
        return r, NO_GUIDES
    return Rect(x, y, w, h), Guides(gx, gy)


# ---- crop ----

SIDES = ("top", "right", "bottom", "left")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


def source_side(box_side: str, rotation: int) -> str:
    """Which side of the source shows on ``box_side`` of the box after a clockwise
    ``rotation``. A quarter turn clockwise brings the source's left edge to the top."""
    turns = (rotation // 90) % 4
    return SIDES[(SIDES.index(box_side) - turns) % 4]


def crop_drag(
    item: Item, box: Rect, size: Size, handle: str, dx: float, dy: float
) -> tuple[dict[str, int], Rect]:
    """Dragging ``handle`` with crop on: the dragged edges trim (or give back) source pixels
    and the box edge follows, so the rest of the picture stays where it is on the canvas. A
    contained picture keeps its box and refits. Crop is whole source pixels, never negative,
    and always leaves at least one pixel."""
    rot = rotation_of(item)
    crop = crop_of(item)
    vw, vh = visible_size(size, crop, rot)
    contain = ((item.get("transform") or {}).get("fit") or "stretch") == "contain"
    fit_scale = min(box.w / vw, box.h / vh)
    sx = fit_scale if contain else box.w / vw
    sy = fit_scale if contain else box.h / vh
    nxt = dict(crop)
    x, y, w, h = box.x, box.y, box.w, box.h
    # Box sides the drag moves, with how far inward (canvas pixels) each moved.
    moves: list[tuple[str, float, float]] = []
    if moves_left(handle):
        moves.append(("left", dx, sx))
    if moves_right(handle):
        moves.append(("right", -dx, sx))
    if moves_top(handle):
        moves.append(("top", dy, sy))
    if moves_bottom(handle):
        moves.append(("bottom", -dy, sy))
    for side, inward, scale in moves:
        s = source_side(side, rot)
        total = size[0] if s in ("left", "right") else size[1]
        most = total - nxt[OPPOSITE[s]] - 1
        want = int(js_round(crop[s] + inward / scale))
        nxt[s] = min(most, max(0, want))
        if contain:
            continue
        moved = (nxt[s] - crop[s]) * scale
        if side == "left":
            x += moved
            w -= moved
        elif side == "right":
            w -= moved
        elif side == "top":
            y += moved
            h -= moved
        else:
            h -= moved
    return nxt, Rect(x, y, w, h)


# ---- tidy numbers ----


def tidy(v: float) -> float:
    """Canvas coordinates as the editor stores them: to a hundredth of a pixel. Whole
    numbers come out as ints, so the config reads ``x = 100``, not ``100.0``."""
    t = js_round(v * 100) / 100
    return int(t) if t == int(t) else t


def transform_for(r: Rect, old: dict[str, Any] | None) -> dict[str, Any]:
    """A transform for ``r``, keeping the item's fit and anchor."""
    t: dict[str, Any] = {"x": tidy(r.x), "y": tidy(r.y), "width": tidy(r.w), "height": tidy(r.h)}
    if old and old.get("fit") and old["fit"] != "stretch":
        t["fit"] = old["fit"]
    if old and old.get("anchor") and old["anchor"] != "center":
        t["anchor"] = old["anchor"]
    return t


def fit_to_canvas(canvas: dict[str, Any], aspect: float | None) -> Rect:
    """The whole canvas, or the biggest box of the picture's shape centred on it."""
    cw, ch = canvas["width"], canvas["height"]
    if not aspect or aspect <= 0:
        return Rect(0, 0, cw, ch)
    w = min(cw, ch * aspect)
    h = w / aspect
    return Rect((cw - w) / 2, (ch - h) / 2, w, h)


#: Arrow keys as (dx, dy) directions.
NUDGES = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}


def nudge(r: Rect, direction: str, step: float) -> Rect | None:
    """``r`` moved ``step`` pixels by an arrow key; None for anything else."""
    d = NUDGES.get(direction)
    return move_rect(r, d[0] * step, d[1] * step) if d else None
