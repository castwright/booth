"""A stand-in for the engine's scene stills (castwright/castwright#284, #291), for the booth's
tests.

It answers ``scene.still`` the way ``castwright-api``'s ``scene_still`` does: a base64 JPEG of
the width asked for (capped at 640) with each source's ``shown``, one still at a time, a 503
when told to be busy, a 403 for the overlay token and a 404 for a scene it doesn't know. It
answers a few milliseconds later, like a real engine drawing, and keeps a record of what was
asked, when, and the most it was ever drawing at once.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QTimer
from PySide6.QtGui import QColor, QImage

MAX_WIDTH = 640
#: Answer(result, error): error is ``{"code", "message"}``.
Answer = Callable[[Any, dict[str, Any] | None], None]


def jpeg(width: int, height: int, rgb: str) -> bytes:
    img = QImage(width, height, QImage.Format.Format_RGB32)
    img.fill(QColor(rgb))
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPEG", 80)
    buf.close()
    return bytes(data.data())


class FakeStills:
    def __init__(self, parent: QObject, scenes: dict[str, list[str]] | None = None) -> None:
        self.parent = parent
        #: Scene id → its source ids.
        self.scenes: dict[str, list[str]] = dict(scenes or {})
        #: Scene id → how many more stills show its sources starting (placeholder, then blank).
        self.starting: dict[str, int] = {}
        #: Sources that never come up (an unplugged camera): always ``placeholder``.
        self.down: set[str] = set()
        #: Answer this many of the next requests with a 503.
        self.busy = 0
        #: Answer every request with this error (``{"code": 403, "message": …}``).
        self.refuse: dict[str, Any] | None = None
        self.delay_ms = 5
        self.drawing = 0
        self.most = 0
        #: ``(scene, width, time.monotonic())`` for each request, answered or not.
        self.asked: list[tuple[str, int, float]] = []

    def start(self, scene: str, stills: int = 2) -> None:
        """``scene`` was just imported: its next ``stills`` stills show its sources starting."""
        self.starting[scene] = stills

    def asked_for(self, scene: str | None = None) -> list[str]:
        return [s for s, _w, _t in self.asked if scene is None or s == scene]

    def answer(self, params: dict[str, Any], reply: Answer) -> None:
        scene = str(params.get("scene", ""))
        width = min(int(params.get("width") or 320), MAX_WIDTH)
        self.asked.append((scene, width, time.monotonic()))
        if self.refuse is not None:
            reply(None, self.refuse)
            return
        if self.busy > 0:
            self.busy -= 1
            reply(None, {"code": 503, "message": "busy drawing other stills: try again shortly"})
            return
        if scene not in self.scenes:
            reply(None, {"code": 404, "message": f"no scene `{scene}`"})
            return
        self.drawing += 1
        self.most = max(self.most, self.drawing)
        QTimer.singleShot(self.delay_ms, self.parent, lambda: self._drawn(scene, width, reply))

    def _drawn(self, scene: str, width: int, reply: Answer) -> None:
        self.drawing -= 1
        height = width * 9 // 16
        left = self.starting.get(scene, 0)
        if left:
            self.starting[scene] = left - 1
        sources = []
        for i, sid in enumerate(self.scenes.get(scene, [])):
            if sid in self.down:
                shown = "placeholder"
            elif left:
                shown = "placeholder" if i % 2 == 0 else "blank"
            else:
                shown = "live"
            sources.append({"id": sid, "shown": shown})
        reply(
            {
                "scene": scene,
                "format": "jpeg",
                "mime": "image/jpeg",
                "width": width,
                "height": height,
                "image": base64.b64encode(jpeg(width, height, "#3366cc")).decode(),
                "sources": sources,
            },
            None,
        )
