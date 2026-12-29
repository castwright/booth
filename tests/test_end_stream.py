"""The End stream sequence (castwright/castwright#878), against the synthetic engine speaking
the engine's wire format: holding to end starts the configured sequence, the block under the
top bar follows it step by step with a countdown, Skip step, Cancel and the raid ask, and an
engine without a sequence (or from before it) just stops, as before."""

import json

import pytest
from PySide6.QtCore import Qt

from castwright_booth import topbar as topbar_mod
from castwright_booth.end_stream import FINAL_S, final_line, status_line, step_label, step_line
from castwright_booth.topbar import TopBar
from test_panels import HELLO, Rig

#: The booth's clock, in seconds, and the same in ms.
T0 = 1_800_000_000
MS = T0 * 1000

STEPS = [
    {"kind": "scene", "scene": "brb", "hold_s": 20, "required": False},
    {"kind": "scene", "scene": "cam", "until": "credits-rest", "max_s": 60, "required": False},
    {"kind": "raid", "raid": "ask", "timeout_s": 60, "required": False},
    {"kind": "hold", "hold_s": 10, "required": False},
    {"kind": "stop-outputs", "required": True},
    {"kind": "stop-recording", "required": False},
]


def state(run=None, configured=True, steps=None):
    return {"configured": configured, "steps": steps or STEPS, "run": run}


def run(step=0, waiting="hold", until_s=None, states=None, msgs=None, run_state="running", **kw):
    """A run at ``step``, with every earlier step done and later ones pending."""
    states = states or {}
    msgs = msgs or {}
    steps = []
    for i, s in enumerate(STEPS):
        st = dict(s)
        default = "done" if i < step else ("running" if i == step else "pending")
        st["state"] = states.get(i, default if run_state == "running" else "done")
        if i in msgs:
            st["message"] = msgs[i]
        steps.append(st)
    until = MS + until_s * 1000 if until_s is not None else None
    r = {
        "state": run_state,
        "configured": True,
        "step": step if run_state == "running" else None,
        "cancelling": False,
        "waiting": waiting if run_state == "running" else None,
        "until_ms": until if run_state == "running" else None,
        "remaining_ms": until_s * 1000 if until_s is not None else None,
        "started_ms": MS - 5000,
        "ended_ms": None if run_state == "running" else MS,
        "steps": steps,
    }
    r.update(kw)
    return r


def live_hello(end_stream=None, live=True):
    h = json.loads(json.dumps(HELLO))
    h["live"] = {"live": live, "since_unix": T0 - 600}
    if end_stream is not None:
        h["end_stream"] = end_stream
    return h


@pytest.fixture
def rig(qtbot, owner, monkeypatch):
    monkeypatch.setattr(topbar_mod, "HOLD_MS", 60)
    return Rig(qtbot, owner)


def start(rig, end_stream=None, live=True):
    bar = TopBar()
    bar.end_stream.now = lambda: T0
    rig.start(bar, live_hello(end_stream, live))
    bar.resize(900, 400)
    return bar


def at(bar, secs):
    """Moves the block's clock to ``secs`` after T0 and lets it tick."""
    bar.end_stream.now = lambda: T0 + secs
    bar.end_stream.tick.timeout.emit()


def hold(rig, bar):
    rig.qtbot.mousePress(bar.hold, Qt.MouseButton.LeftButton)
    rig.qtbot.wait(150)
    rig.qtbot.mouseRelease(bar.hold, Qt.MouseButton.LeftButton)


def event(rig, st):
    rig.send({"event": "end_stream", "data": st})


def rows(bar):
    return [r.text() for r in bar.end_stream.rows]


# ---- the words ----


