"""Scene thumbnails (castwright/booth#62): a small still of any scene, on program or not.

The engine draws them on request (castwright/castwright#284, #291)::

    scene.still {scene, width?, format?, quality?}
    ← {scene, format, mime, width, height, image: <base64>, sources: [{id, shown}]}

It draws one still at a time, and a request that waits more than 10 s for its turn gets a 503.
So every view asks through the one :class:`StillQueue` its engine has, which keeps one request
in flight and takes a 503 as "try again shortly". Only the full API token gets stills: the
overlay token gets a 403, and then the queue stops asking.

A :class:`ThumbnailFeed` keeps one view's scenes fresh: after connecting, after ``scene.edited``
(once the edits settle) and every :data:`REFRESH_MS` while the view is showing. It never asks
every frame. Each source in a still is ``live`` (its latest frame), ``placeholder`` (its fallback)
or ``blank`` (nothing drawn). A scene whose sources aren't all live is asked again after
:data:`SETTLE_MS`, up to :data:`SETTLE_TRIES` times: a scene that was just imported has its
sources still starting.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import logging
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QByteArray, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap

from ..engine import Engine
from .base import color, current_theme

log = logging.getLogger(__name__)

#: How long the queue waits after a 503 (or no answer) before it asks again.
BUSY_MS = 5000
#: How long a feed waits to ask again for a scene whose sources aren't all live.
SETTLE_MS = 3000
#: How many times in a row it asks again before it waits for the next refresh.
SETTLE_TRIES = 5
#: How often a showing feed asks for all its scenes again.
REFRESH_MS = 15_000
#: How long a feed waits after ``scene.edited`` for the edits to settle (a drag sends many).
EDITED_MS = 1000

#: Why there are no stills: the token isn't the full one, or the engine is too old.
NEEDS_FULL_TOKEN = "token"
TOO_OLD = "old"


@dataclass(frozen=True)
class Still:
    scene: str
    image: QImage
    #: ``(source id, shown)`` for each source drawn.
    sources: tuple[tuple[str, str], ...]

    @property
    def not_live(self) -> list[tuple[str, str]]:
        return [(i, shown) for i, shown in self.sources if shown != "live"]

    @property
    def all_live(self) -> bool:
        return not self.not_live


def read_still(r: Any) -> Still | None:
    """A ``scene.still`` answer as a :class:`Still`; None when it holds no picture."""
    if not isinstance(r, dict) or not isinstance(r.get("image"), str):
        return None
    try:
        data = base64.b64decode(r["image"], validate=True)
    except (binascii.Error, ValueError):
        return None
    img = QImage.fromData(QByteArray(data))
    if img.isNull():
        return None
    sources = tuple(
        (str(s["id"]), str(s.get("shown") or "blank"))
        for s in r.get("sources") or []
        if isinstance(s, dict) and s.get("id")
    )
    return Still(str(r.get("scene") or ""), img, sources)


def not_live_text(still: Still | None, names: dict[str, str] | None = None) -> str:
    """``Not live: Pixy (placeholder), Clock (blank)``, or "" when every source is live."""
    if still is None or still.all_live:
        return ""
    names = names or {}
    return "Not live: " + ", ".join(f"{names.get(i, i)} ({shown})" for i, shown in still.not_live)


def badge_text(still: Still | None) -> str:
    n = len(still.not_live) if still is not None else 0
    return f"{n} not live" if n else ""


def thumb_pixmap(still: Still | None, width: int, height: int, dpr: float = 1.0) -> QPixmap:
    """The still in the theme's frame, fitted to ``width`` by ``height``, with a warning badge when
    its sources aren't all live. With no still yet, the empty frame keeps the tile's size."""
    pm = QPixmap(max(1, round(width * dpr)), max(1, round(height * dpr)))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    theme = current_theme()
    frame = QRectF(0.5, 0.5, width - 1, height - 1)
    path = QPainterPath()
    radius = float(theme.radius_control)
    path.addRoundedRect(frame, radius, radius)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setClipPath(path)
    p.fillRect(frame, color("bg"))
    if still is not None:
        img = still.image.scaled(
            round(width * dpr),
            round(height * dpr),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        w, h = img.width() / dpr, img.height() / dpr
        p.drawImage(QRectF((width - w) / 2, (height - h) / 2, w, h), img)
    p.setClipping(False)
    p.setPen(QPen(color("border"), 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    text = badge_text(still)
    if text:
        font = QFont(theme.font)
        font.setPixelSize(max(9, round(height / 8)))
        font.setBold(True)
        p.setFont(font)
        fm = p.fontMetrics()
        pad = 4
        bw, bh = fm.horizontalAdvance(text) + 2 * pad, fm.height() + 2
        badge = QRectF(pad, height - bh - pad, bw, bh)
        p.setPen(QPen(color("warning-border"), 1))
        soft = QColor(color("warning-soft"))
        soft.setAlpha(max(soft.alpha(), 230))
        p.setBrush(soft)
        p.drawRoundedRect(badge, bh / 2, bh / 2)
        p.setPen(color("warning"))
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return pm


class StillQueue(QObject):
    """An engine's stills, asked for one at a time. Every view shares it (:meth:`of`)."""

    #: A still came in: the scene, the width asked for, the :class:`Still`.
    got = Signal(str, int, object)
    #: The engine has no scene by this id.
    gone = Signal(str)
    #: :attr:`unavailable` changed.
    availability = Signal()

    def __init__(self, engine: Engine) -> None:
        super().__init__(engine)
        self.setObjectName("still-queue")
        self.engine = engine
        self.waiting: list[tuple[str, int]] = []
        self.in_flight: tuple[str, int] | None = None
        #: None, or why this engine gives no stills (:data:`NEEDS_FULL_TOKEN`, :data:`TOO_OLD`).
        self.unavailable: str | None = None
        self._pause = QTimer(self)
        self._pause.setSingleShot(True)
        self._pause.timeout.connect(self._next)
        engine.changed.connect(self._on_change)

    @classmethod
    def of(cls, engine: Engine) -> StillQueue:
        q = engine.findChild(cls, "still-queue")
        return q if q is not None else cls(engine)

    @property
    def paused(self) -> bool:
        return self._pause.isActive()

    def ask(self, scene: str, width: int) -> None:
        key = (scene, width)
        if self.unavailable or key == self.in_flight or key in self.waiting:
            return
        self.waiting.append(key)
        self._next()

    def drop(self, scenes: set[str], width: int) -> None:
        """Stop waiting for these scenes at ``width`` (the one in flight finishes)."""
        self.waiting = [k for k in self.waiting if not (k[1] == width and k[0] in scenes)]

    def _next(self) -> None:
        if self.in_flight is not None or self.paused or not self.waiting:
            return
        if not self.engine.is_open:
            return
        key = self.in_flight = self.waiting.pop(0)
        self.engine.call(
            "scene.still",
            {"scene": key[0], "width": key[1]},
            ok=lambda r: self._ok(key, r),
            err=lambda why: self._err(key, why),
        )

    def _ok(self, key: tuple[str, int], r: Any) -> None:
        if key != self.in_flight:
            return
        self.in_flight = None
        still = read_still(r)
        if still is not None:
            self.got.emit(key[0], key[1], still)
        self._next()

    def _err(self, key: tuple[str, int], why: str) -> None:
        if key != self.in_flight:
            return
        self.in_flight = None
        code = getattr(why, "code", None)
        if why in ("not connected", "disconnected") or not self.engine.is_open:
            # Asked again once the engine is back.
            self.waiting.insert(0, key)
        elif code == 503 or "busy" in why or why == "no answer from the engine":
            self.waiting.insert(0, key)
            self._pause.start(BUSY_MS)
        elif code == 403:
            self._give_up(NEEDS_FULL_TOKEN)
        elif "no method" in why or "unknown method" in why or "stills aren't available" in why:
            self._give_up(TOO_OLD)
        else:
            if code == 404 or why.startswith("no scene"):
                self.gone.emit(key[0])
            else:
                log.info("no still of %s: %s", key[0], why)
            self._next()

    def _give_up(self, why: str) -> None:
        self.waiting.clear()
        self._pause.stop()
        if self.unavailable != why:
            self.unavailable = why
            self.availability.emit()

    def _on_change(self, change: str) -> None:
        if change == "all":
            # A hello: maybe another engine, with a newer build or another token.
            if self.unavailable is not None:
                self.unavailable = None
                self.availability.emit()
            self._next()
        elif change == "phase" and not self.engine.is_open:
            self.in_flight = None
            self._pause.stop()


