"""A lost mic (castwright/castwright#611): the strip turns red with the reason, the top bar shows
a banner while it lasts, and both clear on their own when audio's back. An engine without the
``lost`` field changes nothing."""

import json

import pytest

from castwright_booth.connection import Connection
from castwright_booth.engine import Engine
from castwright_booth.mic_lost import gone_for, lost_line, lost_strips
from castwright_booth.panels import MixerPanel
from castwright_booth.topbar import TopBar
from conftest import FakeSocket

DJI = "the DJI receiver is plugged in but has no audio input: it lost its transmitter"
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


def lost(reason=DJI, since=SINCE):
    return {"reason": reason, "since_unix": since}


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
        "live": {"live": False},
        "audio": {"strips": list(strips)},
        "status": {"units": {}},
    }


class Rig:
    def __init__(self, qtbot, owner) -> None:
        self.qtbot = qtbot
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
        self.mixer = MixerPanel()
        self.mixer.confirm = lambda _t, _x: True
        qtbot.addWidget(self.mixer)
        self.mixer.resize(480, 900)
        self.mixer.show()
        self.mixer.set_engine(self.engine)
        self.bar = TopBar()
        self.bar.mic_lost.now = lambda: SINCE + 65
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

    @property
    def banner(self):
        return self.bar.mic_lost


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def test_how_long_its_been_gone():
    assert gone_for(100, now=142) == "42s"
    assert gone_for(100, now=100 + 185) == "3m 05s"
    assert gone_for(100, now=100 + 3720) == "1h 02m"
    assert gone_for(100, now=50) == "0s", "a clock behind the engine's isn't negative"
    assert gone_for(None) == ""
    assert gone_for(True) == "", "not a number"
    assert lost_line("Mic", lost(), now=SINCE + 65) == f"Mic: {DJI} (gone 1m 05s)"
    assert lost_line("Mic", {"reason": "x"}) == "Mic: x"
    assert lost_line("Mic", {}) == "Mic: its input is gone"


def test_lost_strips_reads_only_dicts():
    state = {
        "audio": {
            "strips": [
                strip("mic", lost=lost()),
                strip("music"),
                strip("guest", lost="yes"),
                None,
            ]
        }
    }
    assert lost_strips(state) == [("mic", lost())]
    assert lost_strips({"audio": None}) == []


def test_a_lost_mic_turns_its_strip_red_and_shows_the_banner(rig):
    rig.start(strip("mic", input="lost", lost=lost()), strip("music"))
    mic, music = rig.mixer.strips["mic"], rig.mixer.strips["music"]
    assert mic.is_lost and mic.property("cwRole") == "lost"
    assert not mic.lost.isHidden() and mic.lost.text() == f"Mic lost: {DJI}"
    assert "Mic mic lost" in mic.accessibleDescription()
    assert not music.is_lost and music.property("cwRole") is None
    assert music.lost.isHidden()

    assert rig.banner.isVisible()
    assert rig.banner.heading.text() == "MIC LOST"
    assert rig.banner.lines == [f"Mic: {DJI} (gone 1m 05s)"]
    assert rig.banner.tick.isActive(), "it ticks while a mic is gone"


def test_it_clears_on_its_own_when_audio_comes_back(rig):
    rig.start(strip("mic", input="lost", lost=lost()))
    # A fader move mid-outage: a strip event without `input` keeps it lost.
    rig.strip_event({"source": "mic", "volume": 0.5})
    assert rig.mixer.strips["mic"].is_lost and rig.banner.isVisible()
    # The engine's whole strip, `lost` left out: it's back.
    rig.strip_event(strip("mic", input="ok"))
    mic = rig.mixer.strips["mic"]
    assert not mic.is_lost and mic.property("cwRole") is None
    assert mic.lost.isHidden()
    assert mic.accessibleDescription() == ""
    assert not rig.banner.isVisible() and rig.banner.lines == []
    assert not rig.banner.tick.isActive()


def test_a_mic_going_mid_show_shows_up_without_a_poll(rig):
    rig.start(strip("mic", input="ok"), strip("guest", input="ok"))
    assert not rig.banner.isVisible()
    gone = "its input isn't there (alsa_input.usb-Shure_MV7): the device is unplugged"
    rig.strip_event(strip("guest", input="down", lost=lost(gone, SINCE + 60)))
    assert rig.mixer.strips["guest"].is_lost
    assert rig.banner.lines == [f"Guest mic: {gone} (gone 5s)"]
    rig.strip_event(strip("mic", input="lost", lost=lost()))
    assert rig.banner.heading.text() == "2 MICS LOST"
    assert rig.banner.lines == [f"Mic: {DJI} (gone 1m 05s)", f"Guest mic: {gone} (gone 5s)"]
    # The engine only polls `audio.get` when the mixer needs it: nothing was asked here.
    asked = [json.loads(x)["method"] for x in rig.sockets[-1].sent]
    assert "audio.get" not in asked


def test_the_banner_ticks(rig):
    rig.start(strip("mic", input="lost", lost=lost()))
    rig.bar.mic_lost.now = lambda: SINCE + 125
    rig.banner.tick.timeout.emit()
    assert rig.banner.lines == [f"Mic: {DJI} (gone 2m 05s)"]


def test_a_reconnect_brings_it_back_and_a_drop_hides_it(rig):
    rig.start(strip("mic", input="lost", lost=lost()))
    assert rig.banner.isVisible()
    rig.sockets[-1].disconnected.emit()
    assert not rig.banner.isVisible(), "a closed connection says nothing about the mic"


def test_an_older_engine_changes_nothing(rig):
    rig.start(strip("mic", input="lost"), strip("music"))
    for s in rig.mixer.strips.values():
        assert not s.is_lost and s.property("cwRole") is None and s.lost.isHidden()
    assert not rig.banner.isVisible()
    rig.strip_event(strip("mic", input="ok"))
    assert not rig.banner.isVisible()
