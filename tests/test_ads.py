"""Twitch ad breaks (castwright/castwright#870), against the synthetic engine speaking the
engine's wire format: the banner counts a break down, says when the next one comes and
snoozes it, and stays out of the way off air, on older engines and without a Twitch
sign-in."""

import json

import pytest

from castwright_booth.ads import (
    SCOPES_WORDS,
    break_line,
    clock,
    next_line,
    preroll_line,
    scopes_line,
    snooze_state,
    span,
    twitch_signed_out,
)
from castwright_booth.topbar import TopBar
from test_panels import HELLO, Rig

#: The booth's clock, in seconds, and the same in ms.
T0 = 1_800_000_000
MS = T0 * 1000


def ads(**kw):
    """An ``<ads>`` payload: live, between breaks, nothing known yet."""
    a = {
        "live": True,
        "in_break": False,
        "break_ends_at": None,
        "break_length_s": None,
        "automatic": None,
        "next_break_at": None,
        "next_break_length_s": None,
        "snoozes_left": None,
        "next_snooze_at": None,
        "preroll_free_s": None,
        "scopes_ok": True,
        "message": None,
    }
    a.update(kw)
    return a


def in_break(left_s=72, automatic=False, length=90):
    return ads(
        in_break=True,
        break_ends_at=MS + left_s * 1000,
        break_length_s=length,
        automatic=automatic,
    )


def next_up(in_s=8 * 60 + 20, snoozes=3, **kw):
    return ads(
        next_break_at=MS + in_s * 1000,
        next_break_length_s=60,
        snoozes_left=snoozes,
        **kw,
    )


def live_hello(live=True, twitch=None):
    h = json.loads(json.dumps(HELLO))
    h["live"] = {"live": live, "since_unix": T0 - 600}
    if twitch is not None:
        h["status"]["platforms"] = {"twitch": twitch}
    return h


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def start(rig, state=None, hello=None):
    bar = TopBar()
    bar.ads.now = lambda: T0
    rig.start(bar, hello or live_hello())
    bar.resize(900, 240)
    assert rig.calls("ads.get"), "it asks on connect: `hello` doesn't carry ads"
    if state is not None:
        rig.reply("ads.get", state)
    return bar


def at(bar, secs):
    """Moves the banner's clock to ``secs`` after T0 and lets it tick."""
    bar.ads.now = lambda: T0 + secs
    bar.ads.tick.timeout.emit()


# ---- the words ----


def test_the_words():
    assert clock(72) == "1:12"
    assert clock(5) == "0:05"
    assert clock(3725) == "1:02:05"
    assert span(45) == "45 s"
    assert span(8 * 60 + 59) == "8 min"
    assert span(3900) == "1 h 05 min"
    assert break_line(in_break(), MS) == "Ad break: 1:12 left"
    assert break_line(in_break(automatic=True), MS) == "Ad break: 1:12 left (scheduled)"
    assert break_line(in_break(), MS + 500) == "Ad break: 1:12 left", "rounded up"
    assert next_line(next_up(), MS) == "Next ad in 8 min (1:00 long)"
    assert next_line(next_up(in_s=45), MS) == "Next ad in 45 s (1:00 long)"
    assert next_line(next_up(in_s=-3), MS) == "Next ad any moment now (1:00 long)"
    assert next_line(ads(snoozes_left=3), MS) == "No ad break scheduled"
    assert next_line(ads(), MS) == "", "nothing read yet"
    assert preroll_line(ads(preroll_free_s=720)) == "Pre-roll free for 12 min"
    assert preroll_line(ads(preroll_free_s=0)) == ""
    assert scopes_line(ads()) == ""
    assert scopes_line(ads(scopes_ok=False)) == SCOPES_WORDS
    assert scopes_line(ads(scopes_ok=False, message="needs channel:read:ads")) == (
        "needs channel:read:ads"
    )
    assert snooze_state(next_up(), MS) == ("Snooze (3 left)", True, "")
    assert snooze_state(next_up(snoozes=2, next_snooze_at=MS + 240_000), MS) == (
        "Snooze (2 left)",
        True,
        "another snooze in 4 min",
    )
    assert snooze_state(next_up(snoozes=0, next_snooze_at=MS + 240_000), MS) == (
        "Snooze (0 left)",
        False,
        "next snooze in 4 min",
    )
    assert snooze_state(ads(snoozes_left=3), MS)[1] is False, "nothing to snooze"
    assert twitch_signed_out({"platforms": {"twitch": {"signed_in": False}}})
    assert not twitch_signed_out({"platforms": {"twitch": {"signed_in": True}}})
    assert not twitch_signed_out({}), "an engine that doesn't say isn't signed out"


