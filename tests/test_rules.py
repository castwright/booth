"""Event rules (castwright/castwright#683) in the plugin manager, against a fake engine that
speaks ``stream-events.actions*``: the list with why a rule can't fire, a new rule with an
action's params from its schema and the event's values, editing, removing, the engine's
problems shown on the form, and Test."""

from __future__ import annotations

import pytest

from castwright_booth import plugins as pm
from castwright_booth import rules as rl
from fake_plugin_engine import FakePluginEngine
from test_plugins import connect


@pytest.fixture
def fake():
    f = FakePluginEngine()
    f.plugins["echo"]["state"] = "running"
    return f


@pytest.fixture
def manager(qtbot, fake, owner) -> pm.PluginManager:
    m = pm.PluginManager()
    qtbot.addWidget(m)
    m.set_engine(connect(fake, owner))
    m.show_tab("rules")
    m.show()
    return m


@pytest.fixture
def panel(manager) -> rl.RulesPanel:
    return manager.rules


def rows(p: rl.RulesPanel) -> list[list[str]]:
    return [
        [p.list.topLevelItem(i).text(c) for c in range(4)]
        for i in range(p.list.topLevelItemCount())
    ]


def pick(p: rl.RulesPanel, i: int) -> None:
    p.list.setCurrentItem(p.list.topLevelItem(i))


# ---- pure helpers ----


def test_rules_read_in_words():
    assert rl.when_text({"kind": "sub", "platform": "twitch", "tier": "3", "gifted": True}) == (
        "Sub on Twitch, tier 3, gifted"
    )
    assert rl.when_text({"kind": "cheer", "min": 500.0}) == "Cheer, 500+ bits"
    assert rl.when_text({"kind": "donation", "min": 2.5}) == "Tip, $2.5 or more"
    assert rl.when_text({"kind": "redemption", "reward": "Hydrate"}) == (
        "Channel points redemption, reward “Hydrate”"
    )
    assert rl.status_text({"enabled": False, "ready": False}) == ("Off", "muted")
    assert rl.status_text({"ready": False, "why": "`x` isn't running"}) == (
        "`x` isn't running",
        "warning",
    )
    assert rl.stored({"id": "a", "enabled": True, "ready": True, "kind": "sub"}) == {
        "id": "a",
        "kind": "sub",
    }
    assert rl.stored({"id": "a", "enabled": False, "why": "x"})["enabled"] is False


def test_a_test_event_passes_the_rules_filters():
    e = rl.test_event(
        {"id": "big", "kind": "gift", "min": 20, "tier": "Tier 3", "platform": "Twitch"}
    )
    assert e["rule"] == "big" and e["kind"] == "gift" and e["platform"] == "twitch"
    assert e["amount"] == {"count": 20, "tier": "Tier 3"}
    assert rl.test_event({"kind": "cheer", "min": 1000})["amount"] == {"bits": 1000}
    assert rl.test_event({"kind": "cheer"})["amount"] == {"bits": 100}
    assert rl.test_event({"kind": "super_chat", "min": 20})["amount"] == {
        "micros": 20_000_000,
        "currency": "USD",
    }
    assert rl.test_event({"kind": "raid", "min": 4.5})["amount"] == {"viewers": 42}
    assert rl.test_event({"kind": "sub", "gifted": True})["gifted"] is True
    assert rl.test_event({"kind": "redemption", "reward": "Hydrate"})["reward"] == {
        "id": "Hydrate",
        "title": "Hydrate",
    }
    assert "amount" not in rl.test_event({"kind": "follow"})


def test_params_take_the_schemas_type_or_an_event_value():
    assert rl.param_value("{count}", {"type": "integer"}) == "{count}"
    assert rl.param_value("3", {"type": "integer"}) == 3
    assert rl.param_value("1.5", {"type": "number"}) == 1.5
    assert rl.param_value("true", {"type": "boolean"}) is True
    assert rl.param_value("007", {"type": "string"}) == "007"
    assert rl.param_value("hi {user}", {"type": "string"}) == "hi {user}"
    assert rl.param_value("2", None) == 2
    assert rl.param_value("hello", None) == "hello"
    with pytest.raises(ValueError, match="whole number"):
        rl.param_value("lots", {"type": "integer"})
    with pytest.raises(ValueError, match="whole number"):
        rl.param_value("1.5", {"type": "integer"})
    assert "count" in rl.values_for("gift") and "bits" not in rl.values_for("gift")
    assert "reward_id" in rl.values_for("redemption")
    assert "message" not in rl.values_for("follow")


# ---- the tab ----


def test_the_list_says_what_fires_and_why_not(panel, fake):
    assert rows(panel) == [
        ["raid-echo", "Raid, 5+ viewers", "echo · echo.say", "Ready"],
        ["ghost", "Follow", "ghost · boo", "Off"],
    ]
    assert panel.new_btn.isEnabled()
    assert not panel.test_btn.isEnabled()
    pick(panel, 0)
    assert panel.test_btn.isEnabled() and panel.edit_btn.isEnabled()

    # Echo stops: the rule can't fire, and the list says so.
    fake.set_state("echo", "stopped")
    assert rows(panel)[0][3] == "`echo` isn't running"


