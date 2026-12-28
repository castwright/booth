"""The Radio panel (castwright/castwright#857) against a fake engine: the list from ``GET
/radio``, the ``radio`` event, Start/Stop, Now Playing, and the dock hiding for an engine with
no radios or one from before them."""

import copy
import json

import pytest

from castwright_booth.engine import CallError
from castwright_booth.panels import RadioPanel, make_panel
from castwright_booth.panels.radio import (
    REFRESH_TICKS,
    numbers_text,
    state_text,
    uptime,
    where_text,
)
from castwright_booth.window import PANELS, RADIO_HIDDEN, MainWindow
from test_panels import HELLO, Rig

NIGHT = {
    "id": "night",
    "name": "Night radio",
    "protocol": "icecast",
    "server": "radio.example.net:8443/live",
    "tls": True,
    "codec": "mp3",
    "bitrate_kbps": 192,
    "with_go_live": False,
    "state": "disconnected",
    "error": None,
    "retries": 0,
    "listeners": None,
    "bytes_sent": 0,
    "uptime_s": None,
    "now_playing": None,
    "started_by": None,
}
DAY = dict(
    NIGHT,
    id="day",
    name="Day radio",
    protocol="shoutcast",
    server="sc.example.net:8000",
    tls=False,
    codec="opus",
    bitrate_kbps=96,
)


class FakeRadioEngine:
    """Answers the radio routes the way castwright/castwright#864 does, synchronously. With
    ``radios=None`` it's an engine from before them: every route is a 404, as axum answers an
    unknown path."""

    def __init__(self, radios=(NIGHT, DAY)) -> None:
        self.radios = None if radios is None else {r["id"]: copy.deepcopy(r) for r in radios}
        self.requests: list[tuple[str, str, object]] = []
        #: The next metadata push the server refuses.
        self.refuse = False

    def http(self, verb, path, body=None, ok=None, err=None, bearer=None) -> None:
        self.requests.append((verb, path, copy.deepcopy(body)))
        if self.radios is None:
            err(CallError("Error transferring - server replied: Not Found", 404))
            return
        if verb == "GET" and path == "/radio":
            ok({"radios": [copy.deepcopy(r) for r in self.radios.values()]})
            return
        parts = path.split("/")  # "", "radio", id, what
        r = self.radios.get(parts[2]) if len(parts) == 4 else None
        if r is None:
            err(CallError(f"no radio output `{parts[2] if len(parts) > 2 else ''}`", 404))
            return
        what = parts[3]
        if verb == "POST" and what == "start":
            r.update(state="connecting", started_by="api")
        elif verb == "POST" and what == "stop":
            r.update(state="disconnected", started_by=None, uptime_s=None, error=None)
        elif verb == "POST" and what == "metadata":
            if self.refuse or r["state"] != "live":
                err(CallError("the server refused the metadata update", 409))
                return
            r["now_playing"] = body["song"]
        else:
            err(CallError("Not Found", 404))
            return
        ok(copy.deepcopy(r))

    def paths(self, verb=None):
        return [p for v, p, _ in self.requests if verb is None or v == verb]


def radio_event(rig, **status):
    rig.send({"event": "radio", "data": dict(NIGHT, **status)})


def on_air(rig, fake):
    """Night radio goes live, on the engine and in its event."""
    fake.radios["night"].update(state="live", uptime_s=10)
    radio_event(rig, state="live", uptime_s=10)


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def fake():
    return FakeRadioEngine()


def start(rig, fake, hello=None):
    rig.engine.http = fake.http
    rig.engine.now = lambda: 1000.0
    return rig.start(RadioPanel(), hello)


@pytest.fixture
def panel(rig, fake):
    return start(rig, fake)


# ---- the words ----


def test_the_words_read_right():
    assert state_text(NIGHT) == "Disconnected"
    assert state_text(dict(NIGHT, state="reconnecting", retries=3)) == "Reconnecting (try 3)"
    assert state_text(dict(NIGHT, state="reconnecting", retries=0)) == "Reconnecting"
    assert state_text(dict(NIGHT, state="error")) == "Error"
    assert where_text(NIGHT) == "radio.example.net:8443/live · Icecast · TLS · MP3 192 kbps"
    assert where_text(DAY) == "sc.example.net:8000 · SHOUTcast · Opus 96 kbps"
    live = dict(NIGHT, state="live", listeners=12, uptime_s=60, bytes_sent=3 * 1024**2)
    assert numbers_text(dict(live, heard_at=100.0), 105.0) == (
        "12 listeners · up 0:01:05 · 3.0 MB sent"
    )
    assert numbers_text(dict(live, listeners=1, bytes_sent=0), 0) == "1 listener · up 0:01:00"
    # Off air there's no uptime, whatever the last status said.
    assert uptime(dict(live, state="reconnecting"), 0) is None
    assert numbers_text(NIGHT, 0) == ""


# ---- the list ----


