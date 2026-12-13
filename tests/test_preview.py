"""The program preview: leasing shared memory, renewing it, falling back to MJPEG, and the
panel around it. A small HTTP server in a thread stands in for the engine."""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QObject, Signal
from PySide6.QtGui import QColor, QImage

from castwright_booth import preview as preview_mod
from castwright_booth.connection import Connection
from castwright_booth.preview import (
    NO_PICTURE,
    OFF,
    PLAYING,
    PreviewPanel,
    ProgramFeed,
    is_local,
    preview_width,
)
from conftest import ShmWriter


def test_preview_width_steps_and_caps():
    assert preview_width(100, 1) == 320
    assert preview_width(500, 1) == 640
    assert preview_width(500, 2) == 1120
    assert preview_width(1000, 2) == 1280
    assert preview_width(641, 1) == 800


def test_local_means_loopback():
    for url in (
        "http://127.0.0.1:4493",
        "http://127.9.9.9:1",
        "http://[::1]:4493",
        "http://localhost:1",
    ):
        assert is_local(url), url
    for url in ("http://192.168.7.112:4466", "http://bench.lan:4466", "http://[fe80::1]:1"):
        assert not is_local(url), url


def jpeg(color: str) -> bytes:
    img = QImage(64, 36, QImage.Format.Format_RGB32)
    img.fill(QColor(color))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPG", 90)
    return bytes(buf.data().data())


