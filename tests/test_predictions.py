"""The predictions panel (castwright/castwright#686), against the synthetic engine speaking its
wire format: opening the configured or a custom prediction, live totals from the `prediction`
event, locking, settling, refunding, and an engine without them."""

import pytest

from castwright_booth.panels import PredictionsPanel
from castwright_booth.panels.predictions import MAX_QUESTION, about_text, points, result_text
from test_panels import HELLO, Rig

LIMITS = {"min_bet": 10, "max_bet": 10000, "question": "Will it live?"}


def pred(state="open", yes=0, no=0, by=(0, 0), **kw):
    p = {
        "id": kw.pop("id", 1_765_480_000_000),
        "question": kw.pop("question", "Will it live?"),
        "job_id": "job-1",
        "device": "Pioneer DJM-900",
        "state": state,
        "totals": {"yes": yes, "no": no},
        "bettors": {"yes": by[0], "no": by[1]},
        "pot": yes + no,
    }
    p.update(kw)
    return p


def payload(current=None, recent=(), available=True):
    return {"prediction": current, "recent": list(recent), "available": available,
            "limits": LIMITS}  # fmt: skip


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


def start(rig, got=None, error=None):
    panel = rig.start(PredictionsPanel(), HELLO)
    if error:
        rig.reply("predictions.get", error=error, code=404)
    else:
        rig.reply("predictions.get", got if got is not None else payload())
    panel.confirm = lambda _text: True
    return panel


# ---- the words ----


def test_results_read_plainly():
    assert points(1) == "1 point"
    assert points(1700) == "1,700 points"
    won = pred("resolved", 1200, 500, (3, 2), outcome="yes")
    assert result_text(won) == "Yes: 1,700 points paid out to 3 viewers."
    nobody = pred("resolved", 0, 500, (0, 2), outcome="yes")
    assert result_text(nobody) == "Yes. Nobody called it, so every stake went back."
    assert (
        result_text(pred("cancelled", 100, 50)) == "Refunded: every stake went back (150 points)."
    )
    assert result_text(pred()) == ""
    assert about_text(pred()) == "On the bench: Pioneer DJM-900."
    assert "only you can settle it" in about_text(pred(device=None))


# ---- where it stands on connect ----


def hello(predictions):
    return {**HELLO, "predictions": predictions}


def test_hello_has_it_so_nothing_is_asked(rig):
    panel = rig.start(PredictionsPanel(), hello(payload(pred(yes=300, no=100, by=(2, 1)))))
    assert rig.calls("predictions.get") == [], "castwright#777 sends it in hello"
    assert panel.live_host.isVisible()
    assert panel.live_question.text() == "Will it live?"
    assert panel.bars["yes"][1].text() == "300 · 75% · 2 viewers"
    assert panel.limits.text() == "Bets 10 to 10,000 points a viewer."
    assert not panel.open.isEnabled(), "one is going"


def test_hello_with_nothing_going_leaves_open_ready(rig):
    done = pred("resolved", 1200, 500, (3, 2), id=1, outcome="yes")
    panel = rig.start(PredictionsPanel(), hello(payload(recent=[done])))
    assert rig.calls("predictions.get") == []
    assert not panel.heading.isVisible()
    assert panel.open.isEnabled()
    assert not panel.live_host.isVisible()


def test_hello_saying_not_set_up_asks_for_the_engines_words(rig):
    panel = rig.start(PredictionsPanel(), hello(None))
    assert rig.calls("predictions.get"), "null in hello: ask why"
    rig.reply("predictions.get", error="predictions aren't set up on this engine", code=404)
    assert panel.heading.text() == (
        "Predictions aren't available: predictions aren't set up on this engine"
    )
    assert not panel.open.isEnabled()


def test_hello_with_points_off_turns_it_off(rig):
    panel = rig.start(PredictionsPanel(), hello(payload(available=False)))
    assert rig.calls("predictions.get") == []
    assert "Viewer points are off" in panel.heading.text()
    assert not panel.open.isEnabled()


def test_a_restart_takes_the_new_hello(rig):
    panel = rig.start(PredictionsPanel(), hello(payload(pred())))
    rig.restart(hello(payload(pred(yes=5, by=(1, 0)))))
    assert rig.calls("predictions.get") == []
    assert panel.bars["yes"][1].text().startswith("5 ·")


# ---- opening ----


def test_it_asks_on_connect_and_opens_the_configured_one(rig):
    panel = start(rig)
    assert rig.calls("predictions.get"), "an engine before castwright#777 has none in hello"
    assert not panel.heading.isVisible()
    assert panel.question.placeholderText() == "Question (blank: “Will it live?”)"
    assert panel.limits.text() == "Bets 10 to 10,000 points a viewer."
    assert panel.open.isEnabled()
    assert not panel.live_host.isVisible()
    panel.open.click()
    assert rig.calls("predictions.open")[-1]["params"] == {}, "blank: the engine's own question"
    assert not panel.open.isEnabled(), "busy while the engine answers"
    rig.reply("predictions.open", {"prediction": pred()})
    assert not panel.open.isEnabled(), "one is going"
    assert panel.live_host.isVisible()
    assert panel.live_question.text() == "Will it live?"
    assert panel.about.text() == "On the bench: Pioneer DJM-900."
    assert panel.lock.isEnabled()


