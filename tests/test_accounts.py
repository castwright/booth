"""The Accounts view against a fake engine: each platform's sign-in, its connections, the
YouTube quota, and signing in to Twitch and YouTube from the booth (code screen, countdown,
Cancel, every `accounts` state, and the engine's refusal shown as it is)."""

import copy

import pytest
from PySide6.QtWidgets import QLabel

from castwright_booth.panels import AccountsPanel
from castwright_booth.panels.accounts import (
    LIVE_POLL_MS,
    countdown,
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


def test_relay_until_the_engine_has_it(rig):
    p = start(rig, {"units": {}})
    assert "castwright/castwright#243" in text(p, "relayState")

    rig.send(
        {
            "event": "status",
            "data": {"units": {}, "relay": {"state": "error", "message": "bad secret"}},
        }
    )
    assert level(p, "relayState") == "danger"
    assert text(p, "relayDetail") == "bad secret"


# ---- StreamElements (booth#68, castwright/castwright#227) ----

SE_LOGIN = "castwright-engine streamelements-login"


def se(**s):
    return {"units": {}, "platforms": {"streamelements": s}}


def se_shown(p, name):
    return not p.findChild(QLabel, name).isHidden()


def test_streamelements_from_an_engine_without_it(rig):
    p = start(rig, {"units": {}})
    assert text(p, "streamelementsSignInState") == "Not reported by this engine"
    assert "castwright/castwright#227" in text(p, "streamelementsSignInDetail")
    assert text(p, "seSocketState") == "Not running"
    assert text(p, "seTipsState") == "None"
    assert button(p, "streamelements").isHidden()


def test_streamelements_not_signed_in_points_to_the_command(rig):
    p = start(
        rig,
        se(state="waiting", signed_in=False, message="no StreamElements token", tips=0, tests=0),
    )
    assert text(p, "streamelementsSignInState") == "Not signed in"
    assert level(p, "streamelementsSignInState") == "warning"
    assert SE_LOGIN in text(p, "streamelementsSignInDetail")
    assert text(p, "seSocketState") == "Waiting for a token"
    assert level(p, "seSocketState") == "warning"
    # The why is said once, on the sign-in line.
    assert not se_shown(p, "seSocketDetail")
    # No button: the token can only go in on the engine's machine.
    assert button(p, "streamelements").isHidden()


def test_streamelements_refused_token_says_to_store_a_new_one(rig):
    p = start(
        rig,
        se(state="waiting", signed_in=True, message="StreamElements refused the token: 401"),
    )
    assert text(p, "streamelementsSignInState") == "StreamElements refused the token"
    assert level(p, "streamelementsSignInState") == "danger"
    detail = text(p, "streamelementsSignInDetail")
    assert "401" in detail
    assert SE_LOGIN in detail
    assert button(p, "streamelements").isHidden()


def test_streamelements_connecting_then_live_with_counts(rig):
    p = start(rig, se(state="connecting", signed_in=True, tips=0, tests=0, ignored=0))
    assert text(p, "streamelementsSignInState") == "Signed in"
    assert level(p, "streamelementsSignInState") == "ok"
    assert text(p, "seSocketState") == "Connecting"
    assert level(p, "seSocketState") == "warning"
    assert text(p, "seTipsState") == "0 tips · 0 tests"

    rig.send(
        {
            "event": "status",
            "data": se(
                state="live",
                signed_in=True,
                channel="5f1e2d3c",
                tips=3,
                tests=1,
                ignored=4,
                restarts=0,
            ),
        }
    )
    assert text(p, "seSocketState") == "Connected"
    assert level(p, "seSocketState") == "ok"
    assert not se_shown(p, "seSocketDetail")
    assert text(p, "streamelementsSignInDetail") == "Channel 5f1e2d3c"
    assert text(p, "seTipsState") == "3 tips · 1 test"
    assert text(p, "seTipsDetail") == "4 relayed Twitch events ignored"
    assert button(p, "streamelements").isHidden()


def test_streamelements_offline_retrying(rig):
    p = start(
        rig,
        se(
            state="offline",
            signed_in=True,
            message="socket closed",
            retry_in_ms=4000,
            restarts=2,
            tips=1,
            tests=0,
            ignored=1,
        ),
    )
    assert text(p, "seSocketState") == "Reconnecting in 4 s"
    assert level(p, "seSocketState") == "warning"
    assert text(p, "seSocketDetail") == "socket closed · 2 reconnects"
    assert text(p, "seTipsState") == "1 tip · 0 tests"
    assert text(p, "seTipsDetail") == "1 relayed Twitch event ignored"
    # Still signed in: a dropped socket isn't a sign-in problem.
    assert text(p, "streamelementsSignInState") == "Signed in"


def test_streamelements_off(rig):
    p = start(
        rig,
        se(state="off", disabled=True, signed_in=False, message="CASTWRIGHT_PLATFORMS=off"),
    )
    assert text(p, "streamelementsSignInState") == "Off on this engine"
    assert text(p, "streamelementsSignInDetail") == "CASTWRIGHT_PLATFORMS=off"
    assert text(p, "seSocketState") == "Off"
    assert level(p, "seSocketState") is None
    assert text(p, "seTipsState") == "None"
    assert button(p, "streamelements").isHidden()


# ---- Streamlabs (booth#96, castwright/castwright#433) ----

SL_LOGIN = "castwright-engine streamlabs-login"


def sl(**s):
    return {"units": {}, "platforms": {"streamlabs": s}}


def test_streamlabs_from_an_engine_without_it(rig):
    p = start(rig, se(state="live", signed_in=True))
    assert text(p, "streamlabsSignInState") == "Not reported by this engine"
    assert "castwright/castwright#433" in text(p, "streamlabsSignInDetail")
    assert text(p, "slSocketState") == "Not running"
    assert text(p, "slTipsState") == "None"
    assert button(p, "streamlabs").isHidden()
    # StreamElements next to it is unaffected.
    assert text(p, "seSocketState") == "Connected"


def test_streamlabs_not_signed_in_points_to_its_command(rig):
    p = start(
        rig,
        sl(state="waiting", signed_in=False, message="no Streamlabs token", tips=0, tests=0),
    )
    assert text(p, "streamlabsSignInState") == "Not signed in"
    assert level(p, "streamlabsSignInState") == "warning"
    assert SL_LOGIN in text(p, "streamlabsSignInDetail")
    assert text(p, "slSocketState") == "Waiting for a token"
    assert not se_shown(p, "slSocketDetail")
    assert button(p, "streamlabs").isHidden()


def test_streamlabs_refused_token_says_to_store_a_new_one(rig):
    why = "Streamlabs refused the token; store a new one (Authentication error)"
    p = start(rig, sl(state="waiting", signed_in=True, message=why, restarts=1))
    assert text(p, "streamlabsSignInState") == "Streamlabs refused the token"
    assert level(p, "streamlabsSignInState") == "danger"
    detail = text(p, "streamlabsSignInDetail")
    assert "Authentication error" in detail
    assert SL_LOGIN in detail
    assert text(p, "slSocketDetail") == "1 reconnect"
    assert button(p, "streamlabs").isHidden()


def test_streamlabs_live_with_counts_and_no_channel(rig):
    p = start(rig, sl(state="connecting", signed_in=True, tips=0, tests=0, ignored=0))
    assert text(p, "slSocketState") == "Connecting"
    rig.send(
        {
            "event": "status",
            "data": sl(state="live", signed_in=True, tips=2, tests=1, ignored=7, restarts=0),
        }
    )
    assert text(p, "streamlabsSignInState") == "Signed in"
    assert level(p, "streamlabsSignInState") == "ok"
    assert not se_shown(p, "streamlabsSignInDetail"), "Streamlabs has no channel id"
    assert text(p, "slSocketState") == "Connected"
    assert level(p, "slSocketState") == "ok"
    assert text(p, "slTipsState") == "2 tips · 1 test"
    assert text(p, "slTipsDetail") == "7 relayed events ignored"


def test_streamlabs_offline_retrying(rig):
    p = start(
        rig,
        sl(
            state="offline",
            signed_in=True,
            message="Streamlabs closed the socket",
            retry_in_ms=8000,
            restarts=3,
            tips=1,
            tests=0,
            ignored=1,
        ),
    )
    assert text(p, "slSocketState") == "Reconnecting in 8 s"
    assert level(p, "slSocketState") == "warning"
    assert text(p, "slSocketDetail") == "Streamlabs closed the socket · 3 reconnects"
    assert text(p, "slTipsDetail") == "1 relayed event ignored"
    assert text(p, "streamlabsSignInState") == "Signed in"


def test_streamlabs_off(rig):
    off = "Twitch, YouTube, StreamElements and Streamlabs are off on this engine"
    p = start(rig, sl(state="off", disabled=True, signed_in=False, message=off))
    assert text(p, "streamlabsSignInState") == "Off on this engine"
    assert text(p, "streamlabsSignInDetail") == off
    assert text(p, "slSocketState") == "Off"
    assert text(p, "slTipsState") == "None"
    assert button(p, "streamlabs").isHidden()


# ---- Twitch sign-in from the booth ----

WAITING = {
    "platform": "twitch",
    "state": "waiting",
    "user_code": "ABCD-EFGH",
    "verification_uri": "https://www.twitch.tv/activate",
    "expires_in": 1800,
    "message": "open https://www.twitch.tv/activate and enter ABCD-EFGH",
}
NOT_SIGNED_IN = twitch(signed_in=False, account=None, scopes=[], sign_in=None)


def code_shown(p):
    return p.twitch.code.isVisibleTo(p)


def accounts(rig, state, **extra):
    rig.send({"event": "accounts", "data": {"platform": "twitch", "state": state, **extra}})


def test_sign_in_shows_the_code_and_cancel_closes_it(rig):
    p = start(rig, NOT_SIGNED_IN)
    assert text(p, "twitchSignInState") == "Not signed in"
    assert not code_shown(p)
    button(p, "twitch").click()
    (call,) = rig.calls("accounts.sign-in")
    # Only the platform goes: no client ID, and never a token.
    assert call["params"] == {"platform": "twitch"}
    rig.reply("accounts.sign-in", WAITING)

    assert code_shown(p)
    assert text(p, "twitchUserCode") == "ABCD-EFGH"
    assert 'href="https://www.twitch.tv/activate"' in text(p, "twitchVerifyLink")
    assert text(p, "twitchCountdown") in ("Expires in 30:00", "Expires in 29:59")
    assert p.ticker.isActive()
    assert not button(p, "twitch").isVisibleTo(p)

    from PySide6.QtWidgets import QPushButton

    p.findChild(QPushButton, "twitchCancel").click()
    assert rig.calls("accounts.cancel")[-1]["params"] == {"platform": "twitch"}
    rig.reply("accounts.cancel", {"platform": "twitch", "cancelled": True})
    # The event closes it, here and on every other booth.
    assert code_shown(p)
    accounts(rig, "cancelled", message="sign-in cancelled")
    assert not code_shown(p)
    assert not p.ticker.isActive()
    assert text(p, "twitchSignInResult") == "Sign-in cancelled."
    assert button(p, "twitch").isVisibleTo(p)


def test_a_sign_in_started_elsewhere_shows_here_and_closes_when_signed_in(rig):
    p = start(rig, NOT_SIGNED_IN)
    rig.send({"event": "accounts", "data": WAITING})
    assert code_shown(p)
    assert text(p, "twitchUserCode") == "ABCD-EFGH"
    accounts(rig, "signed_in", account="yolorepair", message="signed in as yolorepair")
    assert not code_shown(p)
    assert text(p, "twitchSignInResult") == "Signed in as yolorepair."
    assert level(p, "twitchSignInResult") == "ok"

    rig.send(
        {
            "event": "status",
            "data": twitch(
                signed_in=True,
                account="yolorepair",
                scopes=EVENT_SCOPES,
                events="ready",
                sign_in=None,
            ),
        }
    )
    assert text(p, "twitchSignInState") == "Signed in as yolorepair"
    assert text(p, "twitchScopes") == "Granted: " + ", ".join(EVENT_SCOPES)


@pytest.mark.parametrize(
    ("state", "message", "words", "lvl"),
    [
        ("expired", "the code expired", "The code ran out", "warning"),
        ("denied", "declined on Twitch", "The sign-in was declined on Twitch.", "danger"),
        ("error", "Twitch said 500", "Sign-in failed: Twitch said 500", "danger"),
    ],
)
def test_a_sign_in_that_ends_badly_closes_the_code(rig, state, message, words, lvl):
    p = start(rig, NOT_SIGNED_IN)
    button(p, "twitch").click()
    rig.reply("accounts.sign-in", WAITING)
    assert code_shown(p)
    accounts(rig, state, message=message)
    assert not code_shown(p)
    assert text(p, "twitchSignInResult").startswith(words)
    assert level(p, "twitchSignInResult") == lvl
    # Signing in again clears the old outcome.
    button(p, "twitch").click()
    assert not p.twitch.result.isVisibleTo(p)


def test_a_booth_connecting_mid_sign_in_shows_the_code_from_status(rig):
    p = start(rig, twitch(signed_in=False, scopes=[], sign_in=WAITING))
    assert code_shown(p)
    assert text(p, "twitchUserCode") == "ABCD-EFGH"
    # A status without it doesn't close it: only the `accounts` events do.
    rig.send({"event": "status", "data": NOT_SIGNED_IN})
    assert code_shown(p)
    # The engine comes back with no sign-in waiting: its hello is the truth.
    rig.restart(hello(NOT_SIGNED_IN))
    assert not code_shown(p)


def test_status_brings_a_code_this_booth_missed(rig):
    p = start(rig, NOT_SIGNED_IN)
    rig.send({"event": "status", "data": twitch(signed_in=False, scopes=[], sign_in=WAITING)})
    assert code_shown(p)


def test_a_sign_in_the_engine_refuses_says_why(rig):
    p = start(rig, NOT_SIGNED_IN)
    button(p, "twitch").click()
    rig.reply("accounts.sign-in", error="no Twitch client ID: add `[twitch] client_id`")
    assert not code_shown(p)
    assert "no Twitch client ID" in text(p, "twitchSignInResult")
    assert level(p, "twitchSignInResult") == "danger"


def test_cancel_with_nothing_waiting_closes_the_code_here(rig):
    p = start(rig, NOT_SIGNED_IN)
    button(p, "twitch").click()
    rig.reply("accounts.sign-in", WAITING)
    p.twitch.code.cancel.click()
    rig.reply("accounts.cancel", {"platform": "twitch", "cancelled": False})
    assert not code_shown(p)


def test_the_same_code_twice_keeps_its_clock(rig, monkeypatch):
    import castwright_booth.engine as engine_mod

    now = [1000.0]
    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: now[0])
    p = start(rig, NOT_SIGNED_IN)
    button(p, "twitch").click()
    rig.reply("accounts.sign-in", WAITING)
    assert text(p, "twitchCountdown") == "Expires in 30:00"
    now[0] += 61
    p.ticker.timeout.emit()
    assert text(p, "twitchCountdown") == "Expires in 28:59"
    # A second booth asks and gets the same code with what's left of it.
    rig.send({"event": "accounts", "data": {**WAITING, "expires_in": 1740}})
    assert text(p, "twitchCountdown") == "Expires in 28:59"
    now[0] += 1800
    p.ticker.timeout.emit()
    assert text(p, "twitchCountdown") == "Code expired"


