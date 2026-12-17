"""The engine client: calls, events, and keeping the connection up."""

import json

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QHostAddress
from PySide6.QtWebSockets import QWebSocketServer

from castwright_booth import engine as engine_mod
from castwright_booth.connection import Connection
from castwright_booth.engine import OPEN, RECONNECTING, UNAUTHORIZED, Engine
from conftest import FakeSocket

CONN = Connection("http://127.0.0.1:1", "tok")

HELLO = {
    "event": "hello",
    "data": {
        "catalog": {"scenes": [{"id": "bars", "name": "Bars"}], "units": []},
        "profiles": {
            "active": "show",
            "profiles": [{"id": "show", "name": "Show"}, {"id": "alt", "name": "Alt"}],
        },
        "stream_type": {"layout": None},
        "program": {"scenes": ["bars"], "scene": "bars"},
        "live": {"live": False},
        "audio": None,
        "status": {"units": {}},
    },
}


class Sockets:
    """Hands the engine fake sockets and keeps them, newest last."""

    def __init__(self) -> None:
        self.made: list[FakeSocket] = []

    def __call__(self, parent) -> FakeSocket:
        s = FakeSocket(parent)
        self.made.append(s)
        return s

    @property
    def last(self) -> FakeSocket:
        return self.made[-1]


@pytest.fixture
def fast_retry(monkeypatch):
    monkeypatch.setattr(engine_mod, "RETRY_MIN_MS", 20)
    monkeypatch.setattr(engine_mod, "RETRY_MAX_MS", 80)


_owner: list = []


@pytest.fixture(autouse=True)
def _owned(owner):
    """Every engine a test makes belongs to `owner`, which is stopped and freed after it."""
    _owner.append(owner)
    yield
    _owner.clear()


def make(conn=CONN, **kw) -> Engine:
    return Engine(conn, parent=_owner[0], **kw)


def opened(qtbot, check=lambda _c, done: done("down")):
    sockets = Sockets()
    e = make(socket_factory=sockets, check=check)
    changes: list[str] = []
    e.changed.connect(changes.append)
    e.start()
    sockets.last.connected.emit()
    return e, sockets, changes


def test_it_opens_ws_with_the_token(qtbot):
    e, sockets, changes = opened(qtbot)
    assert sockets.last.url == "ws://127.0.0.1:1/ws?token=tok"
    assert e.phase == OPEN
    assert changes == ["phase"]


def test_hello_fills_the_state(qtbot):
    e, sockets, changes = opened(qtbot)
    sockets.last.textMessageReceived.emit(json.dumps(HELLO))
    assert changes[-1] == "all"
    assert e.state["profile"] == "show"
    assert [p["name"] for p in e.state["profiles"]] == ["Show", "Alt"]
    assert e.scene_name("bars") == "Bars"
    assert e.layout_key() is None


def test_calls_match_their_replies(qtbot):
    e, sockets, _ = opened(qtbot)
    got, errors = [], []
    e.call("live.preflight", ok=got.append, err=errors.append)
    e.call("live.set", {"live": True}, ok=got.append, err=errors.append)
    first, second = (json.loads(m) for m in sockets.last.sent)
    assert first == {"id": 1, "method": "live.preflight", "params": {}}
    assert second["params"] == {"live": True}
    reply = {"id": 2, "error": {"code": 409, "message": "Not going live: no key."}}
    sockets.last.textMessageReceived.emit(json.dumps(reply))
    sockets.last.textMessageReceived.emit(json.dumps({"id": 1, "result": {"problems": []}}))
    assert errors == ["Not going live: no key."]
    assert got == [{"problems": []}]


def test_a_call_while_down_fails_straight_away(qtbot):
    e = make(socket_factory=Sockets())
    errors = []
    e.call("program.get", err=errors.append)
    qtbot.waitUntil(lambda: errors == ["not connected"])


def test_calls_in_flight_fail_when_the_connection_drops(qtbot, fast_retry):
    e, sockets, _ = opened(qtbot)
    errors = []
    e.call("program.get", err=errors.append)
    sockets.last.disconnected.emit()
    assert errors == ["connection lost"]
    assert e.phase == RECONNECTING


def test_events_update_the_state(qtbot):
    e, sockets, changes = opened(qtbot)
    send = lambda m: sockets.last.textMessageReceived.emit(json.dumps(m))  # noqa: E731
    send(HELLO)
    send({"event": "live", "data": {"live": True, "since_unix": 100}})
    assert e.state["live"]["since_unix"] == 100
    send({"event": "preflight", "data": {"problems": [{"message": "x"}], "refuse": True}})
    assert e.state["preflight"]["refuse"] is True
    send({"event": "profile.layout", "data": {"profile": "alt"}})
    assert e.state["layout_changed"] == "alt"
    send({"event": "stream-type", "data": {"layout": "chat"}})
    assert e.layout_key() == "chat"
    send({"event": "profile.switched", "data": {"active": "alt"}})
    assert e.state["profile"] == "alt"
    # Switching asks for the new profile's program.
    assert json.loads(sockets.last.sent[-1])["method"] == "program.get"
    send({"event": "something.new", "data": {}})  # ignored
    send("not json at all")  # ignored too
    sockets.last.textMessageReceived.emit("{broken")
    assert changes[1:] == ["all", "live", "preflight", "layout", "profile", "profile"]