class ThumbnailFeed(QObject):
    """One view's scene stills at one width, kept fresh at a gentle pace."""

    #: A scene's still came, changed or went; "" for all of them (an engine or availability).
    updated = Signal(str)

    def __init__(self, width: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.width = width
        self.engine: Engine | None = None
        self.queue: StillQueue | None = None
        self.scenes: list[str] = []
        self.stills: dict[str, Still] = {}
        self.tries: dict[str, int] = {}
        self.showing = True
        self._settling: set[str] = set()
        self._refresh = QTimer(self)
        self._refresh.setInterval(REFRESH_MS)
        self._refresh.timeout.connect(self.refresh)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._ask_settling)
        self._edited = QTimer(self)
        self._edited.setSingleShot(True)
        self._edited.timeout.connect(self._after_edit)

    @property
    def available(self) -> bool:
        return self.queue is not None and self.queue.unavailable is None

    @property
    def unavailable(self) -> str | None:
        return self.queue.unavailable if self.queue is not None else None

    def set_engine(self, engine: Engine | None) -> None:
        if engine is self.engine:
            return
        if self.engine is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self.engine.changed.disconnect(self._on_change)
        if self.queue is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self.queue.got.disconnect(self._got)
                self.queue.gone.disconnect(self._gone)
                self.queue.availability.disconnect(self._availability)
                self.queue.drop(set(self.scenes), self.width)
        self.engine = engine
        self.queue = StillQueue.of(engine) if engine is not None else None
        self.stills.clear()
        self.tries.clear()
        self._settling.clear()
        if engine is not None and self.queue is not None:
            engine.changed.connect(self._on_change)
            self.queue.got.connect(self._got)
            self.queue.gone.connect(self._gone)
            self.queue.availability.connect(self._availability)
        self._run()
        self.refresh()
        self.updated.emit("")

    def set_scenes(self, scenes: list[str]) -> None:
        if scenes == self.scenes:
            return
        old = set(self.scenes) - set(scenes)
        new = [s for s in scenes if s not in self.scenes]
        self.scenes = list(scenes)
        for s in old:
            self.stills.pop(s, None)
            self.tries.pop(s, None)
            self._settling.discard(s)
        if self.queue is not None and old:
            self.queue.drop(old, self.width)
        for s in new:
            self._ask(s)
        self._run()

    def show(self) -> None:
        """The view is showing: refresh now and every :data:`REFRESH_MS`."""
        if not self.showing:
            self.showing = True
            self.refresh()
        self._run()

    def hide(self) -> None:
        """The view is hidden: stop asking until it shows again."""
        self.showing = False
        self._run()
        self._settle.stop()
        self._edited.stop()
        if self.queue is not None:
            self.queue.drop(set(self.scenes), self.width)

    def stop(self) -> None:
        self.hide()
        self.set_engine(None)

    def refresh(self) -> None:
        for s in self.scenes:
            self._ask(s)

    def _ask(self, scene: str) -> None:
        e = self.engine
        if self.showing and self.queue is not None and e is not None and e.is_open:
            self.queue.ask(scene, self.width)

    def _run(self) -> None:
        want = self.showing and self.engine is not None and bool(self.scenes)
        if want and not self._refresh.isActive():
            self._refresh.start()
        elif not want:
            self._refresh.stop()

    def _on_change(self, change: str) -> None:
        if self.sender() is not self.engine:
            return
        if change == "all":
            self.tries.clear()
            self.refresh()
        elif change in ("edited", "imported"):
            self._edited.start(EDITED_MS)

    def _after_edit(self) -> None:
        self.tries.clear()
        self.refresh()

    def _got(self, scene: str, width: int, still: Still) -> None:
        if width != self.width or scene not in self.scenes:
            return
        self.stills[scene] = still
        if still.all_live:
            self.tries.pop(scene, None)
        elif self.tries.get(scene, 0) < SETTLE_TRIES:
            self.tries[scene] = self.tries.get(scene, 0) + 1
            self._settling.add(scene)
            if self.showing and not self._settle.isActive():
                self._settle.start(SETTLE_MS)
        self.updated.emit(scene)

    def _ask_settling(self) -> None:
        scenes, self._settling = self._settling, set()
        for s in self.scenes:
            if s in scenes:
                self._ask(s)

    def _gone(self, scene: str) -> None:
        if self.stills.pop(scene, None) is not None:
            self.updated.emit(scene)

    def _availability(self) -> None:
        if not self.available:
            self.stills.clear()
        else:
            self.refresh()
        self.updated.emit("")