def test_a_custom_question_goes_out_and_the_counter_keeps_to_the_limit(rig):
    panel = start(rig)
    panel.question.setText("q" * (MAX_QUESTION + 1))
    assert not panel.open.isEnabled()
    assert panel.question_count.text() == "61/60"
    panel.open_prediction()
    assert rig.calls("predictions.open") == []
    panel.question.setText("  Does the left channel come back? ")
    panel.open.click()
    assert rig.calls("predictions.open")[-1]["params"] == {
        "question": "Does the left channel come back?"
    }
    rig.reply("predictions.open", {"prediction": pred(question="Does the left channel come back?")})
    assert panel.question.text() == "", "cleared once it's open"


def test_a_refused_open_says_why(rig):
    panel = start(rig)
    panel.open.click()
    rig.reply("predictions.open", error="viewer points are off: predictions are paid in them")
    assert panel.error.isVisible()
    assert panel.error.text() == (
        "Couldn't open it: viewer points are off: predictions are paid in them"
    )
    assert panel.open.isEnabled(), "free to try again"


# ---- live ----


def test_totals_come_in_live_from_the_event(rig):
    panel = start(rig, payload(pred()))
    rig.send({"event": "prediction", "data": {"prediction": pred(yes=1200, no=500, by=(3, 2))}})
    bar, count = panel.bars["yes"]
    assert (bar.value(), bar.maximum()) == (1200, 1700)
    assert count.text() == "1,200 · 71% · 3 viewers"
    assert panel.bars["no"][1].text() == "500 · 29% · 2 viewers"
    assert panel.pot.text() == "Pot: 1,700 points"
    assert "!bet yes" in panel.state_line.text()


def test_lock_then_settle_yes_pays_out_and_shows_the_result(rig):
    panel = start(rig, payload(pred(yes=1200, no=500, by=(3, 2))))
    panel.lock.click()
    assert rig.calls("predictions.close")
    rig.reply("predictions.close", {"prediction": pred("closed", 1200, 500, (3, 2))})
    assert not panel.lock.isEnabled(), "already locked"
    assert panel.state_line.text() == "Bets are locked. Settle it when you know."
    asked = []
    panel.confirm = lambda text: asked.append(text) or True
    panel.yes.click()
    assert "1,700 points" in asked[0]
    assert rig.calls("predictions.resolve")[-1]["params"] == {"outcome": "yes"}
    settled = pred("resolved", 1200, 500, (3, 2), outcome="yes", settled_by="admin")
    rig.reply("predictions.resolve", {"prediction": settled})
    assert not panel.live_host.isVisible()
    assert panel.last.text() == "Last: Will it live? — Yes: 1,700 points paid out to 3 viewers."
    assert panel.open.isEnabled(), "free to open the next one"


def test_saying_no_to_the_question_settles_nothing(rig):
    panel = start(rig, payload(pred(yes=10)))
    panel.confirm = lambda _text: False
    panel.no.click()
    panel.refund.click()
    assert rig.calls("predictions.resolve") == []
    assert rig.calls("predictions.cancel") == []


def test_refund_and_the_job_settling_it_by_itself(rig):
    panel = start(rig, payload(pred(yes=100, no=50, by=(1, 1))))
    panel.refund.click()
    assert rig.calls("predictions.cancel")
    rig.reply("predictions.cancel", error="there's no prediction going")
    assert "there's no prediction going" in panel.error.text()
    # The job on the bench went dead: the engine settled it No by itself.
    done = pred("resolved", 100, 50, (1, 1), outcome="no", settled_by="bench")
    rig.send({"event": "prediction", "data": {"prediction": done}})
    assert not panel.live_host.isVisible()
    assert panel.last.text().endswith("No: 150 points paid out to 1 viewer.")
    # The next one settled pushes it down to the recent list.
    rig.send({"event": "prediction", "data": {"prediction": pred(id=2)}})
    assert panel.live_host.isVisible()
    assert not panel.last.isVisible(), "the one going takes its place"
    assert [lb.text() for lb in panel.recent_labels] == [
        "Will it live? — No: 150 points paid out to 1 viewer."
    ]
    rig.send({"event": "prediction", "data": {"prediction": pred("cancelled", id=2)}})
    assert panel.last.text().startswith("Last: Will it live? — Refunded")
    assert len(panel.recent_labels) == 1


# ---- engines that can't ----


def test_an_engine_without_predictions_says_so(rig):
    panel = start(rig, error="predictions aren't set up on this engine: they need viewer points")
    assert panel.heading.text() == (
        "Predictions aren't available: predictions aren't set up on this engine: "
        "they need viewer points"
    )
    assert not panel.open.isEnabled()


def test_points_off_turns_it_off(rig):
    panel = start(rig, payload(available=False))
    assert "Viewer points are off" in panel.heading.text()
    assert not panel.open.isEnabled()


def test_a_restart_asks_again(rig):
    panel = start(rig, payload(pred()))
    rig.restart()
    assert rig.calls("predictions.get"), "a fresh hello asks again"
    assert not panel.live_host.isVisible(), "nothing stale while it answers"
    rig.reply("predictions.get", payload(pred(yes=5, by=(1, 0))))
    assert panel.bars["yes"][1].text().startswith("5 ·")
