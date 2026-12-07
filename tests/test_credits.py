"""End-of-stream credits (booth#46), against a fake engine."""

import json

import pytest

from castwright_booth.panels import CreditsPanel, make_panel
from castwright_booth.panels import credits as cr
from castwright_booth.window import PANELS
from test_hitlist import hello
from test_panels import HELLO, Rig

CREDITS = {
    "session": 7,
    "live": True,
    "groups": [
        {
            "group": "gifts",
            "heading": "Gifted subs & memberships",
            "names": [
                {"platform": "twitch", "display": "GenerousGrace"},
                {"platform": "youtube", "display": "MegaGifter"},
                {"platform": "twitch", "display": "", "anonymous": True},
            ],
        },
        {"group": "subs", "heading": "Subs & members", "names": []},
        {
            "group": "raids",
            "heading": "Raiders",
            "names": [{"platform": "twitch", "display": "fellow_fixer"}],
        },
    ],
}


def with_credits(credits=CREDITS, session=7):
    return hello(session=session, events=[], credits=json.loads(json.dumps(credits)))


def totals_msg(credits, session=7):
    return {
        "event": "stream.totals",
        "data": {
            "session": session,
            "totals": None,
            "leaderboard": [],
            "all_time": [],
            "credits": credits,
        },
    }


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def panel(rig):
    return rig.start(CreditsPanel(), with_credits())


def headings(panel):
    return [h.text() for h in panel.heading_labels]


def names(panel):
    return [n.text() for n in panel.name_labels]


def test_preview_rows_keep_roll_order_and_skip_empty_groups():
    rows = cr.preview_rows(CREDITS)
    assert [h for h, _ in rows] == ["Gifted subs & memberships", "Raiders"]
    assert rows[0][1] == [
        ("twitch", "GenerousGrace"),
        ("youtube", "MegaGifter"),
        ("twitch", "Anonymous"),
    ]
    assert cr.preview_rows(None) == []
    assert cr.preview_rows({"groups": [None, {"names": [None]}]}) == []


def test_cue_text():
    assert cr.cue_text(None) == ""
    assert cr.cue_text({"action": "roll"}) == "Rolling"
    assert cr.cue_text({"action": "stop", "at_ms": 0}).startswith("Stopped at ")
    assert cr.cue_text({"action": "roll", "at_ms": 1_765_055_000_000}).startswith("Rolling since")


def test_the_preview_lists_who_will_be_credited(panel):
    assert headings(panel) == ["Gifted subs & memberships (3)", "Raiders (1)"]
    assert names(panel) == ["GenerousGrace", "MegaGifter", "Anonymous", "fellow_fixer"]
    assert panel.heading.text() == cr.LIVE
    assert panel.roll.isEnabled() and panel.stop.isEnabled()
    assert panel.hint.isVisible()
    assert not panel.empty.isVisible()


def test_new_names_come_in_with_the_totals(panel, rig):
    more = json.loads(json.dumps(CREDITS))
    more["groups"][1]["names"] = [{"platform": "youtube", "display": "NewMember"}]
    rig.send(totals_msg(more))
    assert headings(panel) == [
        "Gifted subs & memberships (3)",
        "Subs & members (1)",
        "Raiders (1)",
    ]
    assert "NewMember" in names(panel)


def test_a_removed_name_drops_out(panel, rig):
    fewer = json.loads(json.dumps(CREDITS))
    fewer["groups"][2]["names"] = []
    rig.send(totals_msg(fewer))
    assert headings(panel) == ["Gifted subs & memberships (3)"]
    assert "fellow_fixer" not in names(panel)


def test_an_ended_stream_keeps_its_credits(panel, rig):
    ended = dict(CREDITS, live=False)
    rig.send(totals_msg(ended, session=None))
    assert panel.heading.text() == cr.ENDED
    assert names(panel)[0] == "GenerousGrace"
    assert panel.roll.isEnabled()


def test_before_the_first_stream(rig):
    panel = rig.start(CreditsPanel(), with_credits(credits=None, session=None))
    assert panel.heading.text() == cr.NOTHING_YET
    assert panel.roll.isEnabled()
    assert not panel.rows_host.isVisible()


def test_a_stream_with_nobody_yet(rig):
    empty = {"session": 7, "live": True, "groups": []}
    panel = rig.start(CreditsPanel(), with_credits(credits=empty))
    assert panel.empty.isVisible()
    assert names(panel) == []


def test_an_engine_without_credits(rig):
    panel = rig.start(CreditsPanel(), HELLO)
    assert panel.heading.text() == cr.UNSUPPORTED
    assert not panel.roll.isEnabled()
    assert not panel.stop.isEnabled()
    assert not panel.hint.isVisible()
    panel.send("roll")
    assert rig.calls("credits.roll") == []


def test_roll_and_stop_send_the_cue(panel, rig):
    panel.roll.click()
    assert rig.calls("credits.roll")[-1]["params"] == {"action": "roll"}
    rig.reply("credits.roll", {"action": "roll", "at_ms": 1_765_055_000_000})
    panel.stop.click()
    assert rig.calls("credits.roll")[-1]["params"] == {"action": "stop"}


def test_the_cue_event_shows_what_was_sent(panel, rig):
    rig.send({"event": "credits", "data": {"action": "roll", "at_ms": 1_765_055_000_000}})
    assert panel.cue.text().startswith("Rolling since")
    rig.send({"event": "credits", "data": {"action": "stop", "at_ms": 1_765_055_060_000}})
    assert panel.cue.text().startswith("Stopped at")
    # Anything else is left alone.
    rig.send({"event": "credits", "data": {"action": "rewind"}})
    assert panel.cue.text().startswith("Stopped at")


def test_a_refused_cue_says_why(panel, rig):
    panel.roll.click()
    rig.reply("credits.roll", error="no credits: stream events are off")
    assert panel.error.isVisible()
    assert "Couldn't roll the credits: no credits" in panel.error.text()
    panel.roll.click()
    assert not panel.error.isVisible()


def test_off_line_the_buttons_wait(panel, rig):
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: rig.engine.phase == "reconnecting", timeout=1000)
    assert not panel.roll.isEnabled()
    assert panel.heading.text() == cr.NO_ENGINE
    panel.send("roll")
    assert rig.calls("credits.roll") == []


def test_a_reconnect_brings_the_credits_back(panel, rig):
    rig.send({"event": "credits", "data": {"action": "roll", "at_ms": 1}})
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: len(rig.sockets) == 2, timeout=3000)
    rig.sockets[-1].connected.emit()
    rig.send({"event": "hello", "data": with_credits()})
    assert names(panel)[0] == "GenerousGrace"
    # The cue was a moment, not state: a fresh hello doesn't remember it.
    assert panel.cue.text() == ""


def test_the_panel_is_a_dock(settings):
    assert isinstance(make_panel("credits", settings), CreditsPanel)
    assert "credits" in [p.id for p in PANELS]