def test_the_list_comes_from_get_radio(panel, fake):
    assert fake.paths() == ["/radio"]
    assert list(panel.rows) == ["night", "day"]
    night = panel.rows["night"]
    assert night.name.text() == "Night radio"
    assert night.pill.text == "Disconnected"
    assert night.where.text() == "radio.example.net:8443/live · Icecast · TLS · MP3 192 kbps"
    assert night.toggle.text() == "Start"
    assert night.playing.text() == "Now Playing: nothing sent"
    assert not panel.status.isVisibleTo(panel)


def test_the_radio_event_redraws_without_asking(rig, panel, fake):
    radio_event(rig, state="connecting", started_by="api")
    night = panel.rows["night"]
    assert night.pill.text == "Connecting"
    assert night.toggle.text() == "Stop"
    radio_event(
        rig,
        state="live",
        listeners=12,
        uptime_s=65,
        bytes_sent=2 * 1024**2,
        now_playing="Artist - Track",
    )
    assert night.pill.text == "Live"
    assert night.numbers.text() == "12 listeners · up 0:01:05 · 2.0 MB sent"
    assert night.playing.text() == "Now Playing: Artist - Track"
    assert not night.why.isVisibleTo(panel)
    # The other one is left alone.
    assert panel.rows["day"].pill.text == "Disconnected"
    assert fake.paths() == ["/radio"]


def test_reconnecting_and_error_say_why(rig, panel):
    night = panel.rows["night"]
    radio_event(rig, state="reconnecting", retries=3, error="connection reset by the server")
    assert night.pill.text == "Reconnecting (try 3)"
    assert night.why.text() == "connection reset by the server"
    assert night.why.isVisibleTo(panel)
    assert night.toggle.text() == "Stop"
    radio_event(rig, state="error", retries=10, error="the server said 401: wrong password")
    assert night.pill.text == "Error"
    assert night.why.text() == "the server said 401: wrong password"
    assert night.toggle.text() == "Start"
    radio_event(rig, state="disconnected", error=None)
    assert not night.why.isVisibleTo(panel)


def test_a_radio_the_list_didnt_have_joins_it(rig, panel):
    rig.send({"event": "radio", "data": dict(NIGHT, id="late", name="Late radio")})
    assert list(panel.rows) == ["night", "day", "late"]


# ---- start, stop ----


def test_start_and_stop_need_no_video_stream(rig, panel, fake):
    assert rig.engine.state["live"]["live"] is False
    night = panel.rows["night"]
    night.toggle.click()
    assert fake.requests[-1] == ("POST", "/radio/night/start", None)
    # The reply is taken as the status: the engine connects after it.
    assert night.pill.text == "Connecting"
    radio_event(rig, state="live", uptime_s=0, started_by="api")
    assert night.toggle.text() == "Stop"
    night.toggle.click()
    assert fake.requests[-1] == ("POST", "/radio/night/stop", None)
    assert night.pill.text == "Disconnected"
    assert night.toggle.text() == "Start"
    assert not night.problem.isVisibleTo(panel)


def test_a_refused_start_says_so(rig, fake):
    panel = start(rig, fake)
    del fake.radios["night"]
    panel.rows["night"].toggle.click()
    problem = panel.rows["night"].problem
    assert problem.isVisibleTo(panel)
    assert problem.text() == "Couldn't start it: no radio output `night`"
    assert panel.rows["night"].toggle.isEnabled()


def test_the_buttons_wait_for_the_engine(rig, fake):
    panel = start(rig, fake)
    replies = []
    rig.engine.http = lambda *a, **kw: replies.append(kw)
    night = panel.rows["night"]
    night.toggle.click()
    assert not night.toggle.isEnabled()
    night.toggle.click()
    assert len(replies) == 1
    replies[0]["ok"](dict(NIGHT, state="connecting"))
    assert night.toggle.isEnabled()


# ---- Now Playing ----


def test_now_playing_sends_while_live(rig, panel, fake):
    night = panel.rows["night"]
    night.song.setText("Artist - Track")
    # Not on air: nowhere to send it.
    assert not night.send.isEnabled()
    on_air(rig, fake)
    assert night.send.isEnabled()
    night.send.click()
    assert fake.requests[-1] == ("POST", "/radio/night/metadata", {"song": "Artist - Track"})
    assert night.playing.text() == "Now Playing: Artist - Track"
    assert night.song.text() == ""
    assert not night.send.isEnabled()


def test_return_sends_too(rig, panel, fake):
    on_air(rig, fake)
    night = panel.rows["night"]
    night.song.setText("  Another - One  ")
    night.song.returnPressed.emit()
    assert fake.requests[-1] == ("POST", "/radio/night/metadata", {"song": "Another - One"})


def test_a_refused_now_playing_keeps_the_line(rig, panel, fake):
    on_air(rig, fake)
    fake.refuse = True
    night = panel.rows["night"]
    night.song.setText("Artist - Track")
    night.send.click()
    assert night.song.text() == "Artist - Track"
    assert night.problem.text() == (
        "The server didn't take it: the server refused the metadata update"
    )
    assert night.problem.isVisibleTo(panel)
    assert night.playing.text() == "Now Playing: nothing sent"


# ---- while on air ----