class FakeEngine:
    """POST/DELETE /program/shm with a writer thread behind each lease, and GET /preview."""

    def __init__(self, tmp_path) -> None:
        self.dir = tmp_path
        self.forbid = False
        self.no_program = False
        self.requests: list[tuple[str, str, dict]] = []
        self.writer: ShmWriter | None = None
        self.color = b"\x00\x00\xff\xff"
        self.jpegs = [jpeg("#00ff00")]
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def _json(self, status, value):
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                engine.requests.append(("POST", self.path, body))
                if self.headers.get("Authorization") != "Bearer tok":
                    return self._json(401, {"error": "token"})
                if engine.forbid:
                    return self._json(403, {"error": "use /preview"})
                if engine.no_program:
                    return self._json(404, {"error": "no program running"})
                w = int(body.get("width") or 64)
                h = w * 9 // 16
                self._json(200, engine.lease(w, h))

            def do_DELETE(self):
                engine.requests.append(("DELETE", self.path, {}))
                engine.release()
                self._json(200, {"released": True})

            def do_GET(self):
                engine.requests.append(("GET", self.path, {}))
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=cwframe")
                self.end_headers()
                try:
                    for j in engine.jpegs:
                        self.wfile.write(
                            b"--cwframe\r\nContent-Type: image/jpeg\r\n"
                            + f"Content-Length: {len(j)}\r\n\r\n".encode()
                            + j
                            + b"\r\n"
                        )
                        self.wfile.flush()
                    while not engine._stop.wait(0.05):
                        pass
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def lease(self, w: int, h: int) -> dict:
        path = str(self.dir / f"castwright-1-program-{w}x{h}.cwbf")
        with self.lock:
            if self.writer is None or self.writer.path != path:
                self._end_writer()
                self.writer = ShmWriter(path, w, h)
                self._stop.clear()
                self._thread = threading.Thread(target=self._write, args=(self.writer,))
                self._thread.start()
        return {"path": path, "width": w, "height": h, "fps": 30.0, "lease_ms": 10000}

    def _write(self, writer: ShmWriter) -> None:
        while not self._stop.wait(1 / 30):
            writer.publish(self.color)

    def _end_writer(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        if self.writer is not None:
            self.writer.close()
            os.unlink(self.writer.path)
            self.writer = None

    def release(self) -> None:
        with self.lock:
            self._end_writer()

    def freeze(self) -> None:
        """The engine stops writing (a hang, a crash) but leaves the file."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def posts(self) -> list[dict]:
        return [b for (m, p, b) in self.requests if m == "POST" and p == "/program/shm"]

    def close(self) -> None:
        self.release()
        self._stop.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def engine(tmp_path):
    e = FakeEngine(tmp_path)
    yield e
    e.close()


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(preview_mod, "RENEW_MS", 100)
    monkeypatch.setattr(preview_mod, "RETRY_MS", 100)
    monkeypatch.setattr(preview_mod, "LIVENESS_MS", 50)
    monkeypatch.setattr(preview_mod, "RESIZE_SETTLE_MS", 10)


@pytest.fixture
def feed(owner, engine, fast):
    f = ProgramFeed(owner)
    f.set_engine(engine.url, "tok")
    frames: list[QImage] = []
    f.frame.connect(frames.append)
    f.got = frames
    yield f
    f.stop()


def test_a_local_engine_is_read_over_shared_memory(qtbot, feed, engine):
    feed.set_width(320)
    feed.start()
    qtbot.waitUntil(lambda: len(feed.got) >= 3, timeout=3000)
    assert feed.mode == "shm"
    assert feed.state == PLAYING
    assert engine.posts()[0] == {"width": 320, "fps": preview_mod.SHM_FPS}
    img = feed.got[-1]
    assert (img.width(), img.height()) == (320, 180)
    assert img.pixelColor(10, 10).name() == "#ff0000"


def test_the_lease_is_renewed_and_the_file_kept(qtbot, feed, engine):
    feed.start()
    qtbot.waitUntil(lambda: feed.state == PLAYING, timeout=3000)
    reader = feed.reader
    qtbot.waitUntil(lambda: len(engine.posts()) >= 4, timeout=3000)
    assert feed.reader is reader
    assert len({json.dumps(b, sort_keys=True) for b in engine.posts()}) == 1


def test_a_new_size_takes_a_new_lease_without_a_release(qtbot, feed, engine):
    feed.set_width(320)
    feed.start()
    qtbot.waitUntil(lambda: feed.state == PLAYING, timeout=3000)
    feed.set_width(640)
    qtbot.waitUntil(lambda: feed.got[-1].width() == 640, timeout=3000)
    assert not [r for r in engine.requests if r[0] == "DELETE"]


def test_stopping_gives_the_lease_back(qtbot, feed, engine):
    feed.start()
    qtbot.waitUntil(lambda: feed.state == PLAYING, timeout=3000)
    path = feed.reader.path
    feed.stop()
    assert feed.state == OFF and feed.reader is None
    qtbot.waitUntil(lambda: ("DELETE", "/program/shm", {}) in engine.requests, timeout=3000)
    qtbot.waitUntil(lambda: not os.path.exists(path), timeout=3000)


def test_a_stale_heartbeat_means_a_new_lease(qtbot, feed, engine):
    feed.start()
    qtbot.waitUntil(lambda: feed.state == PLAYING, timeout=3000)
    engine.freeze()
    engine.writer.beat(int(time.time() * 1000) - 5000)
    qtbot.waitUntil(lambda: feed.state == NO_PICTURE, timeout=3000)
    # The engine comes back: the next lease starts a writer again.
    engine.release()
    n = len(feed.got)
    qtbot.waitUntil(lambda: len(feed.got) > n + 2, timeout=3000)
    assert feed.state == PLAYING


def test_a_missing_file_means_a_new_lease(qtbot, feed, engine):
    feed.start()
    qtbot.waitUntil(lambda: feed.state == PLAYING, timeout=3000)
    engine.release()  # the engine restarted: the file is gone
    qtbot.waitUntil(lambda: feed.state == NO_PICTURE, timeout=3000)
    qtbot.waitUntil(lambda: feed.state == PLAYING, timeout=3000)


def test_no_program_shows_no_picture_and_keeps_asking(qtbot, feed, engine):
    engine.no_program = True
    feed.start()
    qtbot.waitUntil(lambda: feed.state == NO_PICTURE, timeout=3000)
    engine.no_program = False
    qtbot.waitUntil(lambda: feed.state == PLAYING, timeout=3000)


def test_a_403_falls_back_to_mjpeg(qtbot, feed, engine):
    engine.forbid = True
    feed.set_width(480)
    feed.start()
    qtbot.waitUntil(lambda: bool(feed.got), timeout=3000)
    assert feed.mode == "mjpeg"
    gets = [p for (m, p, _b) in engine.requests if m == "GET"]
    assert gets and gets[0].startswith("/preview?fps=10&width=480")
    assert feed.got[-1].pixelColor(32, 18).green() > 200


def test_a_remote_engine_uses_mjpeg(qtbot, owner, engine, fast, monkeypatch):
    monkeypatch.setattr(preview_mod, "is_local", lambda _url: False)
    f = ProgramFeed(owner)
    f.set_engine(engine.url, "tok")
    got = []
    f.frame.connect(got.append)
    f.start()
    qtbot.waitUntil(lambda: bool(got), timeout=3000)
    assert f.mode == "mjpeg"
    assert not engine.posts()
    f.stop()


# ---- the panel ----


class StubEngine(QObject):
    changed = Signal(str)

    def __init__(self, url: str, parent=None) -> None:
        super().__init__(parent)
        self.conn = Connection(url, "tok")
        self.is_open = False
        self.state = {"live": {"live": False}}


@pytest.fixture
def panel(qtbot, engine, fast):
    p = PreviewPanel()
    qtbot.addWidget(p)
    p.resize(400, 225)
    return p


def test_the_panel_says_what_is_going_on(qtbot, panel, engine):
    e = StubEngine(engine.url, panel)
    panel.set_engine(e)
    panel.show()
    assert panel.root.property("note") == "Not connected"
    assert not panel.feed.running
    e.is_open = True
    e.changed.emit("phase")
    qtbot.waitUntil(lambda: panel.feed.running, timeout=3000)
    qtbot.waitUntil(lambda: panel.feed.state == PLAYING, timeout=3000)
    assert panel.root.property("note") == ""
    assert panel.feed.width == preview_width(panel.width(), panel.devicePixelRatioF())


def test_the_badge_follows_live(panel, engine):
    e = StubEngine(engine.url, panel)
    panel.set_engine(e)
    assert panel.root.property("live") is False
    e.state["live"] = {"live": True}
    e.changed.emit("live")
    assert panel.root.property("live") is True


def test_a_hidden_panel_costs_nothing(qtbot, panel, engine):
    e = StubEngine(engine.url, panel)
    e.is_open = True
    panel.set_engine(e)
    panel.show()
    qtbot.waitUntil(lambda: panel.feed.state == PLAYING, timeout=3000)
    panel.hide()
    assert not panel.feed.running
    qtbot.waitUntil(lambda: any(r[0] == "DELETE" for r in engine.requests), timeout=3000)
    panel.show()
    qtbot.waitUntil(lambda: panel.feed.running, timeout=3000)


def test_the_window_has_the_preview_panel(qtbot, settings):
    from castwright_booth.window import MainWindow

    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    assert w.docks["preview"].widget() is w.preview


def test_a_window_that_goes_away_doesnt_break_showing_the_panel(qtbot, panel, engine):
    """A dock floated and docked again leaves the old window deleted (booth: menus, tabs and
    docks stopped working when showEvent raised on it)."""
    import shiboken6
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    first = QWidget()
    QVBoxLayout(first).addWidget(panel)
    first.show()
    qtbot.waitExposed(first)
    old = panel._watched
    assert old is not None
    second = QWidget()
    QVBoxLayout(second).addWidget(panel)
    shiboken6.delete(first)
    assert not shiboken6.isValid(old)
    second.show()  # raised RuntimeError: Internal C++ object (QWindow) already deleted
    qtbot.waitExposed(second)
    assert panel._watched is second.windowHandle()
    panel.setParent(None)  # hand the panel back to the fixture before the window goes
    second.deleteLater()