def test_an_engine_without_rules_says_so(qtbot, owner):
    fake = FakePluginEngine(has_rules=False)
    m = pm.PluginManager()
    qtbot.addWidget(m)
    m.set_engine(connect(fake, owner))
    m.show_tab("rules")
    m.show()
    assert m.rules.empty.text() == rl.UNSUPPORTED
    assert not m.rules.new_btn.isEnabled()


def test_a_new_rule_with_params_from_the_schema(panel, fake):
    panel.new()
    f = panel.form
    assert f.isVisible()
    f.kind.setCurrentIndex(f.kind.findData("sub"))
    f.platform.setCurrentIndex(f.platform.findData("twitch"))
    f.tier.setCurrentIndex(f.tier.findData("3"))
    f.plugin.setCurrentIndex(f.plugin.findData("echo"))
    f.action.setCurrentIndex(f.action.findData("echo.boom"))
    assert f.action_help.text() == "An emote explosion"
    assert set(f.param_boxes) == {"emote", "count"}
    # The value menus offer the sub's values.
    count = f.param_boxes["count"]
    assert "{count}" in [count.itemText(i) for i in range(count.count())]
    f.param_boxes["emote"].setEditText("{user_login}")
    count.setEditText("{count}")
    f.extra.setPlainText('{"size": 2}')
    f.save.click()

    assert not f.isVisible()
    new = fake.rules[-1]
    assert new == {
        "id": "sub-1",
        "kind": "sub",
        "platform": "twitch",
        "tier": "3",
        "plugin": "echo",
        "action": "echo.boom",
        "params": {"size": 2, "emote": "{user_login}", "count": "{count}"},
    }
    # The rules that were there go back as they were, minus what the listing adds.
    assert fake.rules[0]["id"] == "raid-echo" and "ready" not in fake.rules[0]
    assert fake.rules[1]["enabled"] is False
    assert rows(panel)[2] == ["sub-1", "Sub on Twitch, tier 3", "echo · echo.boom", "Ready"]
    assert panel.status.text() == "Added sub-1."


def test_a_param_that_doesnt_fit_stays_on_the_form(panel, fake):
    panel.new()
    f = panel.form
    f.plugin.setCurrentIndex(f.plugin.findData("echo"))
    f.action.setCurrentIndex(f.action.findData("echo.boom"))
    f.param_boxes["count"].setEditText("lots")
    f.save.click()
    assert f.error.isVisibleTo(f)
    assert "count isn't a whole number" in f.error.text()
    assert len(fake.rules) == 2


def test_the_engines_problems_show_on_the_form(panel, fake):
    pick(panel, 1)
    panel.edit()
    f = panel.form
    # ghost isn't running, but the rule keeps it, marked.
    assert f.plugin.currentText() == "ghost (not running)"
    assert f.action.currentText() == "boo (not offered)"
    assert not f.enabled.isChecked()
    # The engine refuses it: the fake stands in for one that no longer knows follows.
    fake.KINDS = ("raid",)
    f.save.click()
    assert "kind `follow` isn't a stream event kind" in f.error.text()
    assert f.isVisible() and f.save.isEnabled()


def test_editing_keeps_its_params_and_name(panel, fake):
    pick(panel, 0)
    panel.edit()
    f = panel.form
    assert f.rule_id.text() == "raid-echo"
    assert f.has_min.isChecked() and f.min.value() == 5
    # Say has no schema: its params are in the JSON field.
    assert f.extra.toPlainText() == '{"text": "{user_login} raided with {viewers}"}'
    f.min.setValue(10)
    f.save.click()
    assert fake.rules[0] == {
        "id": "raid-echo",
        "kind": "raid",
        "min": 10,
        "plugin": "echo",
        "action": "echo.say",
        "params": {"text": "{user_login} raided with {viewers}"},
    }


def test_remove_asks_first(panel, fake):
    asked = []
    panel.confirm = lambda title, text: asked.append(text) or False
    pick(panel, 1)
    panel.remove()
    assert len(fake.rules) == 2 and "ghost" in asked[0]
    panel.confirm = lambda *_a: True
    panel.remove()
    assert [r["id"] for r in fake.rules] == ["raid-echo"]
    assert panel.status.text() == "Removed ghost."


def test_test_fires_a_made_up_event_at_the_rule(panel, fake):
    pick(panel, 0)
    panel.test()
    sent = fake.called("stream-events.actions.test")[-1]
    assert sent["rule"] == "raid-echo" and sent["kind"] == "raid"
    assert sent["amount"] == {"viewers": 42}
    assert panel.status.text() == 'echo · echo.say answered {"echo": "test_viewer"}'

    pick(panel, 1)
    panel.test()
    assert panel.status.text() == "ghost · boo failed (503): no plugin `ghost` is installed"


def test_a_level_name_tier_survives_an_edit(panel, fake):
    fake.rules.append(
        {"id": "gold", "kind": "member", "tier": "Gold", "plugin": "echo", "action": "echo.say"}
    )
    panel.refresh()
    pick(panel, 2)
    panel.edit()
    assert panel.form.tier.currentText() == "Gold"
    panel.form.save.click()
    assert fake.rules[2]["tier"] == "Gold"