def test_the_words():
    def name(s):
        return {"brb": "Be right back"}.get(s, s)

    assert step_label(STEPS[0], name) == "Switch to Be right back, hold 20 s"
    assert step_label(STEPS[1]) == "Switch to cam until the credits finish (up to 60 s)"
    assert step_label(STEPS[2]) == "Raid (pick a channel)"
    assert step_label({**STEPS[2], "target": "pal"}) == "Raid pal"
    assert step_label({"kind": "raid", "raid": "pal", "required": False}) == "Raid pal"
    assert step_label(STEPS[3]) == "Hold 10 s"
    assert step_label(STEPS[4]) == "Stop the outputs (required)"
    assert step_label(STEPS[5]) == "Stop the recording"
    assert step_line({**STEPS[5], "state": "failed", "message": "disk gone"}) == (
        "✗ Stop the recording: disk gone"
    )
    assert step_line({**STEPS[3], "state": "skipped", "message": "skipped"}) == (
        "↷ Hold 10 s: skipped"
    )
    assert status_line(run(until_s=12), "Hold", MS) == "Hold: 0:12 left"
    assert status_line(run(until_s=12), "Hold", MS + 500) == "Hold: 0:12 left", "rounded up"
    assert status_line(run(1, "credits-rest", 42), "Credits", MS) == (
        "Credits: waiting for the credits, up to 0:42 more"
    )
    assert status_line(run(2, "raid-target", 60), "Raid", MS) == (
        "Pick a channel to raid: 1:00 left, then the raid is skipped"
    )
    assert status_line(run(2, "raid-go", 92), "Raid pal", MS) == (
        "Raid pal: waiting for the raid to go, up to 1:32 more"
    )
    assert status_line(run(4, "action"), "Stop the outputs", MS) == "Stop the outputs…"
    assert status_line(run(cancelling=True), "Hold", MS) == ("Hold: cancelling once this finishes…")
    assert final_line(run(run_state="done"), False) == "Stream ended"
    assert final_line(run(run_state="done", states={5: "failed"}), False) == (
        "Stream ended, with problems"
    )
    assert final_line(run(run_state="cancelled"), True) == (
        "End stream cancelled: you're still live"
    )
    assert final_line(run(run_state="failed"), True) == (
        "End stream stopped: a required step failed: you're still live"
    )


# ---- starting it ----


def test_holding_to_end_starts_the_configured_sequence(rig):
    bar = start(rig, state())
    assert not rig.calls("end-stream.get"), "it came in hello"
    assert not bar.end_stream.isVisible()
    assert "hold to end" in bar.hold.text()
    hold(rig, bar)
    assert rig.calls("end-stream.start")
    assert not rig.calls("live.set"), "the sequence stops the outputs itself"
    assert bar.hold.text() == "Ending…" and not bar.hold.isEnabled()
    rig.reply("end-stream.start", state(run(until_s=20)))
    b = bar.end_stream
    assert b.isVisible()
    assert b.heading.text() == "Ending the stream: step 1 of 6"
    assert b.status.text() == "Switch to Be right back, hold 20 s: 0:20 left"
    assert rows(bar) == [
        "▶ Switch to Be right back, hold 20 s",
        "○ Switch to Camera until the credits finish (up to 60 s)",
        "○ Raid (pick a channel)",
        "○ Hold 10 s",
        "○ Stop the outputs (required)",
        "○ Stop the recording",
    ]
    assert b.skip.isEnabled()
    assert b.cancel.text() == "Cancel (stay live)"
    assert "stays live" in b.cancel.toolTip()
    assert b.raid_box.isHidden()
    assert "hold to end now" in bar.hold.text() and bar.hold.isEnabled()


def test_an_older_engine_without_hello_is_asked_and_falls_back(rig):
    bar = start(rig)
    assert rig.calls("end-stream.get"), "no `end_stream` in hello: ask"
    rig.reply("end-stream.get", error="no method `end-stream.get`")
    assert rig.engine.state["end_stream"] is None
    hold(rig, bar)
    assert not rig.calls("end-stream.start")
    assert [c["params"] for c in rig.calls("live.set")] == [{"live": False, "force": False}]
    assert not bar.end_stream.isVisible()


def test_an_engine_that_asks_in_hello_gets_its_state(rig):
    start(rig)
    rig.reply("end-stream.get", state())
    assert rig.engine.end_stream_configured()


