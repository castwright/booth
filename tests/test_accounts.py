"""The Accounts view against a fake engine: each platform's sign-in, its connections, the
YouTube quota, and the sign-in button that explains the command for now."""

import copy

import pytest

from castwright_desk.panels import AccountsPanel
from castwright_desk.panels.accounts import (
    LIVE_POLL_MS,
    SIGN_IN_ISSUE,
    quota_text,
)
from test_panels import HELLO, Rig

EVENT_SCOPES = ["bits:read", "channel:read:subscriptions", "moderator:read:followers"]


def hello(status=None, live=None):
    h = copy.deepcopy(HELLO)
    h["status"] = status
    h["live"] = live
    return h


def twitch(**t):
    return {"units": {}, "platforms": {"twitch": t}}


def text(panel, name):
    from PySide6.QtWidgets import QLabel

    return panel.findChild(QLabel, name).text()


def level(panel, name):
    from PySide6.QtWidgets import QLabel

    return panel.findChild(QLabel, name).property("cwLevel") or None


def button(panel, platform):
    from PySide6.QtWidgets import QPushButton

    return panel.findChild(QPushButton, f"{platform}SignIn")


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def start(rig, status=None, live=None):
    return rig.start(AccountsPanel(), hello(status, live))


# ---- Twitch ----


def test_twitch_signed_in_with_every_scope_and_eventsub_connected(rig):
    p = start(
        rig,
        twitch(
            events="ready",
            eventsub={
                "state": "live",
                "subscribed": ["channel.follow", "channel.subscribe", "channel.cheer"],
                "events": 4,
                "reconnects": 0,
                "restarts": 0,
            },
            counts={"state": "live", "viewers": 12, "reads": 3, "errors": 0},
        ),
    )
    assert text(p, "twitchSignInState") == "Signed in"
    assert level(p, "twitchSignInState") == "ok"
    assert text(p, "twitchScopes") == "Has every event scope"
    assert not button(p, "twitch").isVisibleTo(p)
    assert text(p, "eventsubState") == "Connected · 3 subscriptions"
    assert level(p, "eventsubState") == "ok"
    assert text(p, "twitchCountsState") == "Reading"


def test_twitch_sign_in_again_lists_the_missing_scopes(rig):
    msg = "sign in to Twitch again to read events (`castwright-engine twitch-login`): …"
    p = start(
        rig,
        twitch(
            events="sign_in_again",
            missing_scopes=EVENT_SCOPES[:2],
            message=msg,
            eventsub={"state": "waiting", "message": msg, "subscribed": []},
        ),
    )
    assert text(p, "twitchSignInState") == "Sign in again"
    assert level(p, "twitchSignInState") == "warning"
    assert text(p, "twitchScopes") == "Missing: bits:read, channel:read:subscriptions"
    assert text(p, "eventsubDetail") == msg
    b = button(p, "twitch")
    assert b.isVisibleTo(p) and b.text() == "Sign in again"
    assert text(p, "eventsubState") == "Waiting for sign-in"


def test_twitch_not_signed_in(rig):
    why = "not signed in to Twitch (`castwright-engine twitch-login`)"
    p = start(rig, twitch(eventsub={"state": "waiting", "message": why, "subscribed": []}))
    assert text(p, "twitchSignInState") == "Not signed in"
    assert button(p, "twitch").text() == "Sign in"
    assert text(p, "eventsubDetail") == why


def test_twitch_refused_sign_in_and_unknown_scopes(rig):
    p = start(rig, twitch(counts={"state": "signed_out", "message": "401 from Twitch"}))
    assert text(p, "twitchSignInState") == "Twitch refused the sign-in"
    assert level(p, "twitchSignInState") == "danger"
    assert text(p, "twitchCountsState") == "Signed out"

    rig.send({"event": "status", "data": twitch(events="unknown", message="validate failed")})
    assert text(p, "twitchSignInState") == "Signed in, scopes unchecked"
    assert button(p, "twitch").text() == "Sign in again"


def test_eventsub_reconnecting_revoked_and_refused(rig):
    p = start(
        rig,
        twitch(
            events="ready",
            eventsub={"state": "offline", "retry_in_ms": 4000, "message": "network error"},
        ),
    )
    assert text(p, "eventsubState") == "Reconnecting in 4 s"
    assert level(p, "eventsubState") == "warning"
    assert text(p, "eventsubDetail") == "network error"

    rig.send(
        {
            "event": "status",
            "data": twitch(
                events="ready",
                eventsub={
                    "state": "live",
                    "subscribed": ["channel.follow"],
                    "revoked": {"channel.cheer": "authorization_revoked"},
                    "failed": {"channel.raid": "403"},
                },
            ),
        }
    )
    assert level(p, "eventsubState") == "danger"
    assert "Revoked: channel.cheer" in text(p, "eventsubDetail")
    assert "Refused: channel.raid (403)" in text(p, "eventsubDetail")


def test_an_engine_without_platforms(rig):
    p = start(rig, {"units": {}})
    assert text(p, "twitchSignInState") == "Not reported by this engine"
    assert not button(p, "twitch").isVisibleTo(p)
    assert text(p, "eventsubState") == "Not running"


