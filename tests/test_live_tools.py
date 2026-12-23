"""The top bar's live tools, against the synthetic engine speaking the engine's wire format:
the stream marker (castwright/castwright#687) and YouTube's waiting screen (booth#116,
castwright/castwright#512)."""

import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

from castwright_booth import live_tools
from castwright_booth.live_tools import (
    MARKER_SHORTCUT,
    marker_text,
    retry_lines,
    stream_time,
    youtube_details,
    youtube_why,
)
from castwright_booth.topbar import TopBar
from test_panels import HELLO, Rig

WAITING = "YouTube is receiving video but the broadcast isn't live yet"


def live_hello(live=True, youtube=None):
    h = json.loads(json.dumps(HELLO))
    h["live"] = {"live": live, "since_unix": 1_765_480_000}
    if youtube is not None:
        h["live"]["youtube"] = youtube
    return h


def yt(state="waiting", output="youtube", **kw):
    return {"output": output, "state": state, **kw}


def marker(mid=1, offset_ms=2_530_000, note=None, twitch=None):
    m = {"id": mid, "stream": 1, "offset_ms": offset_ms, "at_ms": 1, "by": "api", "source": "api"}
    if note:
        m["note"] = note
    if twitch:
        m["twitch"] = twitch
    return m


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def start(rig, hello):
    bar = rig.start(TopBar(), hello)
    bar.resize(900, 200)
    return bar


# ---- the words ----


def test_marker_lines_read_plainly():
    assert stream_time(2_530_000) == "0:42:10"
    assert stream_time(None) == "0:00:00"
    assert marker_text(marker(note="the cap blew", twitch={"state": "created", "id": "x"})) == (
        "Marked at 0:42:10: the cap blew. Twitch marked it too."
    )
    assert marker_text(marker(twitch={"state": "missing_scope"})) == (
        "Marked at 0:42:10. No Twitch marker: sign in to Twitch again so it can make them."
    )
    assert marker_text(marker(twitch={"state": "failed", "message": "rate limited"})) == (
        "Marked at 0:42:10. No Twitch marker: rate limited"
    )
    assert marker_text(marker()) == "Marked at 0:42:10."


def test_youtube_lines_use_the_engines_words():
    assert youtube_why(yt(detail=WAITING)) == WAITING
    assert youtube_why(yt("error", error="the broadcast ended")) == "the broadcast ended"
    assert youtube_why(yt("preparing")) == "Setting up the YouTube broadcast…"
    tip = youtube_details(
        yt(
            on_air={
                "life_cycle": "ready",
                "stream": "active",
                "receiving": True,
                "health": "good",
                "issues": ["bitrate low"],
                "attempts": 3,
                "refused": {"reason": "invalidTransition", "message": "not ready"},
            }
        )
    )
    assert tip.splitlines() == [
        "Broadcast: ready",
        "Stream: active",
        "Receiving video",
        "Health: good",
        "Issue: bitrate low",
        "Attempts to go live: 3",
        "YouTube said: not ready",
    ]
    assert retry_lines({"youtube": [{"output": "yt", "result": "asked YouTube again"}]}) == {
        "yt": "asked YouTube again"
    }
    assert retry_lines({"restarted": True}) == {
        "": "Started over: finding the YouTube broadcast again."
    }


# ---- the marker ----


def test_the_marker_is_off_until_on_air(rig):
    bar = start(rig, live_hello(live=False))
    assert not bar.marker.button.isEnabled()
    assert bar.marker.button.toolTip() == "Markers need the stream on air"
    bar.marker.drop()
    assert rig.calls("markers.add") == [], "nothing goes out off air"
    rig.send({"event": "live", "data": {"live": True, "since_unix": 1}})
    assert bar.marker.button.isEnabled()


def test_a_marker_goes_out_with_its_note_and_says_what_it_got(rig):
    bar = start(rig, live_hello())
    bar.marker.note.setText("  the cap blew ")
    bar.marker.button.click()
    assert rig.calls("markers.add")[-1]["params"] == {"note": "the cap blew"}
    assert not bar.marker.button.isEnabled(), "one at a time"
    assert bar.marker.button.text() == "Marking…"
    rig.reply(
        "markers.add",
        {"marker": marker(note="the cap blew", twitch={"state": "created", "id": "m"})},
    )
    assert bar.marker.button.isEnabled()
    assert bar.marker.note.text() == "", "the note goes once it's used"
    assert bar.marker.result.isVisible()
    assert bar.marker.result.text() == "Marked at 0:42:10: the cap blew. Twitch marked it too."
    # No note: no params at all.
    bar.marker.button.click()
    assert rig.calls("markers.add")[-1]["params"] == {}


