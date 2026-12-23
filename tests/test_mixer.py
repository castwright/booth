"""The mixer's headphones, buses, guest send, routing, ducking and filter chains, against a fake
engine connection."""

import json

import pytest

from castwright_booth.connection import Connection
from castwright_booth.engine import Engine
from castwright_booth.panels import MixerPanel
from castwright_booth.panels import mixer as mixer_mod
from castwright_booth.panels.format import db_to_pct
from castwright_booth.panels.mixer_buses import COSTREAM_DOC
from conftest import FakeSocket

GATE = {"type": "noise-gate", "open_db": -30, "close_db": -45}
KINDS = [
    {
        "type": "noise-gate",
        "about": "Mute the strip between sentences.",
        "params": [
            {"name": "open_db", "kind": "number", "default": -40, "min": -80, "max": 0},
            {"name": "close_db", "kind": "number", "default": -48, "min": -80, "max": 0},
        ],
    },
    {
        "type": "noise-suppression",
        "about": "RNNoise.",
        "params": [
            {"name": "voice_threshold", "kind": "number", "default": 0, "min": 0, "max": 1},
        ],
    },
]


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


def hello(**audio):
    a = {
        "strips": [
            strip("mic", input="ok", sends={"guest": "post"}),
            strip("music", monitor="monitor-and-output", sends={"guest": "post"}),
            strip("discord", input="ok"),
        ],
        "buses": [
            {
                "id": "stage",
                "name": "Stage",
                "device": "alsa_output.stage",
                "volume": 0.5,
                "mute": False,
                "peak_db": None,
            }
        ],
        "monitor": {"device": "phones", "volume": 0.8, "mute": False, "peak_db": None},
        "guest": {"device": "castwright-guest", "volume": 1.0, "mute": False, "peak_db": None},
    }
    a.update(audio)
    return {
        "catalog": {
            "scenes": [],
            "units": [
                {"id": "mic", "name": "Mic", "role": "source"},
                {"id": "music", "name": "Music", "role": "source"},
                {"id": "discord", "name": "Discord", "role": "source"},
            ],
        },
        "program": {"scene": None, "scenes": []},
        "live": {"live": False},
        "audio": a,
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

    def start(self, h=None):
        panel = MixerPanel()
        panel.confirm = lambda _t, _x: True
        self.qtbot.addWidget(panel)
        panel.resize(480, 900)
        panel.show()
        panel.set_engine(self.engine)
        self.engine.start()
        self.sockets[-1].connected.emit()
        self.send({"event": "hello", "data": json.loads(json.dumps(h or hello()))})
        return panel

    def send(self, m):
        self.sockets[-1].textMessageReceived.emit(json.dumps(m))

    def calls(self, method=None):
        got = [json.loads(x) for x in self.sockets[-1].sent]
        return [c for c in got if method is None or c["method"] == method]

    def reply(self, method, result):
        self.send({"id": self.calls(method)[-1]["id"], "result": result})

    def strip_event(self, s):
        self.send({"event": "audio.strip", "data": s})


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def mixer(rig):
    return rig.start()


# ---- headphones (#110) ----


def test_each_strip_shows_its_monitor_mode(mixer):
    mic, music = mixer.strips["mic"], mixer.strips["music"]
    assert mic.monitor.text() == "Phones off"
    assert mic.monitor.property("cwRole") is None
    assert music.monitor.text() == "Phones + stream"
    assert music.monitor.property("cwRole") == "accent"
    assert music.mode_actions["monitor-and-output"].isChecked()


def test_picking_a_mode_goes_to_the_engine(rig, mixer):
    mixer.strips["music"].mode_actions["monitor-only"].trigger()
    assert rig.calls("audio.monitor.mode")[-1]["params"] == {
        "source": "music",
        "mode": "monitor-only",
    }
    rig.strip_event(strip("music", monitor="monitor-only"))
    assert mixer.strips["music"].monitor.text() == "Phones only"
    # Off the stream is the one to notice.
    assert mixer.strips["music"].monitor.property("cwRole") == "danger"


def test_hearing_your_own_mic_is_a_deliberate_choice(rig, mixer):
    asked = []
    mixer.confirm = lambda title, text: asked.append(text) or False
    rig.reply(
        "edit.config",
        {
            "sources": [
                {"id": "mic", "kind": "pipewire-audio"},
                {"id": "music", "kind": "app-audio"},
            ]
        },
    )
    mixer.strips["mic"].mode_actions["monitor-and-output"].trigger()
    assert len(asked) == 1 and "Mic" in asked[0]
    assert rig.calls("audio.monitor.mode") == []
    assert mixer.strips["mic"].monitor.text() == "Phones off"
    # Said yes: it goes.
    mixer.confirm = lambda _t, _x: True
    mixer.strips["mic"].mode_actions["monitor-and-output"].trigger()
    assert rig.calls("audio.monitor.mode")[-1]["params"]["source"] == "mic"
    # Not a voice: no question.
    mixer.confirm = lambda _t, _x: pytest.fail("asked about music")
    mixer.strips["music"].mode_actions["monitor-only"].trigger()
    # Turning it off never asks either.
    mixer.strips["mic"].mode = "monitor-and-output"
    mixer.strips["mic"].mode_actions["off"].trigger()
    assert rig.calls("audio.monitor.mode")[-1]["params"] == {"source": "mic", "mode": "off"}


def test_before_the_kinds_are_known_an_input_counts_as_a_voice(rig, mixer):
    assert mixer.is_voice("mic")
    assert not mixer.is_voice("music")


def test_the_headphone_picker_lists_outputs(rig, mixer):
    rig.reply(
        "audio.devices",
        {
            "devices": [
                {"kind": "system", "node": "@DEFAULT_MONITOR@", "name": "System audio"},
                {"kind": "input", "node": "mic.node", "name": "USB mic"},
                {"kind": "output", "node": "phones", "name": "EarPods"},
                {"kind": "output", "node": "speakers", "name": "Speakers"},
                {"kind": "app", "name": "Spotify", "app": "spotify"},
            ]
        },
    )
    combo = mixer.device.combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "Plays nowhere",
        "EarPods",
        "Speakers",
    ]
    assert combo.currentText() == "EarPods"
    combo.activated.emit(2)
    assert rig.calls("audio.monitor.set")[-1]["params"] == {"device": "speakers"}
    combo.activated.emit(0)
    assert rig.calls("audio.monitor.set")[-1]["params"] == {"device": None}