def test_countdown_words():
    assert countdown(1800) == "30:00"
    assert countdown(59.2) == "1:00"
    assert countdown(0) == "0:00"
    assert countdown(-5) == "0:00"


def test_sign_in_again_shows_granted_and_missing_scopes(rig):
    p = start(
        rig,
        twitch(
            signed_in=True,
            account="yolorepair",
            scopes=["channel:manage:broadcast"],
            events="sign_in_again",
            missing_scopes=["bits:read"],
        ),
    )
    assert text(p, "twitchSignInState") == "Sign in again (yolorepair)"
    assert text(p, "twitchScopes") == "Missing: bits:read\nGranted: channel:manage:broadcast"
    button(p, "twitch").click()
    assert rig.calls("accounts.sign-in")


def test_signed_in_before_the_engine_connects(rig):
    p = start(rig, twitch(signed_in=True, account=None, scopes=[]))
    assert text(p, "twitchSignInState") == "Signed in"
    assert button(p, "twitch").text() == "Sign in again"


def test_the_booth_keeps_no_token(rig):
    p = start(rig, NOT_SIGNED_IN)
    button(p, "twitch").click()
    rig.reply("accounts.sign-in", WAITING)
    accounts(rig, "signed_in", account="yolorepair")
    assert "token" not in repr(rig.engine.state["sign_in"]).lower()
    assert "token" not in repr(rig.engine.state["sign_in_result"]).lower()
    assert p.twitch.code.isHidden()