# ---- YouTube ----


def yt_live(events=None, counts=None):
    live = {"live": True, "since_unix": 1, "youtube": [{"output": "youtube", "state": "live"}]}
    if events is not None:
        live["youtube_events"] = events
    if counts is not None:
        live["youtube_counts"] = counts
    return live


QUOTA = {"day": "2026-12-06", "used": 1200, "budget": 10_000, "warning": False, "cut": False}


def test_youtube_reading_with_quota_under_the_marks(rig):
    p = start(
        rig,
        twitch(events="ready"),
        yt_live(
            {"state": "reading", "opens": 2, "quota": QUOTA}, {"state": "live", "quota": QUOTA}
        ),
    )
    assert text(p, "youtubeSignInState") == "Signed in"
    assert text(p, "youtubeEventsState") == "Reading chat"
    assert text(p, "youtubeCountsState") == "Reading"
    assert text(p, "quotaLabel").startswith("1,200 of 10,000 units (12 %)")
    assert "2026-12-06" in text(p, "quotaLabel")
    assert level(p, "quotaLabel") is None
    assert p.quota_gauge.share == pytest.approx(0.12)


def test_youtube_quota_warning_then_cut(rig):
    warn = {**QUOTA, "used": 7100, "warning": True}
    p = start(rig, None, yt_live({"state": "reading", "quota": warn}))
    assert level(p, "quotaLabel") == "warning"
    assert "past 70 %" in text(p, "quotaLabel")
    assert p.quota_gauge.level == "warning"

    cut = {**QUOTA, "used": 8960, "warning": True, "cut": True}
    rig.send({"event": "live", "data": yt_live({"state": "paused", "quota": cut})})
    assert level(p, "quotaLabel") == "danger"
    assert "cut at 90 %" in text(p, "quotaLabel")
    assert text(p, "youtubeEventsState") == "Paused for quota"
    assert level(p, "youtubeEventsState") == "danger"


def test_youtube_not_signed_in_comes_from_the_readers(rig):
    why = "not signed in to YouTube — run `castwright-engine youtube-login`"
    p = start(rig, None, yt_live({"state": "error", "error": why, "quota": QUOTA}))
    assert text(p, "youtubeSignInState") == "Not signed in"
    assert level(p, "youtubeSignInState") == "danger"
    assert button(p, "youtube").text() == "Sign in"
    assert text(p, "youtubeEventsState") == "Error"
    assert text(p, "youtubeEventsDetail") == why


def test_youtube_off_air_has_no_readers_or_quota(rig):
    p = start(rig, None, {"live": False, "since_unix": None})
    assert text(p, "youtubeSignInState") == "Shown once a YouTube broadcast starts"
    assert text(p, "youtubeEventsState") == "Not running (no broadcast)"
    assert text(p, "quotaLabel") == "Counted once a YouTube reader runs"


def test_quota_text_marks():
    assert quota_text({"used": 0, "budget": 100})[1] is None
    assert quota_text({"used": 70, "budget": 100, "warning": True})[1] == "warning"
    assert quota_text({"used": 90, "budget": 100, "warning": True, "cut": True})[1] == "danger"


def test_live_is_asked_for_again_while_shown(rig, qtbot):
    p = start(rig, None, yt_live({"state": "reading", "quota": QUOTA}))
    assert p.poll.isActive() and p.poll.interval() == LIVE_POLL_MS
    p.poll.timeout.emit()
    assert rig.calls("live.get")
    moved = {**QUOTA, "used": 7500, "warning": True}
    rig.reply("live.get", yt_live({"state": "reading", "quota": moved}))
    assert "7,500" in text(p, "quotaLabel")
    p.hide()
    assert not p.poll.isActive()


# ---- the rest ----


def test_streamelements_and_relay_until_the_engine_has_them(rig):
    p = start(rig, {"units": {}})
    assert "castwright/castwright#227" in text(p, "streamelementsState")
    assert "castwright/castwright#243" in text(p, "relayState")

    rig.send(
        {
            "event": "status",
            "data": {
                "units": {},
                "platforms": {"streamelements": {"state": "connected"}},
                "relay": {"state": "error", "message": "bad secret"},
            },
        }
    )
    assert text(p, "streamelementsState") == "Connected"
    assert level(p, "streamelementsState") == "ok"
    assert level(p, "relayState") == "danger"
    assert text(p, "relayDetail") == "bad secret"


def test_sign_in_button_explains_the_command_and_sends_nothing(rig):
    p = start(rig, twitch(eventsub={"state": "waiting", "subscribed": []}))
    sent = len(rig.calls())
    help_ = p.twitch.help
    assert not help_.isVisible()
    button(p, "twitch").click()
    assert help_.isVisible()
    assert "castwright-engine twitch-login" in help_.text()
    assert SIGN_IN_ISSUE in help_.text()
    assert len(rig.calls()) == sent
    button(p, "twitch").click()
    assert not help_.isVisible()


def test_disconnected_says_so(rig):
    p = start(rig, twitch(events="ready"))
    assert not p.offline.isVisible()
    rig.sockets[-1].disconnected.emit()
    assert p.offline.isVisible()