def test_a_device_that_isnt_listed_is_kept(rig, mixer):
    rig.reply("audio.devices", {"devices": []})
    assert mixer.device.combo.currentText() == "phones (not listed)"


def test_headphone_level_mute_and_meter(rig, mixer):
    bus = mixer.monitor_bus
    assert bus.fader.value() == 80
    for v in (70, 60):
        bus.fader.setValue(v)
    rig.qtbot.waitUntil(lambda: bool(rig.calls("audio.monitor.set")), timeout=1000)
    assert [c["params"] for c in rig.calls("audio.monitor.set")] == [{"volume": 0.6}]
    bus.mute.click()
    assert rig.calls("audio.monitor.set")[-1]["params"] == {"mute": True}
    rig.send(
        {
            "event": "audio.monitor",
            "data": {"device": "phones", "volume": 0.6, "mute": True, "peak_db": -30},
        }
    )
    assert bus.mute.text() == "Muted"
    assert bus.meter.pct == 50


def test_an_engine_without_headphones_shows_no_section(rig):
    h = hello()
    for k in ("monitor", "guest", "buses"):
        h["audio"].pop(k)
    panel = rig.start(h)
    assert not panel.monitor_box.isVisibleTo(panel)
    assert not panel.guest_help.isVisibleTo(panel)
    assert not panel.routing_box.isVisibleTo(panel)


# ---- buses and the guest send (#112) ----


def test_a_bus_shows_its_level_and_meter_but_cant_be_changed(rig, mixer):
    row = mixer.bus_rows["stage"]
    assert row.name.text() == "Stage"
    assert row.where.text() == "Plays on alsa_output.stage"
    assert row.fader.value() == 50
    assert not row.fader.isEnabled()
    assert not row.mute.isEnabled()


def test_the_bus_meters_and_ducking_are_read_again(rig, mixer):
    rig.qtbot.waitUntil(lambda: bool(rig.calls("audio.get")), timeout=2000)
    h = hello()
    h["audio"]["buses"][0]["peak_db"] = -30
    h["audio"]["guest"]["peak_db"] = -15
    h["audio"]["strips"][1]["ducking"] = {"triggers": ["mic"], "enabled": True}
    h["audio"]["strips"][1]["ducked_db"] = 8.04
    rig.reply("audio.get", h["audio"])
    assert mixer.bus_rows["stage"].meter.pct == 50
    assert mixer.guest_bus.meter.pct == db_to_pct(-15)
    assert mixer.strips["music"].ducked.text() == "Ducking now −8.0 dB"  # noqa: RUF001
    # One read at a time.
    n = len(rig.calls("audio.get"))
    mixer._polling = True
    mixer._poll()
    assert len(rig.calls("audio.get")) == n


