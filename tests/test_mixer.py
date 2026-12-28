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


def no_guest():
    """A show with a mic, two app strips and no guest send."""
    strips = [
        strip("mic", kind="pipewire-audio", input="ok"),
        strip("music", kind="app-audio", input="ok"),
        strip("discord", kind="app-audio", input="ok"),
    ]
    return hello(guest=None, strips=strips)


def test_a_guest_send_is_set_up_from_the_booth(rig):
    panel = rig.start(no_guest())
    h = panel.guest_help
    assert not panel.guest_bus.isVisibleTo(panel)
    assert ("discord", "guest") not in panel.routing.cells
    assert h.add.isVisibleTo(panel)
    assert "not the guest's own strip" in h.pick.text()
    # Only the mic to begin with: either app could be the guest.
    assert {s: b.isChecked() for s, b in h.choices.items()} == {
        "mic": True,
        "music": False,
        "discord": False,
    }
    h.choices["music"].setChecked(True)
    # Something else in the mixer changing leaves the ticks alone.
    rig.strip_event(strip("mic", kind="pipewire-audio", input="ok", volume=0.5))
    assert h.choices["music"].isChecked()

    h.add.click()
    assert rig.calls("edit.apply")[-1]["params"] == {
        "op": "add-guest",
        "guest": {"sends": {"mic": "post", "music": "post"}},
    }
    assert not h.add.isEnabled(), "not twice while the engine is at it"
    rig.reply("edit.apply", {"seq": 1, "change": {"seq": 1}})
    # The engine says the show changed, and the booth reads the mixer again.
    rig.send({"event": "scene.edited", "data": {"seq": 1}})
    rig.reply("audio.get", hello()["audio"])
    assert panel.guest_bus.isVisibleTo(panel)
    assert ("discord", "guest") in panel.routing.cells
    assert not h.add.isVisibleTo(panel)
    assert not h.choices_box.isVisibleTo(panel)
    assert "Castwright guest" in h.pick.text()


@pytest.mark.parametrize(
    ("error", "says"),
    [
        ("unknown variant `add-guest`, expected one of `set-item`", "too old"),
        ("there's a guest send already", "there's a guest send already"),
    ],
)
def test_a_guest_send_the_engine_refuses_says_why(rig, error, says):
    panel = rig.start(no_guest())
    h = panel.guest_help
    h.add.click()
    rig.send({"id": rig.calls("edit.apply")[-1]["id"], "error": {"message": error}})
    assert h.problem.isVisibleTo(panel)
    assert says in h.problem.text()
    assert h.add.isEnabled()


def test_a_guest_send_that_wasnt_saved_says_so(rig):
    panel = rig.start(no_guest())
    h = panel.guest_help
    h.add.click()
    rig.reply("edit.apply", {"seq": 1, "change": {"seq": 1, "save_error": "disk full"}})
    rig.send({"event": "scene.edited", "data": {"seq": 1}})
    rig.reply("audio.get", hello()["audio"])
    assert "not saved to the show file: disk full" in h.problem.text()
    assert h.problem.isVisibleTo(panel)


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


# ---- the engine audio API from castwright/castwright#773 ----


def new_hello(**audio):
    """A hello from an engine with #773: strips carry their `kind`."""
    h = hello(**audio)
    kinds = {"mic": "pipewire-audio", "music": "app-audio", "discord": "app-audio"}
    for s in h["audio"]["strips"]:
        s["kind"] = kinds[s["source"]]
    return h


def mix_push(rig, strips=None, **mix):
    m = {"buses": {}, "ducked_db": {}, "gate_open": {}}
    m.update(mix)
    rig.send({"event": "audio.meters", "data": {**(strips or {}), "@mix": m}})


def bus_event(rig, **bus):
    b = {
        "id": "stage",
        "name": "Stage",
        "device": "alsa_output.stage",
        "volume": 0.5,
        "mute": False,
        "peak_db": None,
    }
    b.update(bus)
    rig.send({"event": "audio.bus", "data": b})