# ---- a break ----


def test_a_break_counts_down_each_second(rig):
    bar = start(rig, in_break(automatic=True))
    banner = bar.ads
    assert banner.isVisible()
    assert banner.heading.text() == "Ad break: 1:12 left (scheduled)"
    assert banner.property("cwRole") == "ads", "it's loud"
    assert banner.snooze.isHidden(), "nothing to snooze mid-break"
    assert banner.tick.isActive()
    at(bar, 1)
    assert banner.heading.text() == "Ad break: 1:11 left (scheduled)"
    at(bar, 60)
    assert banner.heading.text() == "Ad break: 0:12 left (scheduled)"


def test_the_break_banner_goes_at_zero_without_waiting_for_the_engine(rig):
    bar = start(rig, in_break(left_s=3))
    assert bar.ads.heading.text() == "Ad break: 0:03 left"
    at(bar, 3)
    assert "Ad break" not in bar.ads.heading.text()
    assert not bar.ads.isVisible(), "nothing else known: nothing shows"
    assert not bar.ads.tick.isActive()


def test_the_banner_follows_the_engine_when_the_break_ends(rig):
    bar = start(rig, in_break())
    rig.send({"event": "ads", "data": next_up(in_s=15 * 60)})
    assert bar.ads.heading.text() == "Next ad in 15 min (1:00 long)"
    assert bar.ads.property("cwRole") is None, "quiet with the next one far off"
    assert bar.ads.snooze.isVisible()


def test_a_break_from_the_event_shows_mid_stream(rig):
    bar = start(rig, next_up())
    rig.send({"event": "ads", "data": in_break(left_s=90)})
    assert bar.ads.heading.text() == "Ad break: 1:30 left"


# ---- the next break and snoozing ----


def test_the_next_ad_and_the_warning_under_a_minute(rig):
    bar = start(rig, next_up(in_s=90, preroll_free_s=600))
    b = bar.ads
    assert b.heading.text() == "Next ad in 1 min (1:00 long)"
    assert b.property("cwRole") is None and b.heading.property("cwRole") is None
    assert b.detail.text() == "Pre-roll free for 10 min"
    assert b.snooze.text() == "Snooze (3 left)" and b.snooze.isEnabled()
    at(bar, 31)
    assert b.heading.text() == "Next ad in 59 s (1:00 long)"
    assert b.property("cwRole") == "ads" and b.heading.property("cwRole") == "warning"
    at(bar, 95)
    assert b.heading.text() == "Next ad any moment now (1:00 long)"


def test_a_snooze_goes_out_and_takes_the_new_state(rig):
    bar = start(rig, next_up(in_s=45))
    b = bar.ads
    b.snooze.click()
    assert len(rig.calls("ads.snooze")) == 1
    assert b.snooze.text() == "Snoozing…" and not b.snooze.isEnabled()
    b.snooze.click()
    assert len(rig.calls("ads.snooze")) == 1, "one at a time"
    rig.reply("ads.snooze", next_up(in_s=45 + 300, snoozes=2, next_snooze_at=MS + 1_800_000))
    assert b.heading.text() == "Next ad in 5 min (1:00 long)"
    assert b.property("cwRole") is None, "pushed back past the warning"
    assert b.snooze.text() == "Snooze (2 left)" and b.snooze.isEnabled()
    assert b.when.text() == "another snooze in 30 min"
    assert b.result.isHidden()


@pytest.mark.parametrize(
    ("code", "why", "said"),
    [
        (409, "not live: Twitch only snoozes a live channel's next ad", None),
        (409, "no ad break is scheduled", None),
        (409, "no snoozes left", None),
        (409, "missing scope channel:manage:ads — sign in to Twitch again", None),
        (502, "Twitch couldn't be reached", None),
        (
            404,
            "ad breaks need a Twitch sign-in, and this engine has none",
            "Couldn't snooze: this engine has no Twitch sign-in",
        ),
    ],
)
def test_a_refused_snooze_says_why(rig, code, why, said):
    bar = start(rig, next_up())
    bar.ads.snooze.click()
    rig.reply("ads.snooze", error=why, code=code)
    assert bar.ads.result.isVisible()
    assert bar.ads.result.text() == (said or f"Couldn't snooze: {why}")
    assert bar.ads.result.property("cwRole") == "danger"
    assert bar.ads.snooze.isEnabled(), "free to try again"
    # The next press clears it.
    bar.ads.snooze.click()
    assert bar.ads.result.isHidden()