def test_disconnected_says_so(rig):
    p = start(rig, twitch(events="ready"))
    assert not p.offline.isVisible()
    rig.sockets[-1].disconnected.emit()
    assert p.offline.isVisible()


# ---- YouTube sign-in from the booth (castwright/castwright#272) ----

YT_WAITING = {
    "platform": "youtube",
    "state": "waiting",
    "user_code": "WXYZ-ABCD",
    "verification_uri": "https://www.google.com/device",
    "expires_in": 1800,
    "message": "open https://www.google.com/device and enter WXYZ-ABCD",
}
NO_CLIENT = (
    'no YouTube client for signing in from the desk: create an OAuth client of type "TVs and '
    'Limited Input devices" in Google Cloud Console (same project, YouTube Data API v3 '
    "enabled), then store it on the engine's machine with `castwright-engine "
    "youtube-device-client`, or set `[youtube] device_client_id` and "
    "`device_client_secret_ref` in the config. Until then, `castwright-engine youtube-login` "
    "still signs in on the engine's machine"
)


def youtube(**y):
    return {"units": {}, "platforms": {"youtube": y}}


YT_NOT_SIGNED_IN = youtube(signed_in=False, account=None, channel=None, scopes=[], sign_in=None)
YT_SIGNED_IN = youtube(
    signed_in=True,
    account="YOLO Repair",
    channel="UCabc123",
    scopes=["youtube", "youtube.readonly"],
    sign_in=None,
)