def test_without_a_sequence_ending_just_stops(rig):
    bar = start(rig, state(configured=False, steps=[{"kind": "stop-outputs"}]))
    hold(rig, bar)
    assert not rig.calls("end-stream.start")
    assert [c["params"] for c in rig.calls("live.set")] == [{"live": False, "force": False}]


def test_a_no_method_on_start_falls_back_to_stopping(rig):
    bar = start(rig, state())
    hold(rig, bar)
    rig.reply("end-stream.start", error="no method `end-stream.start`")
    assert [c["params"] for c in rig.calls("live.set")] == [{"live": False, "force": False}]
    rig.reply("live.set", {"live": False})
    assert bar.hold.text() == "Hold to go live"


def test_a_refused_start_says_why(rig):
    bar = start(rig, state())
    hold(rig, bar)
    rig.reply("end-stream.start", error="End stream is running already")
    assert bar.error.text() == "Couldn't end: End stream is running already"
    assert not rig.calls("live.set")
    assert bar.hold.isEnabled()


def test_going_live_is_unchanged(rig):
    bar = start(rig, state(), live=False)
    hold(rig, bar)
    assert [c["params"] for c in rig.calls("live.set")] == [{"live": True, "force": False}]
    assert not rig.calls("end-stream.start")


# ---- following it ----


def test_steps_move_on_and_the_countdown_ticks_here(rig):
    bar = start(rig, state(run(until_s=20)))
    b = bar.end_stream
    assert b.tick.isActive()
    at(bar, 1)
    assert b.status.text().endswith("0:19 left")
    at(bar, 25)
    assert b.status.text().endswith("0:00 left"), "never below zero while the engine moves on"
    event(rig, state(run(1, "credits-rest", 85)))
    assert b.heading.text() == "Ending the stream: step 2 of 6"
    assert b.status.text() == (
        "Switch to Camera until the credits finish (up to 60 s): "
        "waiting for the credits, up to 1:00 more"
    )
    assert rows(bar)[0].startswith("✓")
    assert rows(bar)[1].startswith("▶")
    event(rig, state(run(4, "action")))
    assert b.status.text() == "Stop the outputs (required)…"
    assert not b.skip.isEnabled(), "the engine refuses a skip mid-call"


def test_a_failed_step_shows_its_message_and_carries_on(rig):
    bar = start(rig, state(run(1, "credits-rest", 60)))
    msg = "no scene `outro`"
    event(rig, state(run(1, "credits-rest", 60, states={0: "failed"}, msgs={0: msg})))
    assert rows(bar)[0] == f"✗ Switch to Be right back, hold 20 s: {msg}"
    assert bar.end_stream.rows[0].property("cwRole") == "danger"
    assert bar.end_stream.skip.isEnabled(), "it doesn't block anything"
    assert bar.end_stream.heading.text() == "Ending the stream: step 2 of 6"


def test_a_reconnect_mid_sequence_brings_it_back(rig):
    bar = start(rig, state(run(until_s=20)))
    rig.sockets[-1].disconnected.emit()
    assert not bar.end_stream.isVisible()
    rig.qtbot.waitUntil(lambda: len(rig.sockets) == 2, timeout=3000)
    rig.sockets[-1].connected.emit()
    rig.send({"event": "hello", "data": live_hello(state(run(3, "hold", 4)))})
    assert bar.end_stream.isVisible()
    assert bar.end_stream.heading.text() == "Ending the stream: step 4 of 6"


# ---- skip and cancel ----


def test_skip_step(rig):
    bar = start(rig, state(run(until_s=20)))
    b = bar.end_stream
    b.skip.click()
    assert len(rig.calls("end-stream.skip")) == 1
    assert b.skip.text() == "Skipping…" and not b.skip.isEnabled()
    b.skip.click()
    assert len(rig.calls("end-stream.skip")) == 1, "one at a time"
    rig.reply(
        "end-stream.skip",
        state(run(1, "credits-rest", 60, states={0: "skipped"}, msgs={0: "skipped"})),
    )
    assert rows(bar)[0] == "↷ Switch to Be right back, hold 20 s: skipped"
    assert b.skip.text() == "Skip step" and b.skip.isEnabled()


