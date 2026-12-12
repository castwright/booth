"""The poll panel (booth#94), against the synthetic engine speaking castwright#443's wire
format: starting a poll, live counts, ending it early, the limits, each warning, and re-running
a recent one."""

import json

import pytest

from castwright_booth.panels import PollsPanel
from castwright_booth.panels.polls import check, limits, platform_lines, result_text
from test_hitlist import hello
from test_panels import Rig

LIMITS = {
    "question": 60, "option": 25, "min_options": 2, "max_options": 4,
    "min_duration_s": 15, "max_duration_s": 1800,
}  # fmt: skip
NOW_MS = 1_765_480_000_000


def poll(state="open", counts=(0, 0), twitch=None, youtube=None, **kw):
    twitch = twitch or {"platform": "twitch", "state": "running", "mode": "native",
                        "counts": list(counts)}  # fmt: skip
    youtube = youtube or {"platform": "youtube", "state": "running", "mode": "native",
                          "counts": [0] * len(counts)}  # fmt: skip
    p = {
        "id": kw.pop("id", "poll-1"),
        "question": kw.pop("question", "Next drop?"),
        "options": kw.pop("options", ["DnB", "Dubstep"]),
        "duration_s": kw.pop("duration_s", 60),
        "state": state,
        "started_ms": NOW_MS,
        "ends_ms": NOW_MS + 60_000,
        "platforms": [twitch, youtube],
        "counts": list(counts),
        "total": sum(counts),
    }
    p.update(kw)
    return p


def polls_hello(current=None, recent=(), available=True, twitch_polls="ready"):
    h = hello(events=[])
    h["polls"] = {"poll": current, "recent": list(recent), "limits": LIMITS,
                  "available": available}  # fmt: skip
    h["status"] = json.loads(json.dumps(h["status"]))
    h["status"].setdefault("platforms", {})["twitch"] = {"signed_in": True, "polls": twitch_polls}
    return h


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def start(rig, hello_data=None):
    p = rig.start(PollsPanel(), hello_data or polls_hello())
    p.now = lambda: NOW_MS / 1000
    return p


def fill(panel, question, *options, preset=None):
    panel.question.setText(question)
    for i, e in enumerate(panel.options):
        e.setText(options[i] if i < len(options) else "")
    if preset is not None:
        panel.timer_pick.setCurrentIndex(preset)


# ---- the words ----


def test_the_limits_are_checked_like_the_engine_does():
    lim = limits({"limits": LIMITS})
    assert check("Next drop?", ["DnB", "Dubstep", "", ""], 60, lim) is None
    assert "too long" in check("q" * 61, ["a", "b"], 60, lim)
    assert check("é" * 60, ["a", "b"], 60, lim) is None, "characters, not bytes"
    assert "at least 2" in check("q", ["a", "  "], 60, lim)
    assert "Option 2" in check("q", ["a", "o" * 26], 60, lim)
    assert "0:15 to 30:00" in check("q", ["a", "b"], 10, lim)
    assert check("  ", ["a", "b"], 60, lim) == "Ask a question."
    assert limits(None)["question"] == 60, "defaults when the engine says nothing"


def test_results_and_platform_lines_read_plainly():
    tie = poll("ended", (4, 4), result={"winners": [0, 1], "tie": True})
    assert result_text(tie) == "A tie: DnB and Dubstep, 4 votes each."
    win = poll("ended", (12, 3), result={"winners": [0], "tie": False})
    assert result_text(win) == "DnB wins with 12 votes."
    none = poll("ended", (0, 0), result={"winners": [], "tie": False})
    assert result_text(none) == "No votes."
    assert result_text(poll()) == ""

    chat = poll(twitch={"platform": "twitch", "state": "running", "mode": "chat", "counts": [0, 0]})
    assert platform_lines(chat)[0] == (
        "note",
        "Twitch is using chat votes: viewers type 1-2 in chat.",
    )
    missing = poll(youtube={"platform": "youtube", "state": "missing", "counts": [0, 0],
                            "missing": {"code": "not_live", "message": "x"}})  # fmt: skip
    assert platform_lines(missing)[1] == (
        "warn", "YouTube isn't live: a poll goes in a live broadcast's chat.")  # fmt: skip
    reauth = poll(twitch={"platform": "twitch", "state": "missing", "counts": [0, 0],
                          "missing": {"code": "sign_in_again", "message": "x"}})  # fmt: skip
    assert "re-authorizing" in platform_lines(reauth)[0][1]
    failed = poll(youtube={"platform": "youtube", "state": "missing", "counts": [0, 0],
                           "missing": {"code": "failed", "message": "quota"}})  # fmt: skip
    assert platform_lines(failed)[1] == ("warn", "YouTube: quota")


# ---- start ----


def test_start_sends_the_form_and_is_off_until_it_fits(rig):
    panel = start(rig)
    assert not panel.start.isEnabled(), "an empty form"
    assert not panel.end.isEnabled()
    fill(panel, "  Next drop? ", "DnB", "Dubstep")
    assert panel.start.isEnabled()
    assert panel.question_count.text() == "10/60"
    panel.timer_pick.setCurrentIndex(panel.timer_pick.count() - 1)  # Custom
    assert panel.custom.isVisibleTo(panel)
    panel.custom.setValue(45)
    panel.start.click()
    assert rig.calls("polls.start")[-1]["params"] == {
        "question": "Next drop?", "options": ["DnB", "Dubstep"], "duration_s": 45}  # fmt: skip
    assert not panel.start.isEnabled(), "busy while the engine answers"
    rig.reply("polls.start", {"poll": poll(duration_s=45)})
    assert not panel.start.isEnabled(), "a poll is open"
    assert panel.end.isEnabled()
    assert panel.live_question.text() == "Next drop?"
    assert panel.time_left.text() == "1:00"