def yt_code_shown(p):
    return p.youtube.code.isVisibleTo(p)


def yt_accounts(rig, state, **extra):
    rig.send({"event": "accounts", "data": {"platform": "youtube", "state": state, **extra}})


def test_youtube_status_shows_the_channel_and_scopes(rig):
    p = start(rig, YT_SIGNED_IN)
    assert text(p, "youtubeSignInState") == "Signed in as YOLO Repair"
    assert level(p, "youtubeSignInState") == "ok"
    assert text(p, "youtubeSignInDetail") == "Channel UCabc123"
    assert text(p, "youtubeScopes") == "Granted: youtube, youtube.readonly"
    assert not button(p, "youtube").isVisibleTo(p)


def test_youtube_status_before_and_without_a_sign_in(rig):
    p = start(rig, youtube(signed_in=None, account=None, channel=None, scopes=[]))
    assert text(p, "youtubeSignInState") == "Checking…"
    assert not button(p, "youtube").isVisibleTo(p)

    rig.send({"event": "status", "data": YT_NOT_SIGNED_IN})
    assert text(p, "youtubeSignInState") == "Not signed in"
    assert button(p, "youtube").text() == "Sign in"

    # Stored, but the channel couldn't be looked up.
    rig.send({"event": "status", "data": youtube(signed_in=True, account=None, scopes=[])})
    assert text(p, "youtubeSignInState") == "Signed in"
    assert button(p, "youtube").text() == "Sign in again"


