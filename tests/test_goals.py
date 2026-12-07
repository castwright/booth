"""Goals on the totals panel (booth#27), against a fake engine speaking castwright#224's wire
format: setting them, live progress, reset and delete."""

import json

import pytest

from castwright_booth.panels import TotalsPanel
from castwright_booth.panels.goals import amount, goal_title, progress_text
from castwright_booth.window import MainWindow
from test_hitlist import hello
from test_panels import Rig

PRESETS = [
    {"id": "subs", "label": "Subs + members", "unit": "points", "help": "New and gifted subs."},
    {"id": "support", "label": "Support ($)", "unit": "usd_cents", "help": "Bits and money."},
    {"id": "followers", "label": "Followers", "unit": "follows", "help": "Follows."},
    {"id": "gifts", "label": "Gifts", "unit": "gifts", "help": "Gifted subs."},
    {"id": "custom", "label": "Custom", "unit": "points", "help": "Chosen kinds."},
]
SUBS = {
    "id": "goal-1",
    "preset": "subs",
    "target": 50,
    "window": "stream",
    "label": "Sub goal",
    "unit": "points",
    "progress": 21,
    "started_ms": 1765080000000,
}
TIPS = {
    "id": "tips",
    "preset": "support",
    "target": 25000,
    "window": "until_reset",
    "unit": "usd_cents",
    "progress": 17160,
    "started_ms": 1765080000000,
    "unpriced": ["JPY"],
}
CUSTOM = {
    "id": "goal-3", "preset": "custom", "target": 1000, "window": "stream",
    "weights": [{"kind": "sub", "weight": 10}, {"kind": "follow", "weight": 1}],
    "tier_points": True, "unit": "points", "progress": 87, "started_ms": 1765080000000,
}  # fmt: skip


def payload(*goals):
    return {"goals": [dict(g) for g in goals], "presets": PRESETS, "rates": {"EUR": 1.08}}


def goals_hello(*goals):
    h = hello(events=[])
    h["goals"] = payload(*goals)
    return h


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def panel(rig, settings):
    p = rig.start(TotalsPanel(settings), goals_hello(SUBS, TIPS))
    p.goals.confirm = lambda *_a: True
    return p


@pytest.fixture
def section(panel):
    return panel.goals


def sent(rig, method):
    return [c["params"] for c in rig.calls(method)]


def test_numbers_read_right():
    assert amount(17160, "usd_cents") == "$171.60"
    assert amount(1234, "points") == "1,234"
    assert progress_text(SUBS) == "21 / 50 points (42%)"
    assert progress_text(TIPS) == "$171.60 / $250.00 (68%)"
    assert goal_title(SUBS, PRESETS) == "Sub goal"
    assert goal_title(TIPS, PRESETS) == "Support ($) (until reset)"


def test_hello_shows_each_goal_with_its_progress(section):
    assert list(section.rows) == ["goal-1", "tips"]
    sub = section.rows["goal-1"]
    assert sub.title.text() == "Sub goal"
    assert sub.bar.format() == "21 / 50 points (42%)"
    assert sub.bar.value() == 420
    tips = section.rows["tips"]
    assert tips.bar.text().startswith("$171.60 / $250.00")
    # JPY came in with no rate: it counted nothing, and the row says so.
    assert tips.warn.isVisibleTo(section) and "JPY" in tips.warn.text()
    assert not sub.warn.isVisibleTo(section)
    assert not section.empty.isVisibleTo(section)
    # The dropdown is the engine's presets, in its order, with their help.
    f = section.form
    assert [f.preset.itemText(i) for i in range(f.preset.count())] == [
        "Subs + members", "Support ($)", "Followers", "Gifts", "Custom",
    ]  # fmt: skip
    assert f.preset.itemData(1, 3) == "Bits and money."