def test_reconnect_backs_off_and_resets_once_in(qtbot, fast_retry):
    e, sockets, _changes = opened(qtbot)
    sockets.last.disconnected.emit()
    assert e.phase == RECONNECTING
    # Down, and nothing answers: each try waits twice as long, up to the cap.
    qtbot.waitUntil(lambda: len(sockets.made) == 2)
    sockets.last.disconnected.emit()
    assert e.retry_ms == 80
    qtbot.waitUntil(lambda: len(sockets.made) == 3)
    sockets.last.disconnected.emit()
    assert e.retry_ms == 80  # capped
    qtbot.waitUntil(lambda: len(sockets.made) == 4)
    sockets.last.connected.emit()
    assert e.phase == OPEN
    assert e.retry_ms == 20


def test_a_refused_token_stops_and_asks(qtbot, fast_retry):
    e, sockets, _ = opened(qtbot, check=lambda _c, done: done("refused"))
    sockets.last.disconnected.emit()  # was in: an engine restart, so retry
    qtbot.waitUntil(lambda: len(sockets.made) == 2)
    sockets.last.disconnected.emit()  # never got in, and the engine answers: the token
    assert e.phase == UNAUTHORIZED
    qtbot.wait(150)
    assert len(sockets.made) == 2


def test_an_engine_back_from_a_restart_isnt_a_wrong_token(qtbot, fast_retry):
    # castwright/booth#121: the retry's socket fails while the engine is still coming back,
    # and by the time the booth asks, the engine is up and takes the token. That's a restart.
    e, sockets, _ = opened(qtbot, check=lambda _c, done: done("ok"))
    sockets.last.disconnected.emit()  # the engine went down
    qtbot.waitUntil(lambda: len(sockets.made) == 2)
    sockets.last.disconnected.emit()  # never got in, but the token is fine
    assert e.phase == RECONNECTING
    qtbot.waitUntil(lambda: len(sockets.made) == 3)
    sockets.last.connected.emit()
    assert e.phase == OPEN


def test_an_engine_thats_down_keeps_being_retried(qtbot, fast_retry):
    e, sockets, _ = opened(qtbot, check=lambda _c, done: done("down"))
    sockets.last.disconnected.emit()
    for n in (2, 3, 4):
        qtbot.waitUntil(lambda n=n: len(sockets.made) == n)
        sockets.last.disconnected.emit()
        assert e.phase == RECONNECTING


def test_the_check_gets_the_connection_with_its_token(qtbot, fast_retry):
    seen = []
    _e, sockets, _ = opened(qtbot, check=lambda c, done: (seen.append(c), done("down")))
    sockets.last.disconnected.emit()
    qtbot.waitUntil(lambda: len(sockets.made) == 2)
    sockets.last.disconnected.emit()
    assert seen == [CONN]


def test_a_refused_token_is_swapped_for_a_changed_token_file(qtbot, fast_retry):
    sockets = Sockets()
    e = make(
        socket_factory=sockets,
        check=lambda c, done: done("refused" if c.token == "tok" else "ok"),
        fresh_token=lambda: "new",
    )
    e.start()
    sockets.last.disconnected.emit()  # never got in: the token on disk is a new one
    assert e.phase != UNAUTHORIZED
    assert len(sockets.made) == 2
    assert sockets.last.url == "ws://127.0.0.1:1/ws?token=new"
    assert e.conn.token == "new"
    sockets.last.connected.emit()
    assert e.phase == OPEN


def test_an_unchanged_token_file_still_asks(qtbot, fast_retry):
    sockets = Sockets()
    e = make(
        socket_factory=sockets, check=lambda _c, done: done("refused"), fresh_token=lambda: "tok"
    )
    e.start()
    sockets.last.disconnected.emit()
    assert e.phase == UNAUTHORIZED
    qtbot.wait(150)
    assert len(sockets.made) == 1


class _Status(QObject):
    """A one-route HTTP server for the real token check: ``/status`` answers 401 unless the
    bearer token is ``good``."""

    def __init__(self) -> None:
        import http.server
        import threading

        super().__init__(_owner[0])
        seen = self.seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                ok = self.headers.get("Authorization") == "Bearer good"
                self.send_response(200 if ok else 401)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


@pytest.mark.parametrize(("token", "want"), [("good", "ok"), ("bad", "refused")])
def test_the_real_check_asks_status_with_the_token(qtbot, token, want):
    server = _Status()
    conn = Connection(f"http://127.0.0.1:{server.port}", token)
    e = make(conn)
    got = []
    e._check_token_http(conn, got.append)
    qtbot.waitUntil(lambda: bool(got), timeout=5000)
    assert got == [want]
    assert server.seen == [("/status", f"Bearer {token}")]
    server.stop()