def test_uptime_counts_on_and_bytes_are_read_again(rig, panel, fake):
    radio_event(rig, state="live", uptime_s=60, bytes_sent=1024**2)
    assert panel.timer.isActive()
    night = panel.rows["night"]
    rig.engine.now = lambda: 1003.0
    panel._tick()
    assert "up 0:01:03" in night.numbers.text()
    for _ in range(REFRESH_TICKS - 1):
        panel._tick()
    assert fake.paths("GET") == ["/radio", "/radio"]
    radio_event(rig, state="disconnected")
    assert not panel.timer.isActive()


# ---- an engine without radios ----


def test_an_older_engine_is_an_engine_with_none(rig):
    panel = start(rig, FakeRadioEngine(radios=None))
    assert rig.engine.state["radios"] == []
    assert rig.engine.state["radios_why"] is None
    assert panel.rows == {}
    assert "no radio outputs" in panel.status.text()


def test_a_failed_read_says_why_and_keeps_the_list(rig, panel):
    rig.engine.http = lambda verb, path, body=None, ok=None, err=None, bearer=None: err(
        CallError("Connection refused", None)
    )
    rig.engine.fetch_radios()
    assert list(panel.rows) == ["night", "day"]
    assert panel.status.text() == "Couldn't read the radio outputs: Connection refused"


def test_a_reconnect_asks_again(rig, panel, fake):
    fake.radios.pop("day")
    rig.restart()
    assert list(panel.rows) == ["night"]
    assert fake.paths() == ["/radio", "/radio"]


def test_the_engines_404_reaches_err_with_its_code(qtbot, rig):
    """The real :meth:`Engine.http` against a one-route server: a 404 comes with its code
    and the engine's message, so the panel can tell "no radios" from a network problem."""
    import http.server
    import threading

    from castwright_booth.connection import Connection

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"error": "this engine has no radio outputs"}).encode()
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        rig.engine.conn = Connection(f"http://127.0.0.1:{httpd.server_address[1]}", "t")
        got = []
        rig.engine.http("GET", "/radio", ok=got.append, err=got.append)
        qtbot.waitUntil(lambda: bool(got), timeout=5000)
        assert got == ["this engine has no radio outputs"]
        assert got[0].code == 404
        # And fetch_radios reads that as none.
        rig.engine.state["radios"] = None
        rig.engine.fetch_radios()
        qtbot.waitUntil(lambda: rig.engine.state["radios"] == [], timeout=5000)
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---- the window ----


@pytest.fixture
def window(qtbot, settings, rig):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    return w


def connect(w, rig, fake):
    rig.engine.http = fake.http
    w.engine = rig.engine
    rig.engine.changed.connect(w._engine_changed)
    w.panels["radio"].set_engine(rig.engine)
    rig.engine.start()
    rig.sockets[-1].connected.emit()
    rig.send({"event": "hello", "data": copy.deepcopy(HELLO)})


def test_the_window_has_a_radio_dock(window):
    assert "radio" in [p.id for p in PANELS]
    assert isinstance(window.panels["radio"], RadioPanel)
    assert window.docks["radio"].windowTitle() == "Radio"
    assert make_panel("radio", window.settings) is not None


@pytest.mark.parametrize("radios", [None, []], ids=["older engine (404)", "no [[radio]]"])
def test_no_radios_hides_the_dock(window, rig, radios):
    dock = window.docks["radio"]
    assert not dock.isHidden()
    connect(window, rig, FakeRadioEngine(radios=radios))
    assert dock.isHidden()
    assert not dock.toggleViewAction().isVisible()
    assert window.settings.value(RADIO_HIDDEN, type=bool)


def test_radios_bring_back_the_dock_the_booth_hid(window, rig, owner, qtbot):
    connect(window, rig, FakeRadioEngine(radios=None))
    dock = window.docks["radio"]
    assert dock.isHidden()
    # The engine is updated and comes back with radios.
    rig.engine.http = FakeRadioEngine().http
    rig.restart()
    assert not dock.isHidden()
    assert dock.toggleViewAction().isVisible()
    assert window.settings.value(RADIO_HIDDEN) is None
    assert list(window.panels["radio"].rows) == ["night", "day"]


def test_a_radio_dock_the_user_closed_stays_closed(window, rig):
    dock = window.docks["radio"]
    dock.close()
    connect(window, rig, FakeRadioEngine(radios=None))
    assert window.settings.value(RADIO_HIDDEN) is None
    rig.engine.http = FakeRadioEngine().http
    rig.restart()
    assert dock.isHidden()
    # It's back in the Docks menu, to open by hand.
    assert dock.toggleViewAction().isVisible()


def test_hiding_it_doesnt_save_a_layout(window, rig, monkeypatch):
    saved = []

    class Sync:
        def changed(self):
            saved.append(1)

        def load(self, _profile):
            pass

        def save(self):
            pass

    monkeypatch.setattr(window, "sync", Sync())
    connect(window, rig, FakeRadioEngine(radios=None))
    assert window.docks["radio"].isHidden()
    assert saved == []
