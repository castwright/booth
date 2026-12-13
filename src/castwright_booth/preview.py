"""The program preview panel (castwright/booth#3).

On the engine's own machine the booth leases the program over shared memory
(``POST /program/shm``) and reads raw BGRA frames from the file the engine names (see
:mod:`.shm`). Anywhere else, or when the engine refuses the lease with a 403, it plays the
MJPEG ``GET /preview`` stream instead (see :mod:`.mjpeg`).

Frames go to the GPU through Qt Multimedia's ``VideoOutput`` in a small QML scene: Python
reads the header and asks Qt to copy one slot into a ``QImage`` (a C++ memcpy), and Qt uploads
it into a texture it reuses. Python never touches a pixel. The same scene draws the
LIVE/PROGRAM badge and the "no picture" note over the picture.

The feed stops while the panel can't be seen: its dock closed or tabbed away, or the window
minimised or not exposed. A hidden preview costs the engine nothing.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import shiboken6
from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QWindow
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QVBoxLayout, QWidget

from .mjpeg import MjpegParser, boundary_of
from .shm import ShmError, ShmReader

_log = logging.getLogger(__name__)

#: Frame rate asked of the shared-memory feed. The engine caps it at the canvas's.
SHM_FPS = 30
#: Frame rate of the MJPEG fallback, the Tauri desk's.
MJPEG_FPS = 10
MJPEG_QUALITY = 70
#: The lease is 10 s; renew well inside it.
RENEW_MS = 2500
#: How long the file may take to appear after the lease reply.
OPEN_WITHIN_MS = 1000
OPEN_RETRY_MS = 50
#: How often the heartbeat and the file are checked while playing.
LIVENESS_MS = 500
#: After a failure (no program, engine away, stale file), before asking again.
RETRY_MS = 3000
#: A size change settles this long before the feed is asked for the new size.
RESIZE_SETTLE_MS = 250

# What the feed is doing, for the note.
OFF = "off"
WAITING = "waiting"
PLAYING = "playing"
NO_PICTURE = "no-picture"


def preview_width(px: float, dpr: float) -> int:
    """The width to ask for: the panel's in device pixels, in steps of 160 so a drag doesn't
    re-lease on every pixel, from 320 up to 1280. The Tauri desk's ``previewWidth``."""
    device = round(px * (dpr or 1))
    return min(1280, max(320, -(-device // 160) * 160))


def is_local(url: str) -> bool:
    """Whether ``url`` is an engine on this machine (a loopback address)."""
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def bgra_image(slot: memoryview, width: int, height: int) -> QImage:
    """A copy of one BGRA slot, made by Qt. BGRA in memory is ``Format_RGB32`` on a
    little-endian machine; the engine's frames are opaque."""
    return QImage(slot, width, height, width * 4, QImage.Format.Format_RGB32).copy()


class ProgramFeed(QObject):
    """Program frames from one engine: shared memory when it's local, MJPEG otherwise.

    ``frame`` carries each new picture, ``state_changed`` one of ``off``, ``waiting``,
    ``playing`` or ``no-picture``. ``mode`` is ``shm`` or ``mjpeg`` while it runs.
    """

    frame = Signal(QImage)
    state_changed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.url = ""
        self.token = ""
        self.width = 640
        self.state = OFF
        self.mode: str | None = None
        self.running = False
        self.lease: dict[str, Any] | None = None
        self.reader: ShmReader | None = None
        self.frames = 0
        #: Bumped on every stop, so replies to old requests are ignored.
        self._gen = 0
        self._forbidden = False
        self._releasing = 0
        self._waiting_release = False
        self._net = QNetworkAccessManager(self)
        self._stream: QNetworkReply | None = None
        self._parser: MjpegParser | None = None
        self._poll = self._timer(False, self._read_shm)
        self._poll.setTimerType(Qt.TimerType.PreciseTimer)
        self._renew = self._timer(False, self._ask_lease)
        self._liveness = self._timer(False, self._check_alive)
        self._retry = self._timer(True, self._begin)
        self._open_timer = self._timer(True, self._try_open)
        self._open_left = 0

    def _timer(self, single: bool, slot: Any) -> QTimer:
        t = QTimer(self)
        t.setSingleShot(single)
        t.timeout.connect(slot)
        return t

    # ---- control ----

    def set_engine(self, url: str, token: str) -> None:
        if (url, token) == (self.url, self.token):
            return
        was = self.running
        self.stop()
        self.url, self.token = url, token
        self._forbidden = False
        if was:
            self.start()

    def set_width(self, width: int) -> None:
        if width == self.width:
            return
        self.width = width
        if not self.running:
            return
        if self.mode == "shm":
            # A lease for another size replaces the old one (and the file, under a new path).
            self._ask_lease()
        elif self.mode == "mjpeg":
            self._end_stream()
            self._play_mjpeg()

    def start(self) -> None:
        if self.running or not self.url:
            return
        self.running = True
        self._begin()

    def stop(self) -> None:
        """Stops reading and gives the lease back."""
        if not self.running:
            return
        self.running = False
        self._gen += 1
        for t in (self._poll, self._renew, self._liveness, self._retry, self._open_timer):
            t.stop()
        self._close_reader()
        if self.lease is not None:
            self.lease = None
            self._releasing += 1
            self._request("DELETE", "/program/shm", None, self._released, stale_ok=True)
        self._end_stream()
        self.mode = None
        self._set_state(OFF)

    def _released(self, _status: int, _value: Any) -> None:
        self._releasing -= 1
        if self._releasing == 0 and self.running and self._waiting_release:
            self._waiting_release = False
            self._begin()

    def _end_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.abort()
            stream.deleteLater()

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.state_changed.emit(state)

    def _fail(self, why: str) -> None:
        """No picture for now: tidy up and ask again in a while."""
        _log.info("preview: %s", why)
        self._poll.stop()
        self._renew.stop()
        self._liveness.stop()
        self._open_timer.stop()
        self._close_reader()
        self._set_state(NO_PICTURE)
        if self.running and not self._retry.isActive():
            self._retry.start(RETRY_MS)

    def _begin(self) -> None:
        if not self.running:
            return
        if self.state != NO_PICTURE:
            self._set_state(WAITING)
        if self._releasing:
            # A release is on its way; a lease sent now could arrive before it and be undone.
            self._waiting_release = True
            return
        if is_local(self.url) and not self._forbidden:
            self.mode = "shm"
            self._ask_lease()
            self._renew.start(RENEW_MS)
        else:
            self.mode = "mjpeg"
            self._play_mjpeg()

    # ---- HTTP ----

    def _request(
        self,
        verb: str,
        path: str,
        body: Any,
        done: Any,
        stale_ok: bool = False,
    ) -> None:
        """One call to the engine; ``done(status, json)`` gets the HTTP status (0 when nothing
        answered). Replies to a feed that has stopped since are dropped."""
        req = QNetworkRequest(QUrl(self.url + path))
        req.setRawHeader(b"Authorization", f"Bearer {self.token}".encode())
        req.setTransferTimeout(5000)
        data = QByteArray()
        if body is not None:
            req.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            data = QByteArray(json.dumps(body).encode())
        reply = self._net.sendCustomRequest(req, verb.encode(), data)
        gen = self._gen

        def finished() -> None:
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
            raw = bytes(reply.readAll().data())
            reply.deleteLater()
            if gen != self._gen and not stale_ok:
                return
            try:
                value = json.loads(raw) if raw else None
            except ValueError:
                value = None
            done(int(status), value)

        reply.finished.connect(finished)

    # ---- shared memory ----

    def _ask_lease(self) -> None:
        self._request("POST", "/program/shm", {"width": self.width, "fps": SHM_FPS}, self._leased)

    def _leased(self, status: int, value: Any) -> None:
        if not self.running or self.mode != "shm":
            return
        if status == 403:
            # Not on the engine's machine after all (a proxy, a port forward): use MJPEG.
            self._forbidden = True
            self._renew.stop()
            self.mode = "mjpeg"
            self._play_mjpeg()
            return
        if status != 200 or not isinstance(value, dict) or not value.get("path"):
            self.lease = None
            self._fail(f"no lease (HTTP {status})")
            return
        self.lease = value
        if self.reader is not None and self.reader.path == value["path"]:
            return  # a renewal
        self._close_reader()
        self.reader = ShmReader(str(value["path"]))
        self._open_left = OPEN_WITHIN_MS // OPEN_RETRY_MS
        self._try_open()

    def _try_open(self) -> None:
        r = self.reader
        if r is None or not self.running:
            return
        try:
            r.open()
        except ShmError as e:
            self._open_left -= 1
            if self._open_left > 0:
                self._open_timer.start(OPEN_RETRY_MS)
            else:
                self._fail(str(e))
            return
        fps = float((self.lease or {}).get("fps") or SHM_FPS)
        # Twice the frame rate, so a frame waits half a period at most to be seen.
        self._poll.start(max(5, int(500 / max(fps, 0.5))))
        self._liveness.start(LIVENESS_MS)

    def _read_shm(self) -> None:
        r = self.reader
        if r is None:
            return
        img = r.read(bgra_image)
        if img is not None:
            self._show(img)

    def _check_alive(self) -> None:
        r = self.reader
        if r is None or not r.stale():
            return
        # The engine stopped, restarted, or let the lease go: ask for a new one.
        self.lease = None
        self._fail("the frame file went stale")

    def _close_reader(self) -> None:
        r, self.reader = self.reader, None
        if r is not None:
            r.close()

    # ---- MJPEG ----

    def _play_mjpeg(self) -> None:
        query = urlencode({"fps": MJPEG_FPS, "width": self.width, "quality": MJPEG_QUALITY})
        req = QNetworkRequest(QUrl(f"{self.url}/preview?{query}"))
        req.setRawHeader(b"Authorization", f"Bearer {self.token}".encode())
        reply = self._net.get(req)
        self._stream = reply
        self._parser = None
        reply.readyRead.connect(lambda: self._mjpeg_data(reply))
        reply.finished.connect(lambda: self._mjpeg_ended(reply))

    def _mjpeg_data(self, reply: QNetworkReply) -> None:
        if reply is not self._stream:
            return
        if self._parser is None:
            ctype = reply.header(QNetworkRequest.KnownHeaders.ContentTypeHeader)
            self._parser = MjpegParser(boundary_of(str(ctype or "")))
        jpegs = self._parser.feed(bytes(reply.readAll().data()))
        if jpegs:
            img = QImage.fromData(jpegs[-1])  # decoded in C++
            if not img.isNull():
                self._show(img)

    def _mjpeg_ended(self, reply: QNetworkReply) -> None:
        if reply is not self._stream:
            return
        self._stream = None
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        reply.deleteLater()
        self._fail(f"the preview stream ended (HTTP {status or 0})")

    # ---- frames ----

    def _show(self, img: QImage) -> None:
        self.frames += 1
        self._retry.stop()
        self._set_state(PLAYING)
        self.frame.emit(img)


_QML = Path(__file__).with_name("preview.qml")


class PreviewPanel(QWidget):
    """The program, with LIVE/PROGRAM over it and a note while there's no picture."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("preview")
        self.setMinimumSize(160, 90)
        self.engine: Any = None
        self.feed = ProgramFeed(self)
        self.feed.frame.connect(self._frame)
        self.feed.state_changed.connect(lambda _s: self._update_note())
        self._sink: Any = None
        self._view = self._make_view()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._view)
        self._resize = QTimer(self)
        self._resize.setSingleShot(True)
        self._resize.timeout.connect(self._size_settled)
        self._watched: QWindow | None = None
        self._update_note()

    def _make_view(self) -> QWidget:
        # Qt Quick and Qt Multimedia load with the first preview, not with the booth.
        from PySide6 import QtMultimedia  # noqa: F401  (the converter for videoSink)
        from PySide6.QtQuickWidgets import QQuickWidget

        view = QQuickWidget(self)
        view.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        view.setClearColor(QColor("black"))
        view.setSource(QUrl.fromLocalFile(str(_QML)))
        root = view.rootObject()
        if root is None:
            _log.warning("preview: %s", [e.toString() for e in view.errors()])
        else:
            video = root.findChild(QObject, "video")
            self._sink = video.property("videoSink") if video is not None else None
        return view

    @property
    def root(self) -> Any:
        return self._view.rootObject()

    # ---- the engine ----

    def set_engine(self, engine: Any) -> None:
        if self.engine is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self.engine.changed.disconnect(self._engine_changed)
        self.engine = engine
        if engine is not None:
            engine.changed.connect(self._engine_changed)
            self.feed.set_engine(engine.conn.url, engine.conn.token)
        self._engine_changed("all")

    def _engine_changed(self, change: str) -> None:
        if change in ("phase", "all"):
            self._update_running()
            self._update_note()
        if change in ("live", "all"):
            live_state = (self.engine.state.get("live") or {}) if self.engine else {}
            live = bool(live_state.get("live"))
            if self.root is not None:
                self.root.setProperty("live", live)

    # ---- running only while seen ----

    def _visible_now(self) -> bool:
        if not self.isVisible():
            return False
        top = self.window()
        if top.isMinimized():
            return False
        handle = top.windowHandle()
        return handle is None or handle.isExposed()

    def _update_running(self) -> None:
        on = (
            self.engine is not None
            and getattr(self.engine, "is_open", False)
            and self._visible_now()
        )
        if on:
            self.feed.set_width(self._want_width())
            self.feed.start()
        else:
            self.feed.stop()

    def _want_width(self) -> int:
        return preview_width(self.width(), self.devicePixelRatioF())

    def _watch_window(self) -> None:
        """Follows the window the panel is in now (a floating dock is a window of its own)."""
        handle = self.window().windowHandle()
        if self._watched is not None and not shiboken6.isValid(self._watched):
            # The window we followed is gone: a floating dock was docked again, or its window
            # was rebuilt. Touching it would raise and break the dock that's being shown.
            self._watched = None
        if handle is self._watched:
            return
        if self._watched is not None:
            self._watched.removeEventFilter(self)
            self.window().removeEventFilter(self)
        self._watched = handle
        if handle is not None:
            handle.installEventFilter(self)
            handle.destroyed.connect(self._window_gone)
        self.window().installEventFilter(self)

    def _window_gone(self, _obj: QObject | None = None) -> None:
        self._watched = None

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Expose, QEvent.Type.WindowStateChange):
            QTimer.singleShot(0, self, self._update_running)
        return super().eventFilter(obj, event)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._watch_window()
        self._update_running()

    def hideEvent(self, event: Any) -> None:
        super().hideEvent(event)
        self._update_running()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._resize.start(RESIZE_SETTLE_MS)

    def _size_settled(self) -> None:
        if self.feed.running:
            self.feed.set_width(self._want_width())

    # ---- drawing ----

    def _frame(self, img: QImage) -> None:
        if self._sink is None:
            return
        from PySide6.QtMultimedia import QVideoFrame

        self._sink.setVideoFrame(QVideoFrame(img))

    def note(self) -> str:
        e = self.engine
        if e is None or not getattr(e, "is_open", False):
            return "Not connected"
        state = self.feed.state
        if state == NO_PICTURE:
            return "No picture from the engine. Trying again…"
        if state == PLAYING:
            return ""
        return "Waiting for the program…"

    def _update_note(self) -> None:
        if self.root is not None:
            self.root.setProperty("note", self.note())
            if self.feed.state != PLAYING and self._sink is not None:
                # Don't leave the last frame up under the note.
                from PySide6.QtMultimedia import QVideoFrame

                self._sink.setVideoFrame(QVideoFrame())

    def closeEvent(self, event: Any) -> None:
        self.feed.stop()
        super().closeEvent(event)
