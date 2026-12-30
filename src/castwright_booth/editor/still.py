"""The picture behind the editor's boxes: what the scene looks like, as viewers would see it.

For the scene on program, the engine's ``GET /preview`` (:class:`PreviewStill`): an MJPEG stream
(``multipart/x-mixed-replace``, boundary ``cwframe``, each part with a ``Content-Length``). The
editor only needs something to line boxes up against, so it asks for a low rate and keeps the
newest frame. This is the remote-friendly path; the live program panel (castwright/booth#3) has
its own.

For any other scene, the engine's ``scene.still`` (:class:`SceneStillFeed`, castwright/booth#188):
the scene drawn apart from the program, about once a second, through the same one-at-a-time
queue as the scene list's thumbnails. A still is at most 640 pixels wide, and it never starts a
source: one that isn't running shows its fallback or nothing (see :mod:`..panels.stills`).
"""

from __future__ import annotations

import contextlib
import re

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from ..engine import Engine
from ..panels.stills import Still, StillQueue

STILL_FPS = 2
#: How long a scene's still waits after the last one came before it asks again.
SCENE_STILL_MS = 1000
#: The widest still the engine draws.
SCENE_STILL_MAX = 640
RETRY_MS = 3000
_LENGTH = re.compile(rb"content-length:\s*(\d+)", re.IGNORECASE)


def take_frames(buf: bytes) -> tuple[list[bytes], bytes]:
    """The whole JPEG parts at the start of ``buf``, and what's left over."""
    frames: list[bytes] = []
    while True:
        head_end = buf.find(b"\r\n\r\n")
        if head_end < 0:
            return frames, buf
        m = _LENGTH.search(buf[:head_end])
        if m is None:
            # Not a part head we know: drop up to the next boundary and try again.
            nxt = buf.find(b"--cwframe", 1)
            if nxt < 0:
                return frames, b""
            buf = buf[nxt:]
            continue
        start = head_end + 4
        end = start + int(m.group(1))
        if len(buf) < end:
            return frames, buf
        frames.append(buf[start:end])
        buf = buf[end:]


class PreviewStill(QObject):
    """Streams ``/preview`` while wanted and says each new frame."""

    frame = Signal(QImage)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._net = QNetworkAccessManager(self)
        self._reply: QNetworkReply | None = None
        self._buf = b""
        self._engine: Engine | None = None
        self._width = 0
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._open)

    @property
    def running(self) -> bool:
        return self._reply is not None

    def want(self, engine: Engine | None, width: int) -> None:
        """Streams from ``engine`` at about ``width`` pixels across; None stops."""
        width = max(64, min(1920, round(width / 128) * 128)) if width else 0
        if engine is self._engine and width == self._width and (self.running or not engine):
            return
        self.stop()
        self._engine, self._width = engine, width
        if engine is not None and width:
            self._open()

    def stop(self) -> None:
        self._retry.stop()
        self._engine = None
        reply, self._reply = self._reply, None
        if reply is not None:
            reply.abort()
            reply.deleteLater()
        self._buf = b""

    def _open(self) -> None:
        e = self._engine
        if e is None or not e.is_open:
            return
        req = QNetworkRequest(
            QUrl(e.conn.http_url(f"/preview?fps={STILL_FPS}&width={self._width}&quality=70"))
        )
        req.setRawHeader(b"Authorization", f"Bearer {e.conn.token}".encode())
        reply = self._net.get(req)
        self._reply = reply
        self._buf = b""
        reply.readyRead.connect(lambda: self._read(reply))
        reply.finished.connect(lambda: self._finished(reply))

    def _read(self, reply: QNetworkReply) -> None:
        if reply is not self._reply:
            return
        frames, self._buf = take_frames(self._buf + bytes(reply.readAll().data()))
        if frames:
            img = QImage.fromData(frames[-1], "JPEG")
            if not img.isNull():
                self.frame.emit(img)

    def _finished(self, reply: QNetworkReply) -> None:
        if reply is not self._reply:
            return
        self._reply = None
        reply.deleteLater()
        if self._engine is not None:
            self._retry.start(RETRY_MS)


class SceneStillFeed(QObject):
    """Asks for one scene's still, again and again, while wanted, and says each new one."""

    #: The scene's newest still.
    frame = Signal(object)
    #: :attr:`unavailable` changed.
    availability = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine: Engine | None = None
        self._queue: StillQueue | None = None
        self._scene: str | None = None
        self._width = 0
        self._again = QTimer(self)
        self._again.setSingleShot(True)
        self._again.timeout.connect(self._ask)

    @property
    def scene(self) -> str | None:
        return self._scene

    @property
    def unavailable(self) -> str | None:
        """Why there are no stills (see :class:`StillQueue`), or None."""
        return self._queue.unavailable if self._queue is not None else None

    def want(self, engine: Engine | None, scene: str | None, width: int) -> None:
        """Stills of ``scene`` from ``engine``, about ``width`` pixels across; None stops."""
        width = max(64, min(SCENE_STILL_MAX, round(width / 64) * 64)) if width else 0
        if not (engine and scene and width):
            engine, scene, width = None, None, 0
        if (engine, scene, width) == (self._engine, self._scene, self._width):
            return
        self.stop()
        if engine is None:
            return
        self._engine, self._scene, self._width = engine, scene, width
        self._queue = StillQueue.of(engine)
        self._queue.got.connect(self._got)
        self._queue.availability.connect(self._availability)
        engine.changed.connect(self._changed)
        self._ask()

    def stop(self) -> None:
        self._again.stop()
        if self._queue is not None:
            for sig, slot in (
                (self._queue.got, self._got),
                (self._queue.availability, self._availability),
            ):
                with contextlib.suppress(RuntimeError, TypeError):
                    sig.disconnect(slot)
            if self._scene is not None:
                self._queue.drop({self._scene}, self._width)
        if self._engine is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self._engine.changed.disconnect(self._changed)
        self._engine, self._queue, self._scene, self._width = None, None, None, 0

    def _ask(self) -> None:
        e, q = self._engine, self._queue
        if e is None or q is None or self._scene is None or not e.is_open:
            return
        q.ask(self._scene, self._width)

    def _availability(self) -> None:
        self.availability.emit()
        self._ask()

    def _got(self, scene: str, width: int, still: Still) -> None:
        if scene != self._scene or width != self._width:
            return
        self.frame.emit(still)
        self._again.start(SCENE_STILL_MS)

    def _changed(self, change: str) -> None:
        # Back from a drop: start asking again. An edit shows at the next still anyway.
        if change == "all":
            self._again.stop()
            self._ask()
