"""Talking into a muted mic (castwright/castwright#874): the top bar shows "Mic muted: you're
talking" with the strip while the engine says so, an Unmute button sends the mixer's own
``audio.set``, and it clears on its own. An engine without the ``muted_talking`` field changes
nothing."""

import json

import pytest

from castwright_booth import engine as engine_mod
from castwright_booth.connection import Connection
from castwright_booth.engine import Engine
from castwright_booth.muted_talking import HEADING, talking_line, talking_strips
from castwright_booth.topbar import TopBar
from conftest import FakeSocket

SINCE = 1_766_600_000


def strip(source, **kw):
    s = {
        "source": source,
        "volume": 1.0,
        "mute": False,
        "sends": {},
        "ducking": None,
        "ducked_db": 0.0,
        "filters": [],
        "filters_off": [],
        "filters_dropped": [],
        "monitor": "off",
    }
    s.update(kw)
    return s


def talking(since=SINCE):
    return {"since_unix": since}


def hello(*strips):
    return {
        "catalog": {
            "scenes": [],
            "units": [
                {"id": "mic", "name": "Mic", "role": "source"},
                {"id": "guest", "name": "Guest mic", "role": "source"},
                {"id": "music", "name": "Music", "role": "source"},
            ],
        },
        "program": {"scene": None, "scenes": []},
        "live": {"live": True},
        "audio": {"strips": list(strips)},
        "status": {"units": {}},
    }


class Rig:
    def __init__(self, qtbot, owner) -> None:
        self.sockets: list[FakeSocket] = []

        def factory(parent):
            self.sockets.append(FakeSocket(parent))
            return self.sockets[-1]

        self.engine = Engine(
            Connection("http://127.0.0.1:4499", "t"),
            socket_factory=factory,
            check=lambda _c, d: d("down"),
            parent=owner,
        )
        self.bar = TopBar()
        self.bar.muted_talking.now = lambda: SINCE + 12
        qtbot.addWidget(self.bar)
        self.bar.show()
        self.bar.set_engine(self.engine)

    def start(self, *strips):
        self.engine.start()
        self.sockets[-1].connected.emit()
        self.send({"event": "hello", "data": json.loads(json.dumps(hello(*strips)))})

    def send(self, m):
        self.sockets[-1].textMessageReceived.emit(json.dumps(m))

    def strip_event(self, s):
        self.send({"event": "audio.strip", "data": s})

    def sent(self, method):
        return [
            m["params"]
            for m in (json.loads(x) for x in self.sockets[-1].sent)
            if m.get("method") == method
        ]

    @property
    def banner(self):
        return self.bar.muted_talking


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def test_the_line():
    assert talking_line("Mic", talking(), now=SINCE + 12) == "Mic (talking for 12s)"
    assert talking_line("Mic", talking(), now=SINCE + 65) == "Mic (talking for 1m 05s)"
    assert talking_line("Mic", {}) == "Mic"


def test_talking_strips_reads_only_dicts():
    state = {
        "audio": {
            "strips": [
                strip("mic", mute=True, muted_talking=talking()),
                strip("music"),
                strip("guest", muted_talking=True),
                None,
            ]
        }
    }
    assert talking_strips(state) == [("mic", talking())]
    assert talking_strips({"audio": None}) == []


def test_hello_raises_it(rig):
    rig.start(strip("mic", mute=True, muted_talking=talking()), strip("music"))
    assert rig.banner.isVisible()
    assert rig.banner.heading.text() == HEADING == "Mic muted: you're talking"
    assert rig.banner.lines == ["Mic (talking for 12s)"]
    assert list(rig.banner.rows) == ["mic"]
    assert rig.banner.property("cwRole") == "muted-talking"
    assert rig.banner.accessibleName() == HEADING
    assert rig.banner.tick.isActive(), "it ticks while someone's talking"


def test_audio_get_raises_it(rig):
    rig.start(strip("mic", mute=True))
    assert not rig.banner.isVisible()
    # The mixer's own `audio.get` reply replaces the strips.
    rig.engine.state["audio"] = {"strips": [strip("mic", mute=True, muted_talking=talking())]}
    rig.engine.changed.emit("audio")
    assert rig.banner.isVisible() and rig.banner.lines == ["Mic (talking for 12s)"]


