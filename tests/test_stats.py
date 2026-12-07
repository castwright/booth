"""The Stats dock against a fake engine: outputs, encoders, rendering, colours and reset."""

import json

import pytest

from castwright_booth.panels import StatsPanel
from castwright_booth.panels.base import color
from castwright_booth.panels.format import (
    data_size,
    disk_level,
    kbps,
    loss_level,
    lost,
    output_level,
)
from test_panels import HELLO, Rig

STATS = {
    "since_ms": 61_000,
    "outputs": [
        {
            "id": "twitch",
            "name": "Twitch",
            "kind": "stream",
            "state": "live",
            "kbps": 6012.4,
            "bytes": 45 * 1024 * 1024 + 100_000,
            "frames_sent": 3600,
            "frames_dropped": 0,
            "dropped_percent": 0.0,
            "backlog_ms": 0,
        },
        {
            "id": "youtube",
            "name": "YouTube",
            "kind": "stream",
            "state": "stalled",
            "kbps": 900,
            "bytes": 2 * 1024**3,
            "frames_sent": 3000,
            "frames_dropped": 600,
            "dropped_percent": 16.7,
            "backlog_ms": 1800,
        },
        {
            "id": "rec",
            "name": "Recording",
            "kind": "recording",
            "state": "stopped",
            "kbps": None,
            "bytes": None,
            "disk_free_mib": None,
        },
    ],
    "encoders": [
        {
            "id": "encoder:main",
            "name": "main encoder",
            "state": "live",
            "encoder": "vah264enc",
            "hardware": True,
            "frames_in": 3604,
            "frames_skipped": 12,
            "skipped_percent": 0.3,
        }
    ],
    "render": {
        "fps": 60.0,
        "frames_rendered": 3660,
        "frames_missed": 0,
        "missed_percent": 0.0,
        "render_ms": 2.43,
    },
    "engine": {"cpu_percent": 41.5, "memory_mib": 412, "fps": 60.0, "disk_free_mib": None},
}


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def stats(**changes):
    s = json.loads(json.dumps(STATS))
    s.update(changes)
    return s


def started(rig):
    """A Stats dock whose engine answered ``stats.get``."""
    panel = rig.start(StatsPanel())
    rig.reply("stats.get", stats())
    return panel


def cell(panel, table, row_id, key):
    return getattr(panel, table).rows[row_id][key]


def test_format_reads_like_obs():
    assert data_size(None) == "—"
    assert data_size(812 * 1024) == "812 KB"
    assert data_size(45.1 * 1024**2) == "45.1 MB"
    assert data_size(1.234 * 1024**3) == "1.23 GB"
    assert kbps(6012.4) == "6,012 kb/s"
    assert kbps(None) == "—"
    assert lost(4, 0.11) == "4 (0.1 %)"
    assert lost(None, None) == "—"
    # Green with none, amber with some, red from 5 %.
    assert loss_level(0, 0.0) == "ok"
    assert loss_level(1, 0.01) == "warning"
    assert loss_level(50, 4.9) == "warning"
    assert loss_level(60, 5.0) == "danger"
    assert loss_level(None, None) is None
    assert output_level("live") == "ok"
    assert output_level("stalled") == "warning"
    assert output_level("offline") == "danger"
    assert output_level("stopped") is None
    assert disk_level(None) is None
    assert disk_level(50_000) == "ok"
    assert disk_level(5_000) == "warning"
    assert disk_level(1_000) == "danger"


def test_the_dock_asks_for_stats_and_shows_the_engine(rig):
    panel = started(rig)
    texts = {k: v.text() for k, v in panel.values.items()}
    assert texts["CPU"] == "42 %"
    assert texts["Memory"] == "412 MB"
    assert texts["FPS"] == "60 fps"
    assert texts["Render time"] == "2.4 ms"
    assert texts["Missed frames"] == "0 (0.0 %)"
    assert panel.values["Missed frames"].property("cwLevel") == "ok"
    # Not recording: no free-space row.
    assert not panel.values["Disk free"].isVisibleTo(panel)
    assert panel.since.text() == "Counting for 0:01:01"
    panel.grab()