def test_progress_follows_the_goals_event(rig, section):
    rig.send({"event": "goals", "data": payload(dict(SUBS, progress=50), TIPS)})
    assert section.rows["goal-1"].bar.value() == 1000
    assert section.rows["goal-1"].bar.format() == "50 / 50 points (100%)"
    # Past the target the bar stays full and the numbers keep going.
    rig.send({"event": "goals", "data": payload(dict(SUBS, progress=75), TIPS)})
    assert section.rows["goal-1"].bar.value() == 1000
    assert "(150%)" in section.rows["goal-1"].bar.format()
    # A goal made on another booth shows up; none of this polls.
    rig.send({"event": "goals", "data": payload(SUBS, TIPS, CUSTOM)})
    assert list(section.rows) == ["goal-1", "tips", "goal-3"]
    assert rig.calls("goals.get") == []
    # Test events are for the overlays; the booth ignores them.
    rig.send({"event": "goals.test", "data": {"event": {}, "add": {"goal-1": 5}}})
    assert section.rows["goal-1"].bar.format() == "21 / 50 points (42%)"


def test_a_new_support_goal_takes_dollars_and_sends_cents(rig, section):
    section.new_btn.click()
    f = section.form
    assert f.isVisibleTo(section) and not f.delete.isVisibleTo(section)
    f.preset.setCurrentIndex(f.preset.findData("support"))
    assert f.target.prefix() == "$" and f.target.decimals() == 2
    f.target.setValue(250.5)
    f.window.setCurrentIndex(f.window.findData("until_reset"))
    f.label.setText("  New mic  ")
    assert not f.custom.isVisibleTo(section)
    f.save.click()
    assert sent(rig, "goals.set") == [
        {"preset": "support", "target": 25050, "window": "until_reset", "label": "New mic"}
    ]
    made = {
        "id": "goal-4", "preset": "support", "target": 25050, "window": "until_reset",
        "label": "New mic", "unit": "usd_cents", "progress": 0, "started_ms": 1,
    }  # fmt: skip
    rig.reply("goals.set", {"goal": made})
    # The reply alone puts it on the panel, and the form closes.
    assert list(section.rows) == ["goal-1", "tips", "goal-4"]
    assert section.rows["goal-4"].bar.format() == "$0.00 / $250.50 (0%)"
    assert not f.isVisibleTo(section)
    # Then the event, the same for every booth.
    rig.send({"event": "goals", "data": payload(SUBS, TIPS, made)})
    assert list(section.rows) == ["goal-1", "tips", "goal-4"]


def test_a_custom_goal_sends_its_kinds_and_weights(rig, section):
    section.new_btn.click()
    f = section.form
    f.preset.setCurrentIndex(f.preset.findData("custom"))
    assert f.custom.isVisibleTo(section)
    assert "hype_train" not in f.kind_on
    f.target.setValue(1000)
    # No kind ticked: the booth says so before asking the engine.
    f.save.click()
    assert rig.calls("goals.set") == []
    assert "at least one kind" in f.error.text()
    f.kind_on["cheer"].setChecked(True)
    f.kind_weight["cheer"].setValue(2)
    f.kind_on["member_gift"].setChecked(True)
    f.kind_weight["member_gift"].setValue(5)
    f.tier_points.setChecked(True)
    f.save.click()
    assert sent(rig, "goals.set") == [
        {
            "preset": "custom",
            "target": 1000,
            "window": "stream",
            "weights": [{"kind": "cheer", "weight": 2}, {"kind": "member_gift", "weight": 5}],
            "tier_points": True,
        }
    ]


def test_the_engines_refusal_shows_in_the_form(rig, section):
    section.new_btn.click()
    section.form.save.click()
    rig.reply("goals.set", error="`target` is from 1 to 1000000000000")
    f = section.form
    assert f.isVisibleTo(section)
    assert f.error.isVisibleTo(section) and "target" in f.error.text()
    assert f.save.isEnabled()