def test_nothing_to_meter_means_no_polling(rig):
    h = hello()
    for k in ("monitor", "guest", "buses"):
        h["audio"].pop(k)
    panel = rig.start(h)
    panel._poll()
    assert rig.calls("audio.get") == []


def test_the_guest_send_level_and_mute(rig, mixer):
    g = mixer.guest_bus
    assert g.isVisibleTo(mixer)
    g.fader.setValue(50)
    rig.qtbot.waitUntil(lambda: bool(rig.calls("audio.guest.set")), timeout=1000)
    assert rig.calls("audio.guest.set")[-1]["params"] == {"volume": 0.5}
    g.mute.click()
    assert rig.calls("audio.guest.set")[-1]["params"] == {"mute": True}
    rig.send(
        {
            "event": "audio.guest",
            "data": {"device": "castwright-guest", "volume": 0.5, "mute": True, "peak_db": None},
        }
    )
    assert g.mute.text() == "Muted"


def test_the_guest_helper_names_the_mic_and_who_is_left_out(mixer):
    h = mixer.guest_help
    assert "Castwright guest" in h.pick.text()
    assert "castwright-guest" in h.pick.text()
    assert h.left_out.text() == "Left out of the guest send: Discord"
    assert COSTREAM_DOC in h.doc.text()


def test_no_guest_send_says_how_to_add_one(rig):
    panel = rig.start(hello(guest=None))
    assert not panel.guest_bus.isVisibleTo(panel)
    assert "[audio.guest]" in panel.guest_help.pick.text()
    assert ("discord", "guest") not in panel.routing.cells


def test_the_routing_grid_shows_and_sets_sends(rig, mixer):
    cells = mixer.routing.cells
    assert cells[("mic", "guest")].currentText() == "Post"
    # The mix-minus: the guest's own strip reads "Left out", picked out.
    assert cells[("discord", "guest")].currentText() == "Left out"
    assert cells[("discord", "guest")].property("cwRole") == "accent"
    assert cells[("mic", "stage")].currentText() == "—"
    stage = cells[("mic", "stage")]
    stage.activated.emit(stage.findData("pre"))
    assert rig.calls("audio.set")[-1]["params"] == {"source": "mic", "sends": {"stage": "pre"}}
    g = cells[("music", "guest")]
    g.activated.emit(g.findData(None))
    assert rig.calls("audio.set")[-1]["params"] == {"source": "music", "sends": {"guest": None}}
    # The engine's answer moves the grid; the same cells stay.
    before = cells[("mic", "stage")]
    rig.strip_event(strip("mic", input="ok", sends={"guest": "post", "stage": "pre"}))
    assert mixer.routing.cells[("mic", "stage")] is before
    assert before.currentText() == "Pre"


# ---- ducking (#112) ----


def test_ducking_toggle_and_indicator(rig, mixer):
    music = mixer.strips["music"]
    assert not music.duck_on.isVisibleTo(mixer)
    rig.strip_event(
        strip(
            "music",
            monitor="monitor-and-output",
            ducking={"triggers": ["mic"], "enabled": True},
            ducked_db=11.5,
        )
    )
    assert music.duck_on.isVisibleTo(mixer)
    assert music.duck_on.text() == "Duck on"
    assert music.ducked.text() == "Ducking now −11.5 dB"  # noqa: RUF001
    music.duck_on.click()
    assert rig.calls("audio.duck")[-1]["params"] == {"source": "music", "enabled": False}
    rig.strip_event(strip("music", ducking={"triggers": ["mic"], "enabled": False}, ducked_db=0.0))
    assert music.duck_on.text() == "Duck off"
    assert not music.ducked.isVisibleTo(mixer)


def test_the_ducking_editor_sends_whole_settings(rig, mixer):
    mixer.open_ducking("music")
    dlg = mixer.ducking_dialogs["music"]
    assert set(dlg.triggers) == {"mic", "discord"}
    assert not dlg.clear.isEnabled()
    dlg.save.click()
    assert dlg.message.text().startswith("Pick at least one")
    assert rig.calls("audio.set") == []
    dlg.triggers["mic"].setChecked(True)
    dlg.triggers["discord"].setChecked(True)
    dlg.fields["amount_db"].setValue(18)
    dlg.save.click()
    assert rig.calls("audio.set")[-1]["params"] == {
        "source": "music",
        "ducking": {
            "triggers": ["mic", "discord"],
            "enabled": True,
            "amount_db": 18,
            "threshold_db": -40,
            "attack_ms": 100,
            "hold_ms": 500,
            "release_ms": 800,
        },
    }