def test_a_refused_skip_says_why(rig):
    bar = start(rig, state(run(until_s=20)))
    bar.end_stream.skip.click()
    rig.reply("end-stream.skip", error="busy: switching to `brb`")
    assert bar.end_stream.result.text() == "Couldn't skip the step: busy: switching to `brb`"
    assert bar.end_stream.result.isVisible()


def test_cancel_leaves_you_live_and_the_outcome_shows_briefly(rig):
    bar = start(rig, state(run(until_s=20)))
    b = bar.end_stream
    assert b.cancel.text() == "Cancel (stay live)"
    b.cancel.click()
    assert rig.calls("end-stream.cancel")
    assert b.cancel.text() == "Cancelling…"
    rig.reply("end-stream.cancel", state(run(run_state="cancelled", states={0: "cancelled"})))
    assert b.isVisible()
    assert b.heading.text() == "End stream cancelled: you're still live"
    assert b.skip.isHidden() and b.cancel.isHidden()
    assert rows(bar)[0].startswith("■")
    assert "hold to end" in bar.hold.text() and "now" not in bar.hold.text()
    at(bar, FINAL_S - 1)
    assert b.isVisible()
    at(bar, FINAL_S + 1)
    assert not b.isVisible()
    assert not b.tick.isActive()


def test_cancel_mid_call_waits_for_the_call(rig):
    bar = start(rig, state(run(4, "action")))
    bar.end_stream.cancel.click()
    rig.reply("end-stream.cancel", state(run(4, "action", cancelling=True)))
    assert bar.end_stream.status.text() == (
        "Stop the outputs (required): cancelling once this finishes…"
    )
    assert not bar.end_stream.cancel.isEnabled()


def test_the_raid_countdown_says_what_skip_and_cancel_do_to_the_raid(rig):
    bar = start(rig, state(run(2, "raid-go", 92)))
    b = bar.end_stream
    assert not b.raid_box.isVisible(), "the target is picked"
    assert b.skip.isEnabled() and "still sends the raid" in b.skip.toolTip()
    assert b.cancel.isEnabled() and b.cancel.toolTip() == (
        "Stop here: nothing further runs, the raid is called off, and the stream stays live"
    )
    event(rig, state(run(3, "hold", 10)))
    assert "raid" not in b.skip.toolTip() + b.cancel.toolTip()


def test_once_off_air_cancel_doesnt_promise_live(rig):
    bar = start(rig, state(run(5, "action", states={4: "done"})), live=False)
    assert bar.end_stream.cancel.text() == "Cancel"
    assert not bar.hold.isEnabled(), "no going live while the sequence finishes"
    assert bar.hold.text() == "Ending…"


def test_holding_while_it_runs_ends_now(rig):
    bar = start(rig, state(run(until_s=20)))
    hold(rig, bar)
    assert rig.calls("end-stream.cancel")
    assert [c["params"] for c in rig.calls("live.set")] == [{"live": False, "force": False}]
    assert not rig.calls("end-stream.start")


def test_done_shows_briefly_then_hides(rig):
    bar = start(rig, state(run(5, "action")), live=True)
    rig.send({"event": "live", "data": {"live": False}})
    event(rig, state(run(run_state="done")))
    assert bar.end_stream.heading.text() == "Stream ended"
    assert bar.end_stream.property("cwRole") == "ads"
    at(bar, FINAL_S + 1)
    assert not bar.end_stream.isVisible()


def test_failed_shows_in_red(rig):
    bar = start(rig, state(run(4, "action")))
    msg = "the encoder didn't stop"
    event(rig, state(run(run_state="failed", states={4: "failed", 5: "pending"}, msgs={4: msg})))
    assert bar.end_stream.heading.text() == (
        "End stream stopped: a required step failed: you're still live"
    )
    assert bar.end_stream.property("cwRole") == "lost"
    assert f"✗ Stop the outputs (required): {msg}" in rows(bar)


