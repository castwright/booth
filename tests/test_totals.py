"""Stream totals and the gifter leaderboard (booth#27), against a fake engine."""

import pytest

from castwright_booth.panels import TotalsPanel, make_panel
from castwright_booth.panels.totals import money_text, raids_text, tile_values, viewers_text
from castwright_booth.window import MainWindow
from test_hitlist import hello
from test_panels import Rig

TOTALS = {
    "counts": {"follow": 3, "sub": 2, "resub": 1, "member": 4, "gift": 2, "raid": 1},
    "bits": 1500,
    "money": {"USD": 25_000_000, "CAD": 7_500_000},
    "usd_cents": 3100,
    "gifts": 15,
    "raids": [{"platform": "twitch", "from": "fellow_fixer", "viewers": 37}],
}
BOARD = [
    {"platform": "twitch", "display": "GenerousGrace", "count": 10},
    {"platform": "youtube", "display": "MegaGifter", "count": 5},
]
ALL_TIME = [
    {"platform": "twitch", "display": "OldFriend", "count": 240},
    *BOARD,
]


def totals_msg(session=7, totals=TOTALS, board=BOARD, all_time=ALL_TIME):
    return {
        "event": "stream.totals",
        "data": {"session": session, "totals": totals, "leaderboard": board, "all_time": all_time},
    }


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def panel(rig, settings):
    p = rig.start(TotalsPanel(settings), hello(events=[]))
    rig.send(totals_msg())
    return p


def gifters(panel):
    return [label.text() for label in panel.gifter_labels]


def test_the_numbers_read_right():
    assert tile_values(TOTALS) == {
        "follows": 3,
        "subs": 3,
        "members": 4,
        "gifts": 15,
        "bits": 1500,
        "raids": 1,
    }
    assert tile_values(None)["gifts"] is None
    assert money_text(TOTALS) == "$25.00 · CA$7.50"
    assert money_text(None) == "—"
    assert raids_text(TOTALS) == "fellow_fixer (37)"
    counts = {"viewers.twitch": 1200, "viewers.youtube": 48, "viewers.total": 1248}
    assert viewers_text(counts) == "Twitch 1,200 · YouTube 48 · 1,248 in all"
    assert viewers_text({"viewers.twitch": 5}) == "Twitch 5"
    assert viewers_text({}) == "—"


def test_totals_fill_the_tiles(panel):
    assert panel.tiles["gifts"].value.text() == "15"
    assert panel.tiles["bits"].value.text() == "1,500"
    assert panel.tiles["subs"].value.text() == "3"
    assert panel.money.text() == "$25.00 · CA$7.50"
    assert panel.raids.text() == "fellow_fixer (37)"
    assert "This stream" in panel.heading.text()


def test_the_leaderboard_ranks_this_stream_and_all_time(panel, settings, rig):
    assert gifters(panel) == ["GenerousGrace", "MegaGifter"]
    panel.board_buttons["all_time"].click()
    assert gifters(panel) == ["OldFriend", "GenerousGrace", "MegaGifter"]
    # Remembered on this booth.
    again = TotalsPanel(settings)
    rig.qtbot.addWidget(again)
    assert again.board == "all_time"


def test_new_totals_redraw_without_polling(rig, panel):
    board = [{"platform": "youtube", "display": "MegaGifter", "count": 20}, *BOARD[:1]]
    rig.send(totals_msg(totals=dict(TOTALS, gifts=35), board=board))
    assert panel.tiles["gifts"].value.text() == "35"
    assert gifters(panel) == ["MegaGifter", "GenerousGrace"]
    assert rig.calls("stream-events.get") == []


def test_counts_come_from_the_data_channel(rig, panel):
    watch = rig.calls("data.watch")[-1]
    assert watch["params"] == {"keys": ["viewers.*", "subs.*", "followers.*"]}
    rig.reply(
        "data.watch",
        {"values": {"viewers.twitch": {"value": 120}, "subs.twitch": {"value": 88}}},
    )
    assert panel.viewers.text() == "Twitch 120"
    assert panel.audience.text() == "Twitch subs 88"
    rig.send({"event": "data.changed", "data": {"key": "viewers.youtube", "value": 30}})
    rig.send({"event": "data.changed", "data": {"key": "viewers.total", "value": 150}})
    # Keys it doesn't follow are left alone.
    rig.send({"event": "data.changed", "data": {"key": "psu.volts", "value": 12}})
    assert panel.viewers.text() == "Twitch 120 · YouTube 30 · 150 in all"
    assert "psu.volts" not in rig.engine.state["counts"]


def test_off_air(rig, settings):
    panel = rig.start(TotalsPanel(settings), hello(session=None, events=[], totals=None))
    assert "Off air" in panel.heading.text()
    assert panel.tiles["gifts"].value.text() == "—"
    assert panel.board_empty.isVisibleTo(panel)
    # All time is still there off air.
    rig.send(totals_msg(session=None, totals=None, board=[]))
    panel.set_board("all_time")
    assert gifters(panel) == ["OldFriend", "GenerousGrace", "MegaGifter"]


def test_the_window_has_stream_totals(qtbot, settings):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    assert isinstance(w.panels["totals"], TotalsPanel)
    assert w.docks["totals"].windowTitle() == "Stream totals"
    assert make_panel("totals", settings) is not None


def test_a_removed_user_leaves_the_leaderboard(rig, settings):
    # The recorded frames of a moderator's removal (booth#40): the hidden user leaves the
    # boards, and the gift total stays.
    from test_hitlist import FRAMES

    panel = rig.start(
        TotalsPanel(settings),
        hello(events=FRAMES["events"], leaderboard=FRAMES["board_before"]),
    )
    assert [t for t in gifters(panel) if t in ("Troll", "Pat")] == ["Troll", "Pat"]
    for frame in FRAMES["frames"]:
        rig.send(frame)
    assert "Troll" not in gifters(panel)
    assert "Pat" in gifters(panel)
    assert tile_values(rig.engine.state["stream"]["totals"])["gifts"] == 7