def test_the_real_check_says_down_when_nothing_answers(qtbot):
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # free once closed: nothing listens there
    conn = Connection(f"http://127.0.0.1:{port}", "tok")
    e = make(conn)
    got = []
    e._check_token_http(conn, got.append)
    qtbot.waitUntil(lambda: bool(got), timeout=5000)
    assert got == ["down"]


def test_stop_closes_and_stays_down(qtbot, fast_retry):
    e, sockets, _ = opened(qtbot)
    e.stop()
    assert sockets.last.closed
    sockets.last.disconnected.emit()
    qtbot.wait(100)
    assert len(sockets.made) == 1


class FakeEngine(QObject):
    """A real WebSocket server that says hello, for the reconnect test."""

    joined = Signal()

    def __init__(self, port: int = 0) -> None:
        super().__init__(_owner[0])
        self.server = QWebSocketServer("fake", QWebSocketServer.SslMode.NonSecureMode, self)
        assert self.server.listen(QHostAddress.SpecialAddress.LocalHost, port)
        self.port = self.server.serverPort()
        self.clients = []
        self.server.newConnection.connect(self._join)

    def _join(self) -> None:
        ws = self.server.nextPendingConnection()
        self.clients.append(ws)
        ws.sendTextMessage(json.dumps(HELLO))
        self.joined.emit()

    def stop(self) -> None:
        self.shut()

    def shut(self) -> None:
        for ws in self.clients:
            ws.close()
        self.server.close()


def test_it_survives_an_engine_restart(qtbot, fast_retry):
    fake = FakeEngine()
    port = fake.port
    e = make(Connection(f"http://127.0.0.1:{port}", "tok"), check=lambda _c, done: done("down"))
    changes: list[str] = []
    e.changed.connect(changes.append)
    e.start()
    qtbot.waitUntil(lambda: e.phase == OPEN and "all" in changes, timeout=5000)

    fake.shut()
    qtbot.waitUntil(lambda: e.phase == RECONNECTING, timeout=5000)
    qtbot.wait(200)  # a few failed tries while it's down
    changes.clear()

    again = FakeEngine(port)
    qtbot.waitUntil(lambda: e.phase == OPEN and "all" in changes, timeout=5000)
    assert e.state["profile"] == "show"
    e.stop()
    again.shut()


def test_an_edit_rereads_the_mixer_strips(qtbot):
    e, sockets, changes = opened(qtbot)
    send = lambda m: sockets.last.textMessageReceived.emit(json.dumps(m))  # noqa: E731
    send(HELLO)
    send({"event": "scene.edited", "data": {"state": {"seq": 2}}})
    calls = {json.loads(m)["method"]: json.loads(m)["id"] for m in sockets.last.sent}
    assert "audio.get" in calls
    strips = [{"source": "system", "volume": 1.0}, {"source": "tuner", "volume": 1.0}]
    send({"id": calls["audio.get"], "result": {"strips": strips}})
    assert [s["source"] for s in e.state["audio"]["strips"]] == ["system", "tuner"]
    assert changes[-1] == "audio"


def test_the_active_theme_comes_from_the_engine_and_follows_its_event(qtbot):
    e, sockets, changes = opened(qtbot)
    sockets.last.textMessageReceived.emit(json.dumps(HELLO))
    asked = [json.loads(m) for m in sockets.last.sent]
    call = next(m for m in asked if m["method"] == "themes.active")
    assert e.state["active_theme"] is None
    reply = {"id": call["id"], "result": {"id": "dark"}}
    sockets.last.textMessageReceived.emit(json.dumps(reply))
    assert e.state["active_theme"] == "dark"
    assert changes[-1] == "active_theme"
    event = {"event": "themes.active", "data": {"id": "midnight"}}
    sockets.last.textMessageReceived.emit(json.dumps(event))
    assert e.state["active_theme"] == "midnight"
    n = len(changes)
    sockets.last.textMessageReceived.emit(json.dumps(event))
    assert len(changes) == n, "the same id again changes nothing"


def test_get_bytes_fetches_raw_files_with_or_without_the_token(qtbot):
    """Theme packages need the token; a package's fonts are open (castwright/booth#71)."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen: list[tuple[str, str | None]] = []

    class Files(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            body = b"PK\x03\x04zip" if self.path.endswith(".cwtheme") else b"\x00" * 100
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        e = make(Connection(f"http://127.0.0.1:{server.server_port}", "tok"))
        got: list = []
        e.get_bytes("/themes/grain.cwtheme", got.append, got.append)
        e.get_bytes("/themes/grain/fonts/plex.ttf", got.append, got.append, token=False)
        e.get_bytes("/themes/grain/fonts/big.ttf", got.append, got.append, token=False, limit=10)
        qtbot.waitUntil(lambda: len(got) == 3, timeout=5000)
        assert b"PK\x03\x04zip" in got
        assert b"\x00" * 100 in got
        assert any(isinstance(g, str) and "bigger" in g for g in got)
        assert ("/themes/grain.cwtheme", "Bearer tok") in seen
        assert ("/themes/grain/fonts/plex.ttf", None) in seen
    finally:
        server.shutdown()
