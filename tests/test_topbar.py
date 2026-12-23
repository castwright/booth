"""The top bar: status, profile, and the hold to go live or end."""

import json
import time

import pytest
from PySide6.QtCore import Qt

from castwright_booth import topbar as topbar_mod
from castwright_booth.connection import Connection
from castwright_booth.engine import Engine
from castwright_booth.topbar import TopBar, clock
from conftest import FakeSocket


@pytest.fixture
def quick_hold(monkeypatch):
    monkeypatch.setattr(topbar_mod, "HOLD_MS", 60)


@pytest.fixture
def rig(qtbot, owner, quick_hold):
    sockets: list[FakeSocket] = []

    def factory(parent):
        sockets.append(FakeSocket(parent))
        return sockets[-1]

    e = Engine(
        Connection("http://127.0.0.1:4499", "t"),
        socket_factory=factory,
        check=lambda _c, d: d("refused"),
        parent=owner,
    )
    bar = TopBar()
    qtbot.addWidget(bar)
    bar.show()
    bar.set_engine(e)
    e.start()
    sockets[-1].connected.emit()

    def send(m):
        sockets[-1].textMessageReceived.emit(json.dumps(m))

    def calls():
        return [json.loads(x) for x in sockets[-1].sent]

    def reply(method, result=None, error=None):
        c = next(c for c in reversed(calls()) if c["method"] == method)
        m = {"id": c["id"]}
        if error:
            m["error"] = {"code": 409, "message": error}
        else:
            m["result"] = result
        send(m)

    send(
        {
            "event": "hello",
            "data": {
                "profiles": {
                    "active": "show",
                    "profiles": [{"id": "show", "name": "Show"}, {"id": "alt", "name": "Alt"}],
                },
                "live": {"live": False},
            },
        }
    )
    return bar, e, send, calls, reply, sockets


def hold(qtbot, bar, ms):
    qtbot.mousePress(bar.hold, Qt.MouseButton.LeftButton)
    qtbot.wait(ms)
    qtbot.mouseRelease(bar.hold, Qt.MouseButton.LeftButton)


def test_clock():
    assert clock(0) == "0:00:00"
    assert clock(3725.9) == "1:02:05"
    assert clock(-5) == "0:00:00"


def test_status_shows_the_engine(rig):
    bar, _e, *_ = rig
    assert bar.conn.text() == "127.0.0.1:4499"


def test_a_short_press_does_nothing(qtbot, rig):
    bar, _e, _send, calls, *_ = rig
    qtbot.mousePress(bar.hold, Qt.MouseButton.LeftButton)
    qtbot.mouseRelease(bar.hold, Qt.MouseButton.LeftButton)
    qtbot.wait(120)
    assert not [c for c in calls() if c["method"] == "live.set"]


def test_holding_goes_live_then_holding_ends(qtbot, rig):
    bar, _e, _send, calls, reply, _ = rig
    # One line that says what to do, not "Go live" over a bare "hold".
    assert bar.hold.text() == "Hold to go live"
    hold(qtbot, bar, 150)
    assert [c["params"] for c in calls() if c["method"] == "live.set"] == [
        {"live": True, "force": False}
    ]
    assert bar.hold.text().startswith("Starting")
    reply("live.set", {"live": True, "since_unix": int(time.time()) - 65})
    assert bar.hold.text().startswith("LIVE 0:01:0")
    assert "hold to end" in bar.hold.text()
    hold(qtbot, bar, 150)
    assert [c["params"] for c in calls() if c["method"] == "live.set"][-1] == {
        "live": False,
        "force": False,
    }


def test_a_refusal_lists_the_problems_and_offers_anyway(qtbot, rig):
    bar, _e, _send, calls, reply, _ = rig
    hold(qtbot, bar, 150)
    reply("live.set", error="Not going live: Overhead is offline: no signal.")
    assert bar.error.text() == "Not going live until the problems are fixed."
    # It asks for the preflight again, and lists what the engine says, in its words.
    reply(
        "live.preflight",
        {
            "problems": [
                {
                    "severity": "fatal",
                    "area": "source",
                    "subject": "overhead",
                    "message": "Overhead is offline: no signal.",
                },
                {"severity": "warning", "area": "key", "message": "The mic has no login."},
            ],
            "refuse": True,
        },
    )
    texts = [w.text() for w in bar.problems.findChildren(type(bar.error))]
    assert texts == ["• Overhead is offline: no signal.", "• The mic has no login."]
    assert bar.problems.isVisible()
    # An offline source is one going live anyway gets past.
    assert bar.anyway.isVisible()
    bar.anyway.click()
    assert [c["params"] for c in calls() if c["method"] == "live.set"][-1] == {
        "live": True,
        "force": True,
    }