def test_a_missing_scope_on_snooze_turns_scopes_ok_off(rig):
    bar = start(rig, next_up())
    bar.ads.snooze.click()
    why = "missing scope channel:manage:ads"
    # The engine sends the event before the error.
    rig.send({"event": "ads", "data": next_up(scopes_ok=False, message=why)})
    rig.reply("ads.snooze", error=why, code=409)
    assert bar.ads.detail.text().splitlines()[0] == why
    assert bar.ads.detail.property("cwRole") == "warning"
    assert bar.ads.result.text() == f"Couldn't snooze: {why}"


def test_no_snoozes_left_disables_it_and_says_when_the_next_comes(rig):
    bar = start(rig, next_up(snoozes=0, next_snooze_at=MS + 4 * 60_000 + 30_000))
    assert bar.ads.snooze.text() == "Snooze (0 left)"
    assert not bar.ads.snooze.isEnabled()
    assert bar.ads.when.isVisible() and bar.ads.when.text() == "next snooze in 4 min"
    bar.ads.snooze.click()
    assert rig.calls("ads.snooze") == []


def test_nothing_scheduled_leaves_snooze_off(rig):
    bar = start(rig, ads(snoozes_left=3))
    assert bar.ads.heading.text() == "No ad break scheduled"
    assert not bar.ads.snooze.isEnabled()


# ---- scopes, sign-ins, older engines, off air ----


def test_a_sign_in_without_the_ad_scopes_says_to_sign_in_again(rig):
    bar = start(rig, ads(scopes_ok=False))
    assert bar.ads.isVisible()
    assert bar.ads.detail.text() == SCOPES_WORDS
    rig.send({"event": "ads", "data": ads(scopes_ok=False, message="needs channel:read:ads")})
    assert bar.ads.detail.text() == "needs channel:read:ads"


def test_a_schedule_that_couldnt_be_read_says_so_quietly(rig):
    bar = start(rig, ads(message="Twitch couldn't be reached"))
    assert bar.ads.detail.text() == "Twitch couldn't be reached"
    assert bar.ads.detail.property("cwRole") == "muted"
    assert bar.ads.snooze.isHidden()


@pytest.mark.parametrize(
    ("why", "code"), [("no method `ads.get`", None), ("unknown method", None), ("not found", 404)]
)
def test_an_older_engine_shows_nothing(rig, why, code):
    bar = start(rig)
    rig.reply("ads.get", error=why, code=code)
    assert rig.engine.state["ads"] is None
    assert not bar.ads.isVisible()


def test_no_twitch_sign_in_shows_nothing(rig):
    bar = start(rig, hello=live_hello(twitch={"signed_in": False, "scopes": []}))
    rig.reply("ads.get", ads(message="not signed in to Twitch: no ad schedule"))
    assert not bar.ads.isVisible()
    # Platforms off says the same.
    status = {"units": {}, "platforms": {"twitch": {"disabled": True, "signed_in": False}}}
    rig.send({"event": "status", "data": status})
    assert not bar.ads.isVisible()
    # Signing in brings it.
    status["platforms"]["twitch"] = {"signed_in": True, "ads": "ready"}
    rig.send({"event": "status", "data": status})
    rig.send({"event": "ads", "data": next_up()})
    assert bar.ads.isVisible()


def test_off_air_shows_nothing_and_forgets_a_refusal(rig):
    bar = start(rig, next_up())
    bar.ads.snooze.click()
    rig.reply("ads.snooze", error="no snoozes left", code=409)
    assert bar.ads.result.isVisible()
    rig.send({"event": "ads", "data": ads(live=False)})
    assert not bar.ads.isVisible()
    assert not bar.ads.tick.isActive()
    assert bar.ads.error == ""
    rig.send({"event": "ads", "data": next_up()})
    assert bar.ads.result.isHidden()


def test_off_air_from_the_start(rig):
    bar = start(rig, ads(live=False, scopes_ok=False), hello=live_hello(live=False))
    assert not bar.ads.isVisible(), "not even the scopes line"


def test_a_dropped_connection_hides_it_and_a_reconnect_asks_again(rig):
    bar = start(rig, in_break())
    assert bar.ads.isVisible()
    rig.sockets[-1].disconnected.emit()
    assert not bar.ads.isVisible()
    rig.qtbot.waitUntil(lambda: len(rig.sockets) == 2, timeout=3000)
    rig.sockets[-1].connected.emit()
    rig.send({"event": "hello", "data": live_hello()})
    assert rig.calls("ads.get"), "the new connection asks"
    rig.reply("ads.get", in_break())
    assert bar.ads.isVisible()