def test_twitchs_answer_and_refusals_show_plainly(rig):
    bar = start(rig, live_hello())
    bar.marker.button.click()
    rig.reply("markers.add", {"marker": marker(mid=7, twitch={"state": "not_signed_in"})})
    assert "Twitch isn't signed in" in bar.marker.result.text()
    assert live_tools.WARNING in bar.marker.result.styleSheet()
    # The event again once Twitch answers: the line follows it.
    rig.send({"event": "marker", "data": {"marker": marker(mid=7, twitch={"state": "created"})}})
    assert bar.marker.result.text().endswith("Twitch marked it too.")
    # A marker from elsewhere (a deck key, !clip) leaves the line alone.
    rig.send({"event": "marker", "data": {"marker": marker(mid=8, note="from chat")}})
    assert "from chat" not in bar.marker.result.text()
    # The engine went off air between the press and the call: its words, plainly.
    bar.marker.button.click()
    rig.reply("markers.add", error="not live: markers belong to a stream", code=409)
    assert bar.marker.result.text() == "Couldn't mark it: not live: markers belong to a stream"
    assert live_tools.DANGER in bar.marker.result.styleSheet()
    assert bar.marker.button.isEnabled(), "free to try again"


def test_the_shortcut_drops_one(rig, qtbot):
    bar = start(rig, live_hello())
    assert bar.marker.shortcut.key() == QKeySequence(MARKER_SHORTCUT)
    assert bar.marker.shortcut.context() == Qt.ShortcutContext.ApplicationShortcut
    bar.marker.shortcut.activated.emit()
    assert len(rig.calls("markers.add")) == 1
    # Enter in the note field does too.
    rig.reply("markers.add", {"marker": marker()})
    bar.marker.note.setText("x")
    qtbot.keyClick(bar.marker.note, Qt.Key.Key_Return)
    assert rig.calls("markers.add")[-1]["params"] == {"note": "x"}


# ---- YouTube's waiting screen ----


def test_nothing_shows_while_youtube_is_live_or_off_air(rig):
    bar = start(rig, live_hello(youtube=[yt("live")]))
    assert not bar.youtube.isVisible()
    rig.send({"event": "live", "data": {"live": False, "youtube": [yt(detail=WAITING)]}})
    assert not bar.youtube.isVisible(), "off air there's no waiting screen to speak of"


def test_a_waiting_youtube_shows_with_a_retry_and_polls_until_live(rig):
    bar = start(rig, live_hello(youtube=[yt(detail=WAITING, on_air={"attempts": 2})]))
    assert bar.youtube.isVisible()
    assert bar.youtube.heading.text() == "YouTube viewers are on the waiting screen."
    assert [lb.text() for lb in bar.youtube.lines] == [f"• YouTube: {WAITING}"]
    assert "Attempts to go live: 2" in bar.youtube.lines[0].toolTip()
    assert bar.youtube.poll.isActive(), "the engine doesn't push its polls"
    bar.youtube.poll.timeout.emit()
    assert rig.calls("live.get"), "it asks for /live again"
    rig.reply("live.get", {"live": True, "youtube": [yt("live")]})
    assert not bar.youtube.isVisible()
    assert not bar.youtube.poll.isActive(), "it stops once YouTube is live"


def test_go_live_on_youtube_retries_and_says_what_it_did(rig):
    youtube = [yt(output="main", detail=WAITING), yt("error", output="alt", error="no key")]
    bar = start(rig, live_hello(youtube=youtube))
    assert [lb.text() for lb in bar.youtube.lines] == [
        f"• YouTube (main): {WAITING}",
        "• YouTube (alt): no key",
    ]
    bar.youtube.retry.click()
    assert rig.calls("live.youtube-retry")
    assert not bar.youtube.retry.isEnabled()
    assert bar.youtube.retry.text() == "Asking YouTube…"
    rig.reply(
        "live.youtube-retry",
        {
            "youtube": [
                {"output": "main", "result": "asked YouTube again"},
                {"output": "alt", "result": "started over"},
            ]
        },
    )
    assert bar.youtube.retry.isEnabled()
    assert bar.youtube.lines[0].text().endswith("— retry: asked YouTube again")
    assert bar.youtube.lines[1].text().endswith("— retry: started over")
    assert rig.calls("live.get"), "the rows move without waiting for the next poll"


def test_a_refused_retry_says_why(rig):
    bar = start(rig, live_hello(youtube=[yt("error", error="quota")]))
    assert bar.youtube.heading.text() == "YouTube viewers can't see the stream."
    assert not bar.youtube.poll.isActive(), "an error doesn't move by itself"
    bar.youtube.retry.click()
    rig.reply("live.youtube-retry", error="no `[output.youtube]` destination is live", code=500)
    assert bar.youtube.lines[-1].text() == (
        "Couldn't retry: no `[output.youtube]` destination is live"
    )
    assert bar.youtube.retry.isEnabled()