def test_youtube_with_platforms_off(rig):
    off = "platform sign-ins are off (CASTWRIGHT_PLATFORMS=off)"
    p = start(
        rig,
        youtube(disabled=True, signed_in=False, account=None, channel=None, scopes=[], message=off),
    )
    assert text(p, "youtubeSignInState") == "Off on this engine"
    assert text(p, "youtubeSignInDetail") == off
    assert not button(p, "youtube").isVisibleTo(p)


def test_youtube_sign_in_shows_the_code_and_closes_when_signed_in(rig):
    p = start(rig, YT_NOT_SIGNED_IN)
    button(p, "youtube").click()
    (call,) = rig.calls("accounts.sign-in")
    assert call["params"] == {"platform": "youtube"}
    rig.reply("accounts.sign-in", YT_WAITING)

    assert yt_code_shown(p)
    assert not code_shown(p)
    assert text(p, "youtubeUserCode") == "WXYZ-ABCD"
    assert 'href="https://www.google.com/device"' in text(p, "youtubeVerifyLink")
    assert text(p, "youtubeCountdown") in ("Expires in 30:00", "Expires in 29:59")
    assert p.ticker.isActive()
    assert not button(p, "youtube").isVisibleTo(p)
    assert "Google" in p.youtube.code.findChildren(type(p.youtube.result))[0].text()

    yt_accounts(rig, "signed_in", account="YOLO Repair", message="signed in as YOLO Repair")
    assert not yt_code_shown(p)
    assert not p.ticker.isActive()
    assert text(p, "youtubeSignInResult") == "Signed in as YOLO Repair."
    assert level(p, "youtubeSignInResult") == "ok"

    rig.send({"event": "status", "data": YT_SIGNED_IN})
    assert text(p, "youtubeSignInState") == "Signed in as YOLO Repair"
    assert text(p, "youtubeScopes") == "Granted: youtube, youtube.readonly"