def test_a_bus_fader_and_mute_go_to_the_engine(rig):
    mixer = rig.start(new_hello())
    row = mixer.bus_rows["stage"]
    assert row.fader.isEnabled() and row.mute.isEnabled()
    assert row.fader.toolTip() == ""
    for v in (60, 70):
        row.fader.setValue(v)
    rig.qtbot.waitUntil(lambda: bool(rig.calls("audio.bus.set")), timeout=1000)
    assert [c["params"] for c in rig.calls("audio.bus.set")] == [{"bus": "stage", "volume": 0.7}]
    # The engine's answer comes back to every client as `audio.bus`.
    bus_event(rig, volume=0.7)
    assert row.fader.value() == 70
    row.mute.click()
    assert rig.calls("audio.bus.set")[-1]["params"] == {"bus": "stage", "mute": True}
    bus_event(rig, volume=0.7, mute=True)
    assert row.mute.text() == "Muted"
    assert rig.engine.state["audio"]["buses"][0]["mute"] is True


def test_another_clients_bus_change_shows_without_an_echo(rig):
    mixer = rig.start(new_hello())
    row = mixer.bus_rows["stage"]
    bus_event(rig, volume=0.25, mute=True)
    assert row.fader.value() == 25
    assert row.mute.text() == "Muted"
    assert rig.calls("audio.bus.set") == []
    # While the fader's held, someone else's change doesn't pull it from under the mouse.
    row.fader.setSliderDown(True)
    row.fader.setValue(90)
    bus_event(rig, volume=0.4)
    assert row.fader.value() == 90
    row.fader.setSliderDown(False)
    rig.qtbot.waitUntil(lambda: bool(rig.calls("audio.bus.set")), timeout=1000)
    assert [c["params"] for c in rig.calls("audio.bus.set")] == [{"bus": "stage", "volume": 0.9}]
    # Its own answer lands without sending again.
    bus_event(rig, volume=0.9)
    rig.qtbot.wait(150)
    assert row.fader.value() == 90
    assert len(rig.calls("audio.bus.set")) == 1


def test_the_meter_push_draws_every_meter_and_mix_is_never_a_strip(rig):
    h = new_hello()
    h["audio"]["program"] = {"gain_db": 0, "short_term_lufs": None, "true_peak_db": None}
    h["audio"]["strips"][1]["ducking"] = {"triggers": ["mic"], "enabled": True}
    mixer = rig.start(h)
    mix_push(
        rig,
        {"mic": -12.0, "music": -30.0, "discord": None},
        program={
            "momentary_lufs": -15.1,
            "short_term_lufs": -14.6,
            "true_peak_db": -2.3,
            "auto_gain_db": 1.5,
            "limiter_db": -0.4,
        },
        buses={"stage": -30.0},
        monitor=-15.0,
        guest=None,
        ducked_db={"mic": 0.0, "music": 11.8},
    )
    assert "@mix" not in mixer.strips
    assert "@mix" not in rig.engine.state["meters"]
    assert set(mixer.strips) == {"mic", "music", "discord"}
    assert mixer.strips["mic"].meter.pct == db_to_pct(-12.0)
    assert mixer.bus_rows["stage"].meter.pct == 50
    assert mixer.monitor_bus.meter.pct == db_to_pct(-15.0)
    assert mixer.guest_bus.meter.pct == 0
    assert mixer.strips["music"].ducked.text() == "Ducking now −11.8 dB"  # noqa: RUF001
    assert mixer.program_row.isVisibleTo(mixer)
    assert mixer.program_row.meter.pct == db_to_pct(-2.3)
    assert mixer.program_row.readout.text() == (
        "−14.6 LUFS · peak −2.3 dBTP · limiter −0.4 dB"  # noqa: RUF001
    )
    # An `audio.get` answer's stale peaks don't win over the push.
    rig.strip_event(strip("music", kind="app-audio", ducking={"triggers": ["mic"]}, ducked_db=0))
    assert mixer.strips["music"].ducked.text() == "Ducking now −11.8 dB"  # noqa: RUF001
    assert mixer.bus_rows["stage"].meter.pct == 50