def test_outputs_show_state_drops_data_and_bitrate_in_colour(rig):
    panel = started(rig)
    assert list(panel.outputs.rows) == ["twitch", "youtube", "rec"]
    twitch = {k: v.text() for k, v in panel.outputs.rows["twitch"].items()}
    assert twitch == {
        "name": "Twitch",
        "state": "Live",
        "dropped": "0 (0.0 %)",
        "data": "45.1 MB",
        "kbps": "6,012 kb/s",
    }
    assert cell(panel, "outputs", "twitch", "state").property("cwLevel") == "ok"
    assert cell(panel, "outputs", "twitch", "dropped").property("cwLevel") == "ok"
    yt = panel.outputs.rows["youtube"]
    assert yt["state"].text() == "Stalled"
    assert yt["dropped"].text() == "600 (16.7 %)"
    assert yt["dropped"].property("cwLevel") == "danger"
    assert yt["dropped"].styleSheet() == f"color: {color('danger').name()};"
    assert yt["data"].text() == "2.00 GB"
    rec = {k: v.text() for k, v in panel.outputs.rows["rec"].items()}
    assert rec == {"name": "Recording", "state": "Off", "dropped": "", "data": "—", "kbps": "—"}
    assert cell(panel, "outputs", "rec", "state").property("cwLevel") == ""


def test_encoders_name_the_element_and_count_lag(rig):
    panel = started(rig)
    enc = {k: v.text() for k, v in panel.encoders.rows["encoder:main"].items()}
    assert enc == {
        "name": "main encoder (vah264enc)",
        "type": "hardware",
        "skipped": "12 (0.3 %)",
    }
    assert cell(panel, "encoders", "encoder:main", "skipped").property("cwLevel") == "warning"
    s = stats()
    s["encoders"][0].update(hardware=False, encoder="x264enc", frames_skipped=0)
    rig.send({"event": "stats", "data": s})
    assert cell(panel, "encoders", "encoder:main", "type").text() == "software"
    assert cell(panel, "encoders", "encoder:main", "skipped").property("cwLevel") == "ok"


def test_recording_shows_free_disk_space(rig):
    panel = started(rig)
    s = stats()
    s["outputs"][2].update(state="live", kbps=12000, bytes=3 * 1024**3, disk_free_mib=4096)
    s["engine"]["disk_free_mib"] = 4096
    rig.send({"event": "stats", "data": s})
    assert panel.values["Disk free"].isVisibleTo(panel)
    assert panel.values["Disk free"].text() == "4.00 GB"
    assert panel.values["Disk free"].property("cwLevel") == "warning"
    assert cell(panel, "outputs", "rec", "kbps").text() == "12,000 kb/s"


def test_reset_asks_the_engine_and_shows_the_zeroed_counts(rig):
    panel = started(rig)
    assert panel.reset.isVisible() and panel.reset.isEnabled()
    panel.reset.click()
    assert rig.calls("stats.reset")
    s = stats(since_ms=0)
    s["outputs"][1].update(frames_dropped=0, dropped_percent=0.0, bytes=0)
    rig.reply("stats.reset", s)
    yt = panel.outputs.rows["youtube"]
    assert yt["dropped"].text() == "0 (0.0 %)"
    assert yt["dropped"].property("cwLevel") == "ok"
    assert panel.since.text() == "Counting for 0:00:00"


def test_a_refused_reset_says_why(rig):
    panel = started(rig)
    panel.reset.click()
    rig.reply("stats.reset", error="no")
    assert panel.since.text() == "Couldn't reset: no"


def test_an_engine_without_stats_falls_back_to_status(rig):
    hello = json.loads(json.dumps(HELLO))
    hello["status"]["units"]["twitch"] = {"state": "live", "kbps": 5000}
    panel = rig.start(StatsPanel(), hello)
    rig.reply("stats.get", error="no method `stats.get`")
    assert rig.engine.state["stats"] is None
    assert list(panel.outputs.rows) == ["twitch", "rec"]
    twitch = panel.outputs.rows["twitch"]
    assert (twitch["state"].text(), twitch["kbps"].text(), twitch["dropped"].text()) == (
        "Live",
        "5,000 kb/s",
        "—",
    )
    assert not panel.encoders.isVisibleTo(panel)
    assert not panel.reset.isVisibleTo(panel)
    assert panel.values["FPS"].text() == "30 fps"
