"""Pausing the recording from the top bar (castwright/castwright#783), against the synthetic
engine speaking the engine's wire format: ``record.pause`` / ``record.resume``, the ``record``
event, ``recording_paused`` on ``/live``, and the recording's time with pauses left out."""

import json

import pytest

from castwright_booth.engine import RecordClock
from castwright_booth.panels import StatsPanel
from castwright_booth.recording import clock
from castwright_booth.topbar import TopBar
from test_panels import HELLO, Rig

SINCE = 1_765_480_000


def live(recording=True, paused=False, old=False, on_air=True, ms=None, paused_ms=0):
    """``/live`` as the engine sends it. ``old``: an engine from before pausing. ``ms``: an
    engine from 0.1.123 on, which says the recorded (and paused) time itself."""
    out = {
        "live": on_air,
        "since_unix": SINCE if on_air else None,
        "recording": recording,
        "recording_since_unix": SINCE if recording else None,
    }
    if not old:
        out["recording_paused"] = recording and paused
    if recording and ms is not None:
        out["recording_ms"], out["recording_paused_ms"] = ms, paused_ms
    return out


def hello(**kw):
    h = json.loads(json.dumps(HELLO))
    h["live"] = live(**kw)
    return h


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def now():
    return Clock(SINCE + 60)


def start(rig, now, **kw):
    rig.engine.now = now
    bar = rig.start(TopBar(), hello(**kw))
    bar.resize(1100, 200)
    return bar


def record_event(state, **kw):
    return {"event": "record", "data": {**live(**kw), "state": state}}


# ---- the clock ----


def test_the_clock_leaves_paused_stretches_out():
    c = RecordClock()
    assert c.elapsed(SINCE) is None
    c.take(live(), SINCE + 10)
    assert c.elapsed(SINCE + 10) == 10
    c.take(live(paused=True), SINCE + 10)
    assert c.elapsed(SINCE + 40) == 10, "frozen while paused"
    c.take(live(paused=True), SINCE + 20)
    assert c.elapsed(SINCE + 40) == 10, "being told again changes nothing"
    c.take(live(), SINCE + 40)
    assert c.elapsed(SINCE + 45) == 15, "the 30 s pause doesn't count"
    # A new recording starts from nothing.
    c.take(live(recording=False), SINCE + 50)
    assert c.elapsed(SINCE + 50) is None
    c.take({**live(), "recording_since_unix": SINCE + 100}, SINCE + 100)
    assert c.elapsed(SINCE + 103) == 3
    assert clock(3725) == "1:02:05"


# ---- the control ----


def test_it_is_off_until_something_records(rig, now):
    bar = start(rig, now, recording=False)
    assert bar.record.isVisible()
    assert not bar.record.button.isEnabled()
    assert bar.record.button.toolTip() == "Nothing is recording"
    assert not bar.record.time.isVisible()
    bar.record.toggle()
    assert rig.calls("record.pause") == [], "nothing goes out with nothing recording"
    # A recording starts elsewhere (a deck key, going live): the control comes on.
    rig.send(record_event("recording"))
    assert bar.record.button.isEnabled()
    assert bar.record.time.text() == "REC 0:01:00"


def test_pause_and_resume_round_trip(rig, now):
    bar = start(rig, now)
    assert bar.record.button.text() == "Pause recording"
    bar.record.button.click()
    assert rig.calls("record.pause")[-1]["params"] == {}
    assert not bar.record.button.isEnabled(), "one at a time"
    assert bar.record.button.text() == "Pausing…"
    rig.reply("record.pause", {**live(paused=True), "changed": True})
    assert bar.record.button.isEnabled()
    assert bar.record.button.text() == "Resume recording"
    assert bar.record.time.text() == "Paused 0:01:00"
    assert "changed" not in rig.engine.state["live"], "the reply's flag isn't /live"

    now.t += 30
    bar.record.button.click()
    assert rig.calls("record.resume")
    assert bar.record.button.text() == "Resuming…"
    rig.reply("record.resume", {**live(), "changed": True})
    assert bar.record.button.text() == "Pause recording"
    assert bar.record.time.text() == "REC 0:01:00", "the 30 s paused don't count"
    assert not bar.record.result.isVisible()


def test_the_booths_own_press_isnt_echoed(rig, now):
    bar = start(rig, now)
    bar.record.button.click()
    # The engine's event comes before its reply: it says the same thing, nothing more.
    rig.send(record_event("paused", paused=True))
    assert bar.record.button.text() == "Pausing…", "still waiting on the reply"
    now.t += 5
    rig.reply("record.pause", {**live(paused=True), "changed": True})
    assert bar.record.button.text() == "Resume recording"
    assert len(rig.calls("record.pause")) == 1
    assert rig.calls("record.resume") == [], "an event never presses the button"
    assert rig.engine.recording_elapsed() == 60, "the pause started once"
    # Pausing twice from elsewhere: `changed: false`, and still no second pause.
    rig.send(record_event("paused", paused=True))
    assert rig.engine.recording_elapsed() == 60


def test_a_pause_from_elsewhere_shows(rig, now):
    bar = start(rig, now)
    rig.send(record_event("paused", paused=True))
    assert bar.record.button.text() == "Resume recording"
    assert bar.record.time.text() == "Paused 0:01:00"
    assert rig.calls("record.pause") == []
    now.t += 20
    bar.record.render()
    assert bar.record.time.text() == "Paused 0:01:00", "frozen"
    assert not bar.record._tick.isActive(), "a paused clock doesn't tick"
    rig.send(record_event("resumed"))
    assert bar.record.button.text() == "Pause recording"
    assert bar.record._tick.isActive()
    now.t += 5
    bar.record._tick.timeout.emit()
    assert bar.record.time.text() == "REC 0:01:05"
    # Stopping the recording (going off air stopped it) takes it away again.
    rig.send({"event": "live", "data": live(recording=False, on_air=False)})
    assert not bar.record.button.isEnabled()
    assert not bar.record.time.isVisible()