def test_youtube_code_that_expires(rig, monkeypatch):
    import castwright_booth.engine as engine_mod

    now = [1000.0]
    monkeypatch.setattr(engine_mod.time, "monotonic", lambda: now[0])
    p = start(rig, YT_NOT_SIGNED_IN)
    button(p, "youtube").click()
    rig.reply("accounts.sign-in", YT_WAITING)
    now[0] += 1801
    p.ticker.timeout.emit()
    assert text(p, "youtubeCountdown") == "Code expired"

    yt_accounts(rig, "expired", message="the code expired")
    assert not yt_code_shown(p)
    assert text(p, "youtubeSignInResult").startswith("The code ran out")
    assert level(p, "youtubeSignInResult") == "warning"
    assert button(p, "youtube").text() == "Sign in"


def test_youtube_cancel_closes_the_code(rig):
    p = start(rig, YT_NOT_SIGNED_IN)
    button(p, "youtube").click()
    rig.reply("accounts.sign-in", YT_WAITING)
    p.youtube.code.cancel.click()
    assert rig.calls("accounts.cancel")[-1]["params"] == {"platform": "youtube"}
    rig.reply("accounts.cancel", {"platform": "youtube", "cancelled": True})
    yt_accounts(rig, "cancelled", message="sign-in cancelled")
    assert not yt_code_shown(p)
    assert text(p, "youtubeSignInResult") == "Sign-in cancelled."
    assert button(p, "youtube").isVisibleTo(p)


def test_youtube_denied_is_declined_on_google(rig):
    p = start(rig, YT_NOT_SIGNED_IN)
    button(p, "youtube").click()
    rig.reply("accounts.sign-in", YT_WAITING)
    yt_accounts(rig, "denied", message="the sign-in was declined on Google")
    assert text(p, "youtubeSignInResult").startswith("The sign-in was declined on Google.")


def test_youtube_without_a_device_client_shows_the_engines_message(rig):
    p = start(rig, YT_NOT_SIGNED_IN)
    button(p, "youtube").click()
    rig.reply("accounts.sign-in", error=NO_CLIENT, code=400)
    assert not yt_code_shown(p)
    # As it is: it says what to create in Google Cloud and where to store it.
    assert text(p, "youtubeSignInResult") == NO_CLIENT
    assert level(p, "youtubeSignInResult") == "danger"
    # A paragraph that long wraps to its full height instead of being cut to one line.
    assert p.youtube.result.sizePolicy().hasHeightForWidth()
    assert button(p, "youtube").isVisibleTo(p)
    # Twitch's card isn't touched.
    assert not p.twitch.result.isVisibleTo(p)
    # Trying again clears it.
    button(p, "youtube").click()
    assert not p.youtube.result.isVisibleTo(p)


def test_a_youtube_code_from_status_and_two_codes_at_once(rig):
    status = {
        "units": {},
        "platforms": {
            "twitch": {"signed_in": False, "scopes": [], "sign_in": WAITING},
            "youtube": {"signed_in": False, "scopes": [], "sign_in": YT_WAITING},
        },
    }
    p = start(rig, status)
    assert code_shown(p) and yt_code_shown(p)
    assert text(p, "youtubeUserCode") == "WXYZ-ABCD"
    # Ending one leaves the other, and the countdown keeps going for it.
    accounts(rig, "cancelled")
    assert not code_shown(p) and yt_code_shown(p)
    assert p.ticker.isActive()
    yt_accounts(rig, "cancelled")
    assert not p.ticker.isActive()


def test_youtube_readers_saying_sign_in_again_win_over_status(rig):
    why = "YouTube refused the sign-in: sign in again (`castwright-engine youtube-login`)"
    p = start(rig, YT_SIGNED_IN, yt_live({"state": "error", "error": why}))
    assert text(p, "youtubeSignInState") == "Sign in again"
    assert level(p, "youtubeSignInState") == "danger"
    button(p, "youtube").click()
    assert rig.calls("accounts.sign-in")[-1]["params"] == {"platform": "youtube"}