def test_an_old_finished_run_on_connect_stays_hidden(rig):
    old = run(run_state="done", ended_ms=MS - 3_600_000)
    bar = start(rig, state(old))
    assert not bar.end_stream.isVisible()


# ---- the raid ask ----


def asking(rig, until_s=60):
    bar = start(rig, state(run(1, "credits-rest", 10)))
    event(rig, state(run(2, "raid-target", until_s)))
    return bar


def test_the_raid_ask_takes_a_login(rig):
    bar = asking(rig)
    b = bar.end_stream
    assert b.raid_box.isVisible()
    assert b.raid_login.text() == "", "nothing prefilled"
    assert b.status.text() == "Pick a channel to raid: 1:00 left, then the raid is skipped"
    assert not b.raid_go.isEnabled(), "nothing to raid yet"
    at(bar, 15)
    assert b.status.text() == "Pick a channel to raid: 0:45 left, then the raid is skipped"
    rig.qtbot.keyClicks(b.raid_login, " pal ")
    assert b.raid_go.isEnabled()
    b.raid_go.click()
    assert [c["params"] for c in rig.calls("end-stream.raid")] == [{"target": "pal"}]
    assert b.raid_go.text() == "Raiding…"
    st = run(2, "action", states={2: "running"})
    st["steps"][2]["target"] = "pal"
    rig.reply("end-stream.raid", state(st))
    assert b.raid_box.isHidden()
    assert b.status.text() == "Raid pal…"


def test_enter_raids_too(rig):
    bar = asking(rig)
    rig.qtbot.keyClicks(bar.end_stream.raid_login, "pal")
    rig.qtbot.keyClick(bar.end_stream.raid_login, Qt.Key.Key_Return)
    assert [c["params"] for c in rig.calls("end-stream.raid")] == [{"target": "pal"}]


def test_a_bad_login_says_why_and_keeps_the_field(rig):
    bar = asking(rig)
    rig.qtbot.keyClicks(bar.end_stream.raid_login, "no such!")
    bar.end_stream.raid_go.click()
    rig.reply("end-stream.raid", error="`no such!` isn't a Twitch login", code=400)
    assert bar.end_stream.result.text() == "Couldn't raid: `no such!` isn't a Twitch login"
    assert bar.end_stream.raid_login.text() == "no such!"
    assert bar.end_stream.raid_go.isEnabled()


def test_skip_raid(rig):
    bar = asking(rig)
    bar.end_stream.raid_skip.click()
    assert rig.calls("end-stream.raid-skip")
    rig.reply("end-stream.raid-skip", state(run(3, "hold", 10, states={2: "skipped"})))
    assert bar.end_stream.raid_box.isHidden()
    assert rows(bar)[2] == "↷ Raid (pick a channel)"


def test_nobody_answers_and_the_engine_skips_the_raid(rig):
    bar = asking(rig, until_s=5)
    at(bar, 6)
    assert bar.end_stream.status.text().startswith("Pick a channel to raid: 0:00 left")
    msg = "nobody picked a raid target in time"
    event(rig, state(run(3, "hold", 16, states={2: "skipped"}, msgs={2: msg})))
    assert bar.end_stream.raid_box.isHidden()
    assert rows(bar)[2] == f"↷ Raid (pick a channel): {msg}"


def test_a_new_ask_clears_the_field(rig):
    bar = asking(rig)
    rig.qtbot.keyClicks(bar.end_stream.raid_login, "pal")
    event(rig, state(run(2, "raid-target", 50)))
    assert bar.end_stream.raid_login.text() == "pal", "the same ask keeps what's typed"
    later = run(2, "raid-target", 60, started_ms=MS + 10_000)
    event(rig, state(later))
    assert bar.end_stream.raid_login.text() == ""