def test_edit_fills_the_form_and_replaces_that_goal(rig, rig_custom):
    section = rig_custom.goals
    section.rows["goal-3"].edit.click()
    f = section.form
    assert f.preset.currentData() == "custom"
    assert f.target.value() == 1000
    assert f.kind_on["sub"].isChecked() and f.kind_weight["sub"].value() == 10
    assert f.kind_on["follow"].isChecked() and not f.kind_on["cheer"].isChecked()
    assert f.tier_points.isChecked()
    f.target.setValue(2000)
    f.save.click()
    spec = sent(rig, "goals.set")[-1]
    assert spec["id"] == "goal-3" and spec["target"] == 2000
    assert spec["weights"] == [{"kind": "follow", "weight": 1}, {"kind": "sub", "weight": 10}]
    # A dollars goal edits in dollars.
    section.rows["tips"].edit.click()
    assert f.target.value() == 250.0 and f.target.prefix() == "$"
    assert f.window.currentData() == "until_reset"


@pytest.fixture
def rig_custom(rig, settings):
    p = rig.start(TotalsPanel(settings), goals_hello(SUBS, TIPS, CUSTOM))
    p.goals.confirm = lambda *_a: True
    return p


def test_reset_asks_then_takes_it_to_zero(rig, section):
    asked = []
    section.confirm = lambda title, text: asked.append(text) or False
    section.rows["tips"].reset.click()
    assert rig.calls("goals.reset") == []
    assert "Support ($) (until reset)" in asked[0]
    section.confirm = lambda *_a: True
    section.rows["tips"].reset.click()
    assert sent(rig, "goals.reset") == [{"id": "tips"}]
    rig.reply("goals.reset", {"id": "tips", "reset": True})
    rig.send({"event": "goals", "data": payload(SUBS, dict(TIPS, progress=0, started_ms=2))})
    assert section.rows["tips"].bar.value() == 0
    assert section.rows["tips"].bar.format() == "$0.00 / $250.00 (0%)"


def test_a_failed_reset_says_why(rig, section):
    section.rows["goal-1"].reset.click()
    rig.reply("goals.reset", error="no goals: stream events are off")
    assert section.message.isVisibleTo(section)
    assert "stream events are off" in section.message.text()


def test_delete_from_the_form(rig, section):
    section.rows["goal-1"].edit.click()
    assert section.form.delete.isVisibleTo(section)
    section.form.delete.click()
    assert sent(rig, "goals.delete") == [{"id": "goal-1"}]
    rig.reply("goals.delete", {"id": "goal-1", "deleted": True})
    assert list(section.rows) == ["tips"]
    assert not section.form.isVisibleTo(section)


def test_a_goal_deleted_elsewhere_closes_its_form(rig, section):
    section.rows["goal-1"].edit.click()
    rig.send({"event": "goals", "data": payload(TIPS)})
    assert not section.form.isVisibleTo(section)
    rig.send({"event": "goals", "data": payload()})
    assert section.empty.isVisibleTo(section) and "No goals yet" in section.empty.text()


def test_an_engine_without_goals(rig, settings):
    panel = rig.start(TotalsPanel(settings), hello(events=[]))
    s = panel.goals
    assert not s.new_btn.isEnabled()
    assert "doesn't keep goals" in s.empty.text()
    assert rig.engine.state["goals"] is None
    # A reconnect to one that has them brings them in.
    rig.restart(json.loads(json.dumps(goals_hello(SUBS))))
    assert s.new_btn.isEnabled()
    assert list(s.rows) == ["goal-1"]


def test_overlay_opens_the_picker_on_the_goals_bar(qtbot, settings, monkeypatch):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    opened = []
    monkeypatch.setattr(w.editor, "show_overlay", lambda select=None: opened.append(select))
    totals = w.panels["totals"]
    assert totals.goals.open_overlay == w.show_goal_overlay
    totals.goals.show_overlay("tips")
    assert opened == [("goal", {"id": "tips"})]