def test_the_ducking_editor_reads_and_clears(rig, mixer):
    rig.strip_event(
        strip("music", ducking={"triggers": ["discord"], "enabled": False, "amount_db": 6})
    )
    mixer.open_ducking("music")
    dlg = mixer.ducking_dialogs["music"]
    assert dlg.triggers["discord"].isChecked() and not dlg.triggers["mic"].isChecked()
    assert dlg.fields["amount_db"].value() == 6
    assert dlg.fields["release_ms"].value() == 800
    assert not dlg.enabled.isChecked()
    dlg.clear.click()
    assert rig.calls("audio.set")[-1]["params"] == {"source": "music", "ducking": None}


# ---- filters (#111) ----


def open_filters(rig, mixer, source="mic"):
    mixer.open_filters(source)
    rig.reply("audio.filters", {"filters": KINDS})
    return mixer.filter_dialogs[source]


def test_adding_a_filter_takes_the_engines_defaults(rig, mixer):
    dlg = open_filters(rig, mixer)
    assert [dlg.pick.itemText(i) for i in range(dlg.pick.count())] == [
        "Noise gate",
        "Noise suppression",
    ]
    dlg.add_filter("noise-gate")
    assert rig.calls("audio.set")[-1]["params"] == {
        "source": "mic",
        "filters": [{"type": "noise-gate", "open_db": -40, "close_db": -48}],
    }
    # The kinds are asked once.
    mixer.open_filters("music")
    assert len(rig.calls("audio.filters")) == 1


def test_the_chain_follows_the_engine_and_edits_through_it(rig, mixer):
    dlg = open_filters(rig, mixer)
    rig.strip_event(strip("mic", input="ok", filters=[{"type": "noise-suppression"}, GATE]))
    assert dlg.findChild(type(dlg.pick), "filter-add-kind") is not None
    gate_on = dlg.findChild(mixer_mod.QWidget, "filter-on-1-on")
    assert gate_on.text() == "Noise gate" and gate_on.isChecked()
    # Switch the gate off: kept, with its settings.
    gate_on.setChecked(False)
    assert rig.calls("audio.set")[-1]["params"] == {
        "source": "mic",
        "filters": [{"type": "noise-suppression"}],
        "filters_off": [GATE],
    }
    # Move it earlier.
    dlg.findChild(mixer_mod.QPushButton, "filter-on-1-earlier").click()
    assert rig.calls("audio.set")[-1]["params"]["filters"] == [GATE, {"type": "noise-suppression"}]
    # Change a setting; out of range is clamped.
    edit = dlg.findChild(mixer_mod.QWidget, "filter-on-1-open_db")
    edit.setText("5")
    edit.editingFinished.emit()
    assert rig.calls("audio.set")[-1]["params"]["filters"][1]["open_db"] == 0
    edit.setText("loud")
    edit.editingFinished.emit()
    assert "wants a number" in dlg.message.text()
    assert mixer.strips["mic"].filters.text() == "Filters · 2"


def test_a_dropped_filter_warns_on_the_strip(rig, mixer):
    dlg = open_filters(rig, mixer)
    rig.strip_event(
        strip(
            "mic",
            input="ok",
            filters=[{"type": "noise-suppression"}],
            filters_dropped=["noise-suppression: not installed"],
        )
    )
    w = mixer.strips["mic"]
    assert w.warning.isVisibleTo(mixer)
    assert "noise-suppression: not installed" in w.warning.text()
    assert w.filters.property("cwRole") == "danger"
    assert "not installed" in dlg.dropped.text()


def test_the_gate_shows_its_levels_on_the_meter(rig, mixer):
    w = mixer.strips["mic"]
    assert w.meter.marks == []
    rig.strip_event(strip("mic", input="ok", filters=[GATE]))
    assert w.meter.marks == [db_to_pct(-45), db_to_pct(-30)]
    assert "opens above -30" in w.meter.toolTip()
    w.meter.set_pct(70)
    mixer.grab()
    # A switched-off gate draws nothing.
    rig.strip_event(strip("mic", input="ok", filters_off=[GATE]))
    assert w.meter.marks == []


def test_the_engine_keeps_monitor_and_guest_events(rig, mixer):
    rig.send({"event": "audio.program", "data": {"gain_db": 6}})
    assert rig.engine.state["audio"]["program"] == {"gain_db": 6}