def test_with_the_meter_push_the_panel_stops_polling(rig):
    mixer = rig.start(new_hello())
    mix_push(rig)
    mixer._poll()
    rig.qtbot.wait(mixer_mod.POLL_MS + 200)
    assert rig.calls("audio.get") == []


def test_the_gate_says_whether_its_open(rig):
    h = new_hello()
    h["audio"]["strips"][0]["filters"] = [GATE]
    h["audio"]["strips"][0]["gate_open"] = False
    mixer = rig.start(h)
    w = mixer.strips["mic"]
    # From `audio.get` until the push says. (A new strip shows on the next event loop turn.)
    rig.qtbot.waitUntil(lambda: w.gate_state.isVisibleTo(mixer), timeout=1000)
    assert w.gate_state.text() == "Gate shut"
    assert w.meter.marks == [db_to_pct(-45), db_to_pct(-30)]
    mix_push(rig, {"mic": -20.0}, gate_open={"mic": True})
    assert w.gate_state.text() == "Gate open"
    assert w.gate_state.property("cwRole") == "accent"
    assert w.gate_state.accessibleDescription() == "open"
    mix_push(rig, {"mic": -60.0}, gate_open={"mic": False})
    assert w.gate_state.text() == "Gate shut"
    assert w.gate_state.property("cwRole") is None
    # No gate running (dropped, or none set): nothing to say.
    mix_push(rig, {"mic": -60.0})
    assert not w.gate_state.isVisibleTo(mixer)
    # A strip with no gate never shows it.
    assert not mixer.strips["music"].gate_state.isVisibleTo(mixer)


def test_strip_kind_says_which_strips_are_voices(rig):
    h = new_hello()
    h["audio"]["strips"][2]["kind"] = "pipewire-audio"
    mixer = rig.start(h)
    # No need to read the config for it.
    assert rig.calls("edit.config") == []
    assert mixer.is_voice("mic")
    assert mixer.is_voice("discord")
    assert not mixer.is_voice("music")


def test_an_older_engine_keeps_buses_read_only_and_polls(rig, mixer):
    # No `kind` on strips, no `@mix` in the push: an engine from before #773.
    rig.send({"event": "audio.meters", "data": {"mic": -20.0}})
    row = mixer.bus_rows["stage"]
    assert not row.fader.isEnabled() and not row.mute.isEnabled()
    assert "update the engine" in row.fader.toolTip()
    assert mixer.strips["mic"].meter.pct == db_to_pct(-20.0)
    assert not mixer.strips["mic"].gate_state.isVisibleTo(mixer)
    assert rig.calls("edit.config")
    rig.qtbot.waitUntil(lambda: bool(rig.calls("audio.get")), timeout=2000)


def test_the_first_mix_push_makes_the_buses_editable(rig, mixer):
    row = mixer.bus_rows["stage"]
    assert not row.fader.isEnabled()
    mix_push(rig, {"mic": -20.0})
    assert row.fader.isEnabled() and row.mute.isEnabled()


def test_an_engine_without_bus_set_goes_back_to_read_only(rig):
    mixer = rig.start(new_hello())
    row = mixer.bus_rows["stage"]
    row.mute.click()
    call = rig.calls("audio.bus.set")[-1]
    rig.send({"id": call["id"], "error": {"code": 404, "message": "no method `audio.bus.set`"}})
    assert not row.fader.isEnabled() and not row.mute.isEnabled()
    assert "update the engine" in row.mute.toolTip()
    assert row.mute.text() == "Mute"
    # A new connection asks again. An unknown bus is a 404 too, but not a missing method:
    # the faders stay.
    rig.send({"event": "hello", "data": new_hello()})
    row = mixer.bus_rows["stage"]
    assert row.fader.isEnabled()
    row.mute.click()
    call = rig.calls("audio.bus.set")[-1]
    rig.send({"id": call["id"], "error": {"code": 404, "message": "no bus `stage`"}})
    assert row.fader.isEnabled()