@pytest.mark.parametrize(
    ("area", "message"),
    [
        ("key", "Twitch has no stream key: not in the keyring."),
        ("destination", "Can't reach Twitch (live.twitch.tv:1935): timed out."),
    ],
)
def test_no_anyway_for_a_refusal_forcing_cant_fix(qtbot, rig, area, message):
    # Going live anyway with no key or no route only goes out broken (booth#126).
    bar, _e, send, _calls, reply, _ = rig
    hold(qtbot, bar, 150)
    reply("live.set", error=f"Not going live: {message}")
    offline = {"severity": "fatal", "area": "source", "message": "Overhead is offline."}
    reply(
        "live.preflight",
        {"problems": [offline, {"severity": "fatal", "area": area, "message": message}]},
    )
    assert bar.error.text() == "Not going live until the problems are fixed."
    assert bar.problems.isVisible()
    assert not bar.anyway.isVisible()
    # Once only the forceable one stands (the engine's next preflight), it's offered.
    send({"event": "preflight", "data": {"problems": [offline]}})
    assert bar.anyway.isVisible()


def test_problems_alone_offer_no_anyway(rig):
    # Without a refusal there's nothing to go live anyway past: the hold goes live.
    bar, _e, send, *_ = rig
    send({"event": "preflight", "data": {"problems": [{"severity": "fatal", "area": "source"}]}})
    assert bar.problems.isVisible()
    assert not bar.anyway.isVisible()


def test_another_failure_says_what_went_wrong(qtbot, rig):
    bar, _e, _send, _calls, reply, _ = rig
    hold(qtbot, bar, 150)
    reply("live.set", error="the encoder didn't start")
    assert bar.error.text() == "Couldn't go live: the encoder didn't start"
    assert not bar.anyway.isVisible()


def test_problems_hide_once_live(rig):
    bar, _e, send, *_ = rig
    send({"event": "preflight", "data": {"problems": [{"severity": "fatal", "message": "x"}]}})
    assert bar.problems.isVisible()
    send({"event": "live", "data": {"live": True, "since_unix": int(time.time())}})
    assert not bar.problems.isVisible()


def test_the_profile_switcher(rig):
    bar, _e, send, calls, reply, _ = rig
    assert [bar.profile.itemText(i) for i in range(bar.profile.count())] == ["Show", "Alt"]
    assert bar.profile.currentText() == "Show"
    bar.profile.activated.emit(1)
    assert calls()[-1]["method"] == "profiles.switch"
    assert calls()[-1]["params"] == {"profile": "alt"}
    reply("profiles.switch", error="can't switch profile while live")
    assert bar.error.text() == "Couldn't switch profile: can't switch profile while live"
    assert bar.profile.currentText() == "Show"
    send({"event": "profile.switched", "data": {"active": "alt"}})
    assert bar.profile.currentText() == "Alt"


def test_connecting_until_the_engine_says_it_has_no_outputs(qtbot, owner):
    # Before the first `hello` the booth hasn't heard, so it doesn't claim "no outputs"
    # (booth#129); a `hello` with no live state is the engine saying so.
    sockets: list[FakeSocket] = []

    def factory(parent):
        sockets.append(FakeSocket(parent))
        return sockets[-1]

    e = Engine(Connection("http://127.0.0.1:4499", "t"), socket_factory=factory, parent=owner)
    bar = TopBar()
    qtbot.addWidget(bar)
    bar.set_engine(e)
    e.start()
    sockets[-1].connected.emit()
    assert bar.hold.text() == "Connecting…"
    assert not bar.hold.isEnabled()
    sockets[-1].textMessageReceived.emit(json.dumps({"event": "hello", "data": {"live": None}}))
    assert bar.hold.text() == "No outputs to go live on"
    assert not bar.hold.isEnabled()


def test_down_disables_the_hold(rig):
    bar, _e, _send, _calls, _reply, sockets = rig
    assert bar.hold.isEnabled()
    sockets[-1].disconnected.emit()
    assert not bar.hold.isEnabled()
    assert bar.conn.text() == "reconnecting…"


def test_a_wrong_token_asks_for_the_connection(qtbot, rig):
    bar, _e, _send, _calls, _reply, sockets = rig
    asked = []
    bar.connection_wanted.connect(lambda: asked.append(True))
    sockets[-1].disconnected.emit()
    qtbot.waitUntil(lambda: len(sockets) == 2, timeout=3000)
    sockets[-1].disconnected.emit()  # never in, engine answers: the token
    assert bar.conn.text() == "wrong token"
    assert asked == [True]
