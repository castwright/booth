"""The built-in panels against a fake engine: scenes, mixer, sources, destinations, stats."""

import json
import math
import time

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

from castwright_booth.connection import Connection
from castwright_booth.engine import Engine
from castwright_booth.panels import (
    FACTORIES,
    HealthPanel,
    MixerPanel,
    ScenesPanel,
    StatsPanel,
    make_panel,
)
from castwright_booth.panels import mixer as mixer_mod
from castwright_booth.panels.base import current_theme
from castwright_booth.panels.format import clock, db_to_pct, unit_meta, vol_db
from castwright_booth.theme import QtTheme
from castwright_booth.window import MainWindow
from conftest import FakeSocket

HELLO = {
    "catalog": {
        "scenes": [{"id": "cam", "name": "Camera"}, {"id": "brb", "name": "Be right back"}],
        "units": [
            {"id": "mic", "name": "Microphone", "role": "source"},
            {"id": "webcam", "name": "Webcam", "role": "source"},
            {"id": "twitch", "name": "Twitch", "role": "output"},
            {"id": "rec", "name": "Recording", "role": "recording"},
            {"id": "enc", "name": "H.264 encoder", "role": "encoder"},
        ],
    },
    "program": {"scene": "cam", "scenes": ["cam", "brb"]},
    "live": {"live": False},
    "audio": {
        "strips": [
            {"source": "mic", "volume": 1.0, "mute": False},
            {"source": "webcam", "volume": 0.5, "mute": True},
        ]
    },
    "status": {
        "units": {
            "mic": {"state": "live", "fps": 0},
            "webcam": {
                "state": "offline",
                "reason": "Device busy (gstv4l2src.c:123)",
                "retry_in_ms": 2500,
                "restarts": 2,
            },
            "program": {"state": "live", "fps": 30.0},
        },
        "stats": {"cpu_percent": 12.6, "vram_used_mib": 3072, "vram_total_mib": 8192},
    },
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

    def start(self, panel, hello=None):
        self.qtbot.addWidget(panel)
        panel.resize(420, 400)
        panel.show()
        panel.set_engine(self.engine)
        self.engine.start()
        self.sockets[-1].connected.emit()
        self.send({"event": "hello", "data": json.loads(json.dumps(hello or HELLO))})
        return panel

    def send(self, m):
        self.sockets[-1].textMessageReceived.emit(json.dumps(m))

    def calls(self, method=None):
        got = [json.loads(x) for x in self.sockets[-1].sent]
        return [c for c in got if method is None or c["method"] == method]

    def reply(self, method, result=None, error=None, code=409):
        c = self.calls(method)[-1]
        m = {"id": c["id"]}
        if error:
            m["error"] = {"code": code, "message": error}
        else:
            m["result"] = result
        self.send(m)

    def restart(self, hello=None):
        """The engine goes away and comes back with a fresh hello."""
        self.sockets[-1].disconnected.emit()
        self.qtbot.waitUntil(lambda: len(self.sockets) == 2, timeout=3000)
        self.sockets[-1].connected.emit()
        self.send({"event": "hello", "data": json.loads(json.dumps(hello or HELLO))})


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def scenes(rig, settings):
    return rig.start(ScenesPanel(settings))


# ---- format ----


def test_format_matches_the_tauri_desk():
    assert clock(3725.9) == "1:02:05"
    assert db_to_pct(None) == 0
    assert db_to_pct(-60) == 0
    assert db_to_pct(-30) == 50
    assert db_to_pct(3) == 100
    assert vol_db(0) == "−∞ dB"  # noqa: RUF001
    assert vol_db(1) == "0.0 dB"
    assert vol_db(2) == "6.0 dB"
    assert unit_meta(None, "source") == ""
    assert (
        unit_meta(
            {"state": "offline", "reason": "No route (gst)", "retry_in_ms": 1200, "restarts": 1},
            "output",
        )
        == "No route · retry in 2 s · 1 reconnect"
    )
    assert (
        unit_meta({"state": "live", "kbps": 6000.5, "backlog_ms": 120}, "output")
        == "6,001 kbps · 120 ms queued"
    )
    # Encoders count audio and video packets together: no frame rate for them.
    assert unit_meta({"state": "live", "fps": 90}, "encoder") == ""
    assert unit_meta({"state": "live", "fps": 29.97, "down_for_ms": 4500}, "source") == (
        "30 fps · down 5 s"
    )


def test_the_factory_makes_the_built_in_panels(settings):
    assert set(FACTORIES) == {
        *("scenes", "mixer", "sources", "destinations", "stats", "hitlist", "totals"),
        *("credits", "polls", "predictions", "treats", "accounts", "chat", "radio"),
        "uploads",
    }
    assert make_panel("preview", settings) is None
    assert make_panel("editor", settings) is None


# ---- scenes ----


def scene_texts(panel):
    return [b.shown_name() for b in panel.buttons.values()]


def test_scenes_lists_the_program_and_marks_pgm(scenes):
    assert scene_texts(scenes) == ["PGM Camera", "Be right back"]
    assert scenes.buttons["cam"].property("cwRole") == "danger"
    assert scenes.buttons["brb"].property("cwRole") is None
    assert not scenes.empty.isVisible()


def test_scene_names_show_before_any_still(scenes):
    # No stills from this engine yet: an empty frame, and the name under it.
    for sid, b in scenes.buttons.items():
        thumb = b.thumb.height() if b.thumb.isVisibleTo(b) else 0
        assert b.sizeHint().height() >= thumb + b.name.fontMetrics().height()
        assert b.name.full == {"cam": "Camera", "brb": "Be right back"}[sid]


def test_a_cut_switches_and_shows_pending_until_answered(rig, scenes):
    scenes.buttons["brb"].click()
    assert rig.calls("program.switch")[-1]["params"] == {"scene": "brb"}
    assert scenes.buttons["brb"].property("cwRole") == "accent"
    rig.reply("program.switch", {"scene": "brb"})
    assert scene_texts(scenes) == ["Camera", "PGM Be right back"]
    assert scenes.buttons["brb"].property("cwRole") == "danger"
    # The program scene is already on air: clicking it sends nothing.
    scenes.buttons["brb"].click()
    assert len(rig.calls("program.switch")) == 1


def test_a_fade_is_sent_and_remembered(rig, settings, scenes):
    scenes.transition_buttons["fade"].click()
    scenes.buttons["brb"].click()
    assert rig.calls("program.switch")[-1]["params"] == {
        "scene": "brb",
        "transition": "fade",
        "duration_ms": 300,
    }
    assert QSettings(settings.fileName(), QSettings.Format.IniFormat).value(
        "scenes/transition"
    ) == ("fade")
    again = ScenesPanel(settings)
    rig.qtbot.addWidget(again)
    assert again.transition == "fade"
    assert again.transition_buttons["fade"].isChecked()


def test_a_failed_switch_says_why(rig, scenes):
    scenes.buttons["brb"].click()
    rig.reply("program.switch", error="no such scene")
    assert scenes.error.text() == "Couldn't switch: no such scene"
    assert scenes.error.isVisible()
    assert scenes.buttons["brb"].property("cwRole") is None


def test_scenes_follow_the_program_event(rig, scenes):
    rig.send({"event": "program.scene", "data": {"scene": "brb"}})
    assert scenes.buttons["brb"].shown_name() == "PGM Be right back"


def test_no_program_says_so(rig, settings):
    panel = rig.start(ScenesPanel(settings), dict(HELLO, program=None))
    assert panel.empty.isVisible()
    assert panel.buttons == {}


def test_the_grid_reflows_with_the_width(rig, settings):
    hello = dict(HELLO, program={"scene": "a", "scenes": list("abcdefg")})
    panel = rig.start(ScenesPanel(settings), hello)
    panel.resize(700, 400)
    rig.qtbot.waitUntil(lambda: panel._columns >= 4)
    panel.resize(200, 400)
    rig.qtbot.waitUntil(lambda: panel._columns == 1)


# ---- mixer ----


@pytest.fixture
def mixer(rig):
    return rig.start(MixerPanel())


def test_the_mixer_shows_each_strip(mixer):
    mic, cam = mixer.strips["mic"], mixer.strips["webcam"]
    assert mic.name.text() == "Microphone"
    assert mic.mute.text() == "Mute"
    assert mixer_mod.fader_to_volume(mic.fader.value()) == 1.0
    assert mic.db.text() == "0.0 dB"
    assert cam.mute.text() == "Muted"
    assert cam.mute.property("cwRole") == "danger"
    assert cam.fader.value() == mixer_mod.volume_to_fader(0.5)
    assert cam.db.text() == "-6.0 dB"


def test_mute_toggles_through_the_engine(rig, mixer):
    mixer.strips["mic"].mute.click()
    assert rig.calls("audio.set")[-1]["params"] == {"source": "mic", "mute": True}
    rig.send({"event": "audio.strip", "data": {"source": "mic", "mute": True}})
    assert mixer.strips["mic"].mute.text() == "Muted"
    mixer.strips["mic"].mute.click()
    assert rig.calls("audio.set")[-1]["params"] == {"source": "mic", "mute": False}


def test_a_fader_move_is_sent_once_it_settles(rig, mixer, monkeypatch):
    fader = mixer.strips["mic"].fader
    for v in (80, 78, 75):  # 0.5 dB a step down from unity
        fader.setValue(v)
    assert mixer.strips["mic"].db.text() == "-3.0 dB"
    assert rig.calls("audio.set") == []
    rig.qtbot.waitUntil(lambda: bool(rig.calls("audio.set")), timeout=1000)
    assert [c["params"] for c in rig.calls("audio.set")] == [{"source": "mic", "volume": 0.7079}]


def test_the_fader_moves_in_db(rig, mixer, qtbot):
    # Background levels get room on the fader, not the first click (booth#125).
    def db(pos):
        v = mixer_mod.fader_to_volume(pos)
        return -math.inf if v <= 0 else 20 * math.log10(v)

    positions = [db(p) for p in range(mixer_mod.FADER_MAX + 1)]
    assert positions[0] == -math.inf
    assert positions == sorted(positions)
    assert round(positions[1]) == -60 and round(positions[-1]) == 6
    # Every level from -50 to +6 dB is within 1 dB of a step, and the arrow keys take each step.
    for want in range(-50, 7):
        assert min(abs(d - want) for d in positions[1:]) <= 1
    # Steps are finer near unity than near the bottom.
    assert positions[2] - positions[1] == pytest.approx(1, abs=0.01)
    unity = mixer_mod.volume_to_fader(1.0)
    assert positions[unity] - positions[unity - 1] == pytest.approx(0.5, abs=0.01)
    fader = mixer.strips["mic"].fader
    fader.setFocus()
    before = fader.value()
    qtbot.keyClick(fader, Qt.Key.Key_Left)
    assert fader.value() == before - 1
    assert mixer.strips["mic"].db.text() == "-0.5 dB"
    # A strip the engine sets at 0.01 or 0.03 sits at -40 or -30 dB, well up the travel.
    for v, want in ((0.01, -40), (0.03, -30)):
        rig.send({"event": "audio.strip", "data": {"source": "webcam", "volume": v}})
        pos = mixer.strips["webcam"].fader.value()
        assert round(db(pos)) == want
        assert pos > mixer_mod.FADER_MAX // 5


def test_a_held_fader_is_left_alone(rig, mixer):
    fader = mixer.strips["mic"].fader
    fader.setSliderDown(True)
    fader.setValue(40)
    rig.send({"event": "audio.strip", "data": {"source": "mic", "volume": 1.0, "mute": True}})
    assert fader.value() == 40
    assert mixer.strips["mic"].mute.text() == "Muted"
    fader.setSliderDown(False)


def test_meters_follow_the_levels(rig, mixer):
    rig.send({"event": "audio.meters", "data": {"mic": -30, "webcam": None}})
    assert mixer.strips["mic"].meter.pct == 50
    assert mixer.strips["webcam"].meter.pct == 0
    # Painting uses the theme's meter colours; it shouldn't throw at any level.
    mixer.strips["mic"].meter.set_pct(95)
    mixer.grab()


def test_the_strips_are_kept_until_the_sources_change(rig, mixer):
    before = mixer.strips["mic"]
    rig.send({"event": "audio.strip", "data": {"source": "mic", "volume": 0.5}})
    assert mixer.strips["mic"] is before
    hello = dict(HELLO, audio={"strips": [{"source": "mic", "volume": 1, "mute": False}]})
    rig.restart(hello)
    assert list(mixer.strips) == ["mic"]


def test_no_audio_says_so(rig):
    panel = rig.start(MixerPanel(), dict(HELLO, audio=None))
    assert panel.empty.isVisible()
    assert panel.strips == {}


def test_send_after_is_short(monkeypatch):
    assert mixer_mod.SEND_AFTER_MS <= 100


# ---- sources and destinations ----


def rows(panel):
    return [(r.name.text(), r.pill.text, r.meta.text()) for r in panel.rows]


def test_sources_show_state_and_health(rig):
    panel = rig.start(HealthPanel("sources"))
    assert rows(panel) == [
        ("Microphone", "live", ""),
        ("Webcam", "offline", "Device busy · retry in 3 s · 2 restarts"),
    ]
    assert panel.rows[1].toolTip() == "Device busy (gstv4l2src.c:123)"
    panel.grab()


def test_a_row_keeps_its_height_when_its_health_line_empties(rig):
    panel = rig.start(HealthPanel("sources"))
    row = panel.rows[0]
    row.show_unit("Intro", {"state": "live", "fps": 2.0}, "source")
    with_line = row.sizeHint().height()
    row.show_unit("Intro", {"state": "live", "fps": 0}, "source")
    assert row.meta.text() == ""
    assert row.sizeHint().height() == with_line


def test_destinations_list_outputs_then_recordings(rig):
    panel = rig.start(HealthPanel("destinations"))
    assert rows(panel) == [("Twitch", "off air", ""), ("Recording", "off air", "")]


def test_encoders_show_above_while_live(rig):
    panel = rig.start(HealthPanel("destinations"))
    status = json.loads(json.dumps(HELLO["status"]))
    status["units"].update(
        enc={"state": "live", "fps": 90},
        twitch={"state": "live", "kbps": 6000, "restarts": 1},
        rec={"state": "starting"},
    )
    rig.send({"event": "status", "data": status})
    assert rows(panel) == [
        ("H.264 encoder", "live", ""),
        ("Twitch", "live", "6,000 kbps · 1 reconnect"),
        ("Recording", "starting", ""),
    ]


def test_nothing_configured_says_so(rig):
    panel = rig.start(HealthPanel("sources"), dict(HELLO, catalog={"scenes": [], "units": []}))
    assert panel.empty.isVisible()
    assert panel.empty.text() == "No sources configured."
    assert panel.rows == []


def test_only_sources_or_destinations():
    with pytest.raises(ValueError):
        HealthPanel("scenes")


# ---- stats ----


def test_stats_show_clocks_fps_cpu_and_gpu(rig):
    panel = rig.start(StatsPanel())
    texts = {k: v.text() for k, v in panel.values.items()}
    assert texts == {
        "On air": "off air",
        "Recording": "not recording",
        "CPU": "13 %",
        "Memory": "—",
        "Disk free": "",
        "FPS": "30 fps",
        "Render time": "—",
        "Missed frames": "—",
    }
    assert panel.gauge.isVisible()
    assert panel.gauge.text == "GPU memory 3.0 / 8.0 GB"
    assert not panel.gauge.hot
    now = int(time.time())
    rig.send(
        {
            "event": "live",
            "data": {"live": True, "since_unix": now - 65, "recording_since_unix": now - 5},
        }
    )
    assert panel.values["On air"].text().startswith("0:01:0")
    assert panel.values["Recording"].text().startswith("0:00:0")
    panel.grab()


def test_the_gpu_gauge_runs_hot_and_hides_without_numbers(rig):
    panel = rig.start(StatsPanel())
    status = json.loads(json.dumps(HELLO["status"]))
    status["stats"] = {"vram_used_mib": 7500, "vram_total_mib": 8192, "vram_own_mib": 900}
    rig.send({"event": "status", "data": status})
    assert panel.gauge.hot
    assert panel.values["CPU"].text() == "—"
    status["stats"] = {}
    rig.send({"event": "status", "data": status})
    assert not panel.gauge.isVisible()


def test_the_stats_clock_ticks(rig, monkeypatch):
    from castwright_booth.panels import stats as stats_mod

    panel = rig.start(StatsPanel())
    seen = []
    monkeypatch.setattr(panel, "render", lambda c="all": seen.append(c))
    rig.qtbot.waitUntil(lambda: "tick" in seen, timeout=stats_mod.TICK_MS * 3)


# ---- all of them ----


@pytest.mark.parametrize("panel_id", sorted(FACTORIES))
def test_each_panel_recovers_after_an_engine_restart(rig, settings, panel_id):
    panel = rig.start(make_panel(panel_id, settings))
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: rig.engine.phase == "reconnecting", timeout=1000)
    changed = json.loads(json.dumps(HELLO))
    changed["program"]["scene"] = "brb"
    changed["audio"]["strips"][0]["mute"] = True
    changed["status"]["units"]["mic"]["state"] = "stalled"
    changed["status"]["stats"]["cpu_percent"] = 50
    rig.restart(changed)
    if panel_id == "scenes":
        assert panel.buttons["brb"].shown_name() == "PGM Be right back"
    elif panel_id == "mixer":
        assert panel.strips["mic"].mute.text() == "Muted"
    elif panel_id == "sources":
        assert panel.rows[0].pill.text == "stalled"
    elif panel_id == "stats":
        assert panel.values["CPU"].text() == "50 %"
    elif panel_id == "hitlist":
        assert panel.empty.isVisible()
    elif panel_id == "totals":
        assert panel.tiles["gifts"].value.text() == "—"
    elif panel_id == "accounts":
        assert not panel.offline.isVisible()
    elif panel_id in ("credits", "polls", "predictions", "treats"):
        assert panel.heading.text() != "Not connected."
    elif panel_id == "chat":
        assert panel.engine.is_open
    elif panel_id in ("radio", "uploads"):
        assert panel.status.text() != "Not connected."
    else:
        assert rows(panel)[0][0] == "Twitch"


def test_panels_follow_a_new_engine(rig, owner, qtbot, settings):
    panel = rig.start(make_panel("scenes", settings))
    old = rig.engine
    other = Rig(qtbot, owner)
    other.start(panel, dict(HELLO, program={"scene": "x", "scenes": ["x"]}))
    assert list(panel.buttons) == ["x"]
    # The old engine's changes no longer reach it.
    rig.send({"event": "program.scene", "data": {"scene": "brb"}})
    assert panel.engine is other.engine is not old
    assert list(panel.buttons) == ["x"]


def test_the_window_uses_the_panels(qtbot, settings):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    for panel_id in FACTORIES:
        assert w.docks[panel_id].widget() is w.panels[panel_id]
    assert w.docks["preview"].widget() is w.preview


def test_meter_colours_come_from_the_applied_theme():
    app = QApplication.instance()
    before = app.property("cwTheme")
    try:
        light = QtTheme.builtin("light")
        light.apply(app)
        assert current_theme() is light
    finally:
        app.setProperty("cwTheme", before)
        app.setStyleSheet("")