def test_a_strip_event_raises_and_clears_it(rig):
    rig.start(strip("mic", mute=True), strip("music"))
    assert not rig.banner.isVisible()
    rig.strip_event(strip("mic", mute=True, muted_talking=talking()))
    assert rig.banner.isVisible() and rig.banner.lines == ["Mic (talking for 12s)"]
    # A partial update that says nothing about it keeps it.
    rig.strip_event({"source": "mic", "volume": 0.5})
    assert rig.banner.isVisible()
    # The engine's whole strip, `muted_talking` left out: it's over. No `input`: not every
    # watched strip is one the engine reports an input for.
    rig.strip_event(strip("mic", mute=True))
    assert not rig.banner.isVisible() and rig.banner.lines == []
    assert rig.banner.rows == {}
    assert not rig.banner.tick.isActive()


def test_unmuted_clears_it_even_from_a_partial_update(rig):
    rig.start(strip("mic", mute=True, muted_talking=talking()))
    rig.strip_event({"source": "mic", "mute": False})
    assert not rig.banner.isVisible()


def test_several_strips(rig):
    rig.start(strip("mic", mute=True), strip("guest", mute=True), strip("music"))
    rig.strip_event(strip("guest", mute=True, muted_talking=talking(SINCE + 7)))
    assert rig.banner.lines == ["Guest mic (talking for 5s)"]
    rig.strip_event(strip("mic", mute=True, muted_talking=talking()))
    assert rig.banner.lines == ["Mic (talking for 12s)", "Guest mic (talking for 5s)"]
    # Rows follow the mixer's order, not the order they raised in.
    box = rig.banner.rows_box
    assert [box.itemAt(i).widget() for i in range(box.count())] == [
        rig.banner.rows["mic"][0],
        rig.banner.rows["guest"][0],
    ]
    assert rig.banner.accessibleDescription() == "Mic (talking for 12s); Guest mic (talking for 5s)"
    rig.strip_event(strip("mic", mute=True))
    assert rig.banner.lines == ["Guest mic (talking for 5s)"] and rig.banner.isVisible()
    rig.strip_event(strip("guest", mute=False))
    assert not rig.banner.isVisible()


def test_the_banner_ticks(rig):
    rig.start(strip("mic", mute=True, muted_talking=talking()))
    rig.banner.now = lambda: SINCE + 65
    rig.banner.tick.timeout.emit()
    assert rig.banner.lines == ["Mic (talking for 1m 05s)"]


def test_unmute_sends_the_mixers_audio_set(rig):
    rig.start(strip("mic", mute=True), strip("guest", mute=True, muted_talking=talking()))
    _row, _label, button = rig.banner.rows["guest"]
    assert button.text() == "Unmute" and button.accessibleName() == "Unmute Guest mic"
    button.click()
    assert rig.sent("audio.set") == [{"source": "guest", "mute": False}]
    # The engine's answer: the strip unmuted, and the banner goes.
    rig.strip_event(strip("guest", mute=False))
    assert not rig.banner.isVisible()


def test_a_reconnect_brings_it_back_and_a_drop_hides_it(rig, qtbot, monkeypatch):
    monkeypatch.setattr(engine_mod, "RETRY_MIN_MS", 20)
    rig.start(strip("mic", mute=True, muted_talking=talking()))
    assert rig.banner.isVisible()
    rig.sockets[-1].disconnected.emit()
    assert not rig.banner.isVisible(), "a closed connection says nothing about the mic"
    # The engine's back: its hello alone brings the banner back, no alert needed.
    qtbot.waitUntil(lambda: len(rig.sockets) == 2)
    rig.sockets[-1].connected.emit()
    rig.send({"event": "hello", "data": hello(strip("mic", mute=True, muted_talking=talking()))})
    assert rig.banner.isVisible() and rig.banner.lines == ["Mic (talking for 12s)"]


def test_an_older_engine_changes_nothing(rig):
    rig.start(strip("mic", mute=True), strip("music"))
    assert not rig.banner.isVisible()
    rig.strip_event(strip("mic", mute=True, volume=0.4))
    rig.send({"event": "audio.alert", "data": {"source": "mic", "alert": "battery-low"}})
    assert not rig.banner.isVisible()


def test_it_sits_under_the_lost_mic_banner(rig):
    layout = rig.bar.layout()
    widgets = [layout.itemAt(i).widget() for i in range(layout.count())]
    assert widgets.index(rig.banner) == widgets.index(rig.bar.mic_lost) + 1