def test_over_a_limit_start_stays_off_and_the_counter_says_so(rig):
    panel = start(rig)
    fill(panel, "q" * 61, "DnB", "Dubstep")
    assert not panel.start.isEnabled()
    assert panel.question_count.text() == "61/60"
    assert "1 characters too long" in panel.problem.text()
    assert panel.problem.isVisible()
    fill(panel, "Fine", "DnB", "x" * 26)
    assert not panel.start.isEnabled()
    assert panel.option_counts[1].text() == "26/25"
    fill(panel, "Fine", "DnB")
    assert "at least 2" in panel.problem.text()
    panel.start_poll()
    assert rig.calls("polls.start") == [], "nothing over the limits reaches the engine"


def test_a_refused_start_says_why(rig):
    panel = start(rig)
    fill(panel, "Q", "a", "b")
    panel.start.click()
    rig.reply("polls.start", error="the poll couldn't start on either platform: …", code=502)
    assert panel.error.isVisible()
    assert "couldn't start on either platform" in panel.error.text()
    assert panel.start.isEnabled(), "free to try again"


# ---- live ----


def test_counts_come_in_live_with_each_platforms_split(rig):
    panel = start(rig, polls_hello(poll()))
    rig.send({"event": "poll", "data": {"poll": poll(
        counts=(5, 4),
        twitch={"platform": "twitch", "state": "running", "mode": "native", "counts": [3, 1]},
        youtube={"platform": "youtube", "state": "running", "mode": "native", "counts": [2, 3]},
    )}})  # fmt: skip
    label, bar, count, split = panel.rows[0]
    assert label.text() == "1. DnB"
    assert (bar.value(), bar.maximum()) == (5, 9)
    assert count.text() == "5 · 56%"
    assert split.text() == "Twitch 3 · YouTube 2"
    assert panel.rows[1][3].text() == "Twitch 1 · YouTube 3"
    assert [lb.text() for lb in panel.platform_labels] == ["Twitch: running.", "YouTube: running."]
    panel.now = lambda: NOW_MS / 1000 + 45.2
    panel._tick()
    assert panel.time_left.text() == "0:15"


def test_end_now_closes_it_and_the_result_shows(rig):
    panel = start(rig, polls_hello(poll(counts=(2, 1))))
    panel.end.click()
    assert rig.calls("polls.end")
    ended = poll("ended", (6, 9), result={"winners": [1], "tie": False}, ended_ms=NOW_MS + 9000)
    rig.reply("polls.end", {"poll": ended})
    assert not panel.end.isEnabled()
    assert panel.result.text() == "Dubstep wins with 9 votes."
    assert panel.rows[1][0].font().bold() and not panel.rows[0][0].font().bold()
    assert panel.time_left.text() == "Ended"
    assert panel.start.isEnabled() is False, "the form is empty"
    assert panel.recent_buttons[0].text() == "Next drop? (2 options)"


# ---- warnings ----


def test_each_warning_shows_plainly(rig):
    panel = start(rig, polls_hello(twitch_polls="sign_in_again"))
    assert panel.reauth.isVisible(), "before starting: the sign-in predates polls"
    assert "re-authorizing" in panel.reauth.text()

    rig.send({"event": "poll", "data": {"poll": poll(
        twitch={"platform": "twitch", "state": "running", "mode": "chat", "counts": [0, 0]},
        youtube={"platform": "youtube", "state": "missing", "counts": [0, 0],
                 "missing": {"code": "not_live", "message": "YouTube isn't live"}},
    )}})  # fmt: skip
    texts = [lb.text() for lb in panel.platform_labels]
    assert texts == [
        "Twitch is using chat votes: viewers type 1-2 in chat.",
        "YouTube isn't live: a poll goes in a live broadcast's chat.",
    ]
    assert panel.rows[0][3].isHidden(), "one platform: no split"


def test_an_engine_without_polls_says_so(rig):
    h = hello(events=[])
    panel = start(rig, h)
    assert panel.heading.text() == "This engine has no polls. Update it to run them from here."
    fill(panel, "Q", "a", "b")
    assert not panel.start.isEnabled()
    rig.restart(polls_hello(available=False))
    assert panel.heading.text() == "Polls aren't available on this engine."
    assert not panel.start.isEnabled()


# ---- recent ----


def test_a_recent_poll_runs_again_with_a_tap(rig):
    old = poll("ended", (3, 1, 0), id="poll-0", question="Old one?", options=["a", "b", "c"],
               duration_s=120, result={"winners": [0], "tie": False})  # fmt: skip
    panel = start(rig, polls_hello(None, recent=[old]))
    assert [b.text() for b in panel.recent_buttons] == ["Old one? (3 options)"]
    panel.recent_buttons[0].click()
    assert rig.calls("polls.start")[-1]["params"] == {
        "question": "Old one?", "options": ["a", "b", "c"], "duration_s": 120}  # fmt: skip
    assert panel.question.text() == "Old one?", "the form shows what's running"
    rig.reply("polls.start", {"poll": poll(id="poll-2", question="Old one?")})
    assert not panel.recent_buttons[0].isEnabled(), "not while one is open"


def test_the_engine_keeps_the_last_few_ended_polls(rig):
    panel = start(rig)
    for i in range(7):
        rig.send(
            {
                "event": "poll",
                "data": {
                    "poll": poll(
                        "ended", id=f"p{i}", question=f"q{i}", result={"winners": [], "tie": False}
                    )
                },
            }
        )
    assert [b.text().split(" (")[0] for b in panel.recent_buttons] == ["q6", "q5", "q4", "q3", "q2"]