def test_a_connect_mid_pause_shows_it_paused(rig, now):
    bar = start(rig, now, paused=True)
    assert bar.record.button.text() == "Resume recording"
    assert bar.record.time.text().startswith("Paused ")


def test_a_refusal_says_why(rig, now):
    bar = start(rig, now)
    bar.record.button.click()
    rig.reply("record.pause", error="not recording", code=409)
    assert bar.record.result.isVisible()
    assert bar.record.result.text() == "Couldn't pause the recording: not recording"
    assert bar.record.button.isEnabled(), "free to try again"
    assert bar.record.isVisible(), "a 409 isn't an old engine"


# ---- the engine's own time (castwright/castwright#801) ----


def test_the_clock_follows_the_engines_count():
    c = RecordClock()
    c.take(live(ms=50_000), SINCE + 60)
    assert c.from_engine
    assert c.elapsed(SINCE + 60) == 50, "the engine's count, not now - since"
    assert c.elapsed(SINCE + 63) == 53, "ticks on between updates"
    c.take(live(paused=True, ms=55_000), SINCE + 65)
    assert c.elapsed(SINCE + 90) == 55, "holds while paused"
    assert c.paused_for(SINCE + 90) == 25
    c.take(live(paused=True, ms=55_000, paused_ms=40_000), SINCE + 90)
    assert c.paused_for(SINCE + 90) == 40, "resynced to the engine's paused time"
    # The same payload taken again (the booth re-reads its /live) doesn't reset the clock.
    payload = live(ms=55_000, paused_ms=40_000)
    c.take(payload, SINCE + 100)
    c.take(payload, SINCE + 104)
    assert c.elapsed(SINCE + 104) == 59


def test_a_connect_mid_pause_shows_the_engines_time(rig, now):
    # Recording since a minute ago, but 45 s of it paused: 15 s are in the file.
    bar = start(rig, now, paused=True, ms=15_000, paused_ms=45_000)
    assert bar.record.time.text() == "Paused 0:00:15"
    now.t += 30
    bar.record.render()
    assert bar.record.time.text() == "Paused 0:00:15", "frozen"
    assert not bar.record._tick.isActive()


def test_resume_carries_on_from_the_engines_time(rig, now):
    bar = start(rig, now, paused=True, ms=15_000, paused_ms=45_000)
    now.t += 30
    bar.record.button.click()
    rig.reply("record.resume", {**live(ms=15_000, paused_ms=75_000), "changed": True})
    assert bar.record.time.text() == "REC 0:00:15"
    assert bar.record._tick.isActive()
    now.t += 4
    bar.record._tick.timeout.emit()
    assert bar.record.time.text() == "REC 0:00:19"
    # A record event resyncs it: the engine is the one counting.
    rig.send(record_event("resumed", ms=21_000, paused_ms=75_000))
    assert bar.record.time.text() == "REC 0:00:21"
    # And a live.get reply does too.
    rig.engine.refresh_live()
    rig.reply("live.get", live(ms=22_000, paused_ms=75_000))
    assert bar.record.time.text() == "REC 0:00:22"


# ---- older engines ----


def test_an_engine_without_recording_ms_times_it_itself(rig, now):
    # 0.1.122: pausing, but no recording_ms. A connect mid-pause counts the pause from now.
    bar = start(rig, now, paused=True)
    assert not rig.engine.record_clock.from_engine
    assert bar.record.time.text() == "Paused 0:01:00"
    now.t += 30
    rig.send(record_event("resumed"))
    now.t += 5
    bar.record._tick.timeout.emit()
    assert bar.record.time.text() == "REC 0:01:05", "the 30 s it saw paused don't count"


def test_an_engine_without_recording_paused_hides_it(rig, now):
    bar = start(rig, now, old=True)
    assert not bar.record.isVisible()
    bar.record.toggle()
    assert rig.calls("record.pause") == []
    # A record event from it has no `recording_paused` either.
    rig.send({"event": "record", "data": live(old=True)})
    assert not bar.record.isVisible()


def test_no_method_hides_it(rig, now):
    bar = start(rig, now)
    bar.record.button.click()
    rig.reply("record.pause", error="no method `record.pause`", code=404)
    assert not bar.record.isVisible()
    assert not bar.record.result.isVisible(), "nothing to say: it just isn't there"
    # Another /live from the same engine doesn't bring it back…
    rig.send({"event": "live", "data": live()})
    assert not bar.record.isVisible()
    # …but a new engine gets asked again.
    rig.restart(hello())
    assert bar.record.isVisible()


# ---- the Stats dock ----


def test_the_stats_dock_leaves_paused_time_out(rig, now):
    rig.engine.now = now
    panel = rig.start(StatsPanel(), hello())
    assert panel.rows(now.t)["Recording"] == "0:01:00"
    rig.send(record_event("paused", paused=True))
    now.t += 30
    assert panel.rows(now.t)["Recording"] == "0:01:00 (paused)"
    rig.send(record_event("resumed"))
    now.t += 10
    assert panel.rows(now.t)["Recording"] == "0:01:10"
