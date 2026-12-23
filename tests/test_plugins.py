"""The plugin manager (booth#30) against a fake engine that speaks the plugin API: the list
with live states, enable with the grant in plain words, needs-approval (approve and deny),
restart and disable, redacted logs, an attached plugin's token, providers, and plugin docks."""

from __future__ import annotations

import json
import logging

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit
from shiboken6 import Shiboken

from castwright_booth import plugins as pm
from castwright_booth.connection import Connection
from castwright_booth.engine import Engine
from castwright_booth.panels import ChatPanel
from castwright_booth.urldocks import dock_url, shown_address
from castwright_booth.window import MainWindow
from fake_plugin_engine import ECHO_LOG, SECRET, FakePluginEngine
from test_panels import HELLO
from test_urldocks import FakeView


@pytest.fixture
def fake():
    return FakePluginEngine()


def connect(fake, owner) -> Engine:
    e = Engine(
        Connection("http://127.0.0.1:4499", "t"),
        socket_factory=fake.socket_factory,
        check=lambda _c, d: d("down"),
        parent=owner,
    )
    e.http = fake.http
    e.start()
    fake.sockets[-1].connected.emit()
    fake.emit("hello", json.loads(json.dumps(HELLO)))
    return e


@pytest.fixture
def engine(fake, owner):
    return connect(fake, owner)


@pytest.fixture
def manager(qtbot, engine):
    m = pm.PluginManager()
    qtbot.addWidget(m)
    m.set_engine(engine)
    m.show()
    return m


def rows(panel: pm.PluginsPanel) -> list[list[str]]:
    return [
        [panel.list.topLevelItem(i).text(c) for c in range(3)]
        for i in range(panel.list.topLevelItemCount())
    ]


def posts(fake):
    return [r for r in fake.requests if r[0] == "POST"]


def picked(manager, pid) -> pm.PluginsPanel:
    panel = manager.plugins
    panel.select(pid)
    assert panel.selected_id() == pid
    return panel


# ---- the list ----


def test_it_lists_every_plugin_with_version_and_state(manager):
    assert rows(manager.plugins) == [
        ["broken", "", "Broken manifest"],
        ["Echo", "1.0.0", "Off"],
        ["Relay", "1.0.0", "Off"],
    ]
    panel = picked(manager, "broken")
    assert "`api` must be" in panel.state_label.text()
    assert not panel.grant_button.isEnabled()
    panel = picked(manager, "echo")
    assert panel.meta.text().startswith("echo · 1.0.0 · MIT · managed")
    assert panel.state_label.text() == "Off"
    assert panel.grant_button.text() == "Enable…" and panel.grant_button.isEnabled()
    assert not panel.restart_button.isEnabled() and not panel.disable_button.isEnabled()
    assert not panel.token_button.isVisible()


def test_states_update_live_from_plugin_state_events(manager, fake):
    panel = picked(manager, "echo")
    fake.plugins["echo"]["enabled"] = True
    fake.set_state("echo", "running")
    assert rows(panel)[1][2] == "Running"
    fake.crashes("echo")
    assert rows(panel)[1][2] == "Restarting"
    assert panel.state_label.text() == "Restarting: exited with status 2"
    assert panel.state_label.property("cwRole") == "warning"
    fake.set_state("echo", "failed", "5 crashes in 5 minutes")
    assert panel.state_label.property("cwRole") == "danger"
    # Restart is the way out of failed.
    assert panel.restart_button.isEnabled()


def test_without_an_engine_or_plugins_it_says_so(qtbot, owner):
    m = pm.PluginManager()
    qtbot.addWidget(m)
    m.set_engine(None)
    assert m.plugins.empty.text() == pm.NO_ENGINE
    assert m.providers.status.text() == pm.NO_ENGINE
    e = connect(FakePluginEngine(has_plugins=False), owner)
    m.set_engine(e)
    assert m.plugins.empty.text() == pm.UNSUPPORTED
    assert m.providers.status.text() == pm.NO_PROVIDERS
    assert not m.plugins.rescan_button.isEnabled()


# ---- permissions ----


def test_plain_words():
    assert pm.plain("chat:publish") == "Publish chat"
    assert pm.plain("events:publish:twitch") == "Publish Twitch events"
    assert pm.plain("scenes:switch") == "Switch scenes and the stream type"
    assert pm.plain("made:up") == "made:up"
    # Read-only: said plainly, and never marked as changing the stream (booth#117).
    assert pm.plain("chat:feed:youtube") == "Hear YouTube chat from Castwright while live"
    assert "chat:feed:youtube" not in pm.HEAVY
    # Opening a prediction posts in chat and puts the overlay up, and settling moves points.
    assert pm.plain("predictions:run").startswith("Run predictions")
    assert "predictions:run" in pm.HEAVY


def test_enable_shows_the_permissions_in_plain_words_then_grants(manager, fake):
    panel = picked(manager, "echo")
    d = panel.ask_grant()
    assert d.mode == "enable"
    texts = {s: b.text() for s, b in d.boxes.items()}
    assert texts["chat:publish"] == "Publish chat"
    assert texts["events:publish:twitch"] == "Publish Twitch events"
    assert texts["scenes:switch"].startswith("Switch scenes")
    assert "changes what goes out" in texts["scenes:switch"]
    # Heavy scopes are marked and start off; the rest start on.
    assert not d.boxes["scenes:switch"].isChecked()
    assert d.boxes["chat:publish"].isChecked()
    assert pm.color("warning").name() in d.boxes["scenes:switch"].styleSheet()
    d.boxes["events:publish:twitch"].setChecked(False)
    d.ok.click()
    assert fake.called("plugins.enable")[-1] == {
        "id": "echo",
        "scopes": ["state:read", "chat:publish"],
    }
    assert rows(panel)[1][2] == "Running"
    assert panel.status.text() == "Echo is on."
    assert "✓ Publish chat" in panel.perms.text()
    assert "Publish Twitch events <i>(not granted)</i>" in panel.perms.text()
    assert panel.restart_button.isEnabled() and panel.disable_button.isEnabled()
    assert panel.grant_button.text() == "Permissions…"


def test_live_control_is_red_and_starts_off(manager, fake):
    fake.plugins["echo"]["permissions"].append("live:control")
    manager.plugins.engine.call("plugins.list", ok=manager.plugins.engine.take_plugins)
    d = picked(manager, "echo").ask_grant()
    live = d.boxes["live:control"]
    assert "can take the show live" in live.text()
    assert pm.color("danger").name() in live.styleSheet()
    assert not live.isChecked()
    d.reject()
    assert pm.color("danger").name() in manager.plugins.perms.text()


def test_cancel_grants_nothing(manager, fake):
    picked(manager, "echo").ask_grant().reject()
    assert fake.called("plugins.enable") == []


def enable(manager, pid="echo"):
    d = picked(manager, pid).ask_grant()
    d.ok.click()
    return manager.plugins


def test_a_version_that_asks_for_more_needs_approval_and_can_be_approved(manager, fake):
    panel = enable(manager)
    fake.asks_for_more("echo", [*fake.plugins["echo"]["permissions"], "chat:read"])
    assert rows(panel)[1][2] == "Needs approval"
    assert panel.grant_button.text() == "Review permissions…"
    assert not panel.restart_button.isEnabled()
    d = panel.ask_grant()
    assert d.mode == "approve"
    assert "asks for more than you approved" in d.findChild(QLabel, "grant-heading").text()
    assert d.boxes["chat:read"].text().endswith("(new)")
    assert d.boxes["chat:read"].isChecked()
    # What was granted stays granted, what wasn't stays off.
    assert d.boxes["chat:publish"].isChecked() and not d.boxes["scenes:switch"].isChecked()
    d.ok.click()
    assert fake.called("plugins.enable")[-1]["scopes"] == [
        "state:read",
        "chat:publish",
        "events:publish:twitch",
        "chat:read",
    ]
    assert rows(panel)[1][2] == "Running"


def test_deny_keeps_it_off(manager, fake):
    panel = enable(manager)
    fake.asks_for_more("echo", [*fake.plugins["echo"]["permissions"], "live:control"])
    d = panel.ask_grant()
    assert not d.boxes["live:control"].isChecked()
    d.deny.click()
    assert fake.called("plugins.disable")[-1] == {"id": "echo"}
    assert rows(panel)[1][2] == "Off"
    assert panel.status.text() == "Echo stays off."


def test_permissions_replaces_the_grant(manager, fake):
    panel = enable(manager)
    d = panel.ask_grant()
    assert d.mode == "change"
    d.boxes["chat:publish"].setChecked(False)
    d.ok.click()
    assert fake.called("plugins.grant")[-1] == {
        "id": "echo",
        "scopes": ["state:read", "events:publish:twitch"],
    }
    assert panel.status.text() == "Permissions saved."
    assert "Publish chat <i>(not granted)</i>" in panel.perms.text()


# ---- restart, disable, rescan ----


def test_restart_and_disable(manager, fake):
    panel = enable(manager)
    panel.restart_button.click()
    assert fake.called("plugins.restart")[-1] == {"id": "echo"}
    assert rows(panel)[1][2] == "Running" and panel.status.text() == "Restarted."
    panel.disable_button.click()
    assert fake.called("plugins.disable")[-1] == {"id": "echo"}
    assert rows(panel)[1][2] == "Off"
    assert not panel.restart_button.isEnabled()


def test_an_engine_refusal_is_shown(manager, fake):
    panel = enable(manager)
    fake.plugins["echo"]["state"] = "found"  # the engine knows better than the booth
    panel.restart_button.click()
    assert panel.status.text() == "Couldn't restart it: `echo` is found; enable it first"


def test_rescan_finds_new_plugins(manager, fake):
    from fake_plugin_engine import plugin

    fake.plugins["zz"] = plugin("zz", "Zed", permissions=["chat:read"])
    manager.plugins.rescan_button.click()
    assert [r[0] for r in rows(manager.plugins)][-1] == "Zed"
    assert manager.plugins.status.text() == "Rescanned."


# ---- logs ----


def test_redact_blanks_secrets():
    out = [pm.redact(x) for x in ECHO_LOG]
    text = "\n".join(out)
    for leak in (SECRET, "hunter2", "sk-live", "abcd1234efgh5678", "SECRETKEY"):
        assert leak not in text, leak
    assert out[0] == ECHO_LOG[0] and out[-1] == ECHO_LOG[-1]
    assert "token=[redacted]" in text and "oauth:[redacted]" in text


def test_the_log_shows_the_last_lines_redacted(manager, fake):
    panel = picked(manager, "echo")
    assert fake.called("plugins.log")[-1] == {"id": "echo", "lines": pm.LOG_LINES}
    shown = panel.log.toPlainText()
    assert shown.splitlines()[0] == "echo 1.0.0 starting"
    for leak in (SECRET, "hunter2", "sk-live", "abcd1234efgh5678", "SECRETKEY"):
        assert leak not in shown, leak
    # A state change reads it again.
    n = len(fake.called("plugins.log"))
    fake.plugins["echo"]["enabled"] = True
    fake.crashes("echo")
    assert len(fake.called("plugins.log")) == n + 1
    fake.logs["echo"].append("new line")
    panel.log_button.click()
    assert panel.log.toPlainText().endswith("new line")


# ---- an attached plugin's token ----


def test_an_attached_plugin_gets_a_token_shown_once(qtbot, manager, fake, caplog):
    caplog.set_level(logging.DEBUG)
    panel = enable(manager, "relay")
    assert rows(panel)[2][2] == "Waiting"
    assert "no token yet" in panel.state_label.text()
    assert panel.token_button.isVisible() and panel.token_button.isEnabled()
    asked = []
    panel.confirm_token = lambda name: asked.append(name) or True
    panel.token_button.click()
    assert asked == ["Relay"]
    assert posts(fake)[-1] == (
        "POST",
        "/tokens",
        {"id": "relay", "scopes": ["events:publish:external", "data:write:own"], "replace": True},
    )
    # The grant is set again so the engine ties the plugin to its token.
    assert fake.called("plugins.grant")[-1]["id"] == "relay"
    assert fake.plugins["relay"]["token"] == "relay"
    assert "waiting for it to connect" in panel.state_label.text()
    secret = panel.secret_dialog
    assert secret.field.text() == SECRET
    secret.copy.click()
    assert QApplication.clipboard().text() == SECRET
    QApplication.clipboard().clear()
    secret.accept()
    qtbot.waitUntil(lambda: panel.secret_dialog is None)
    assert SECRET not in caplog.text
    assert SECRET not in panel.status.text()
    for w in QApplication.allWidgets():
        if Shiboken.isValid(w) and isinstance(w, (QLineEdit, QLabel)):
            assert SECRET not in w.text()
        if Shiboken.isValid(w) and isinstance(w, QPlainTextEdit):
            assert SECRET not in w.toPlainText()


def test_no_token_without_a_yes_and_never_for_a_managed_plugin(manager, fake):
    panel = enable(manager, "relay")
    panel.confirm_token = lambda _name: False
    panel.token_button.click()
    assert posts(fake) == []
    panel = enable(manager, "echo")
    assert not panel.token_button.isVisible()
    panel.ask_token()
    assert posts(fake) == []


def test_the_tokens_tab_is_the_tokens_panel(manager, fake):
    enable(manager, "relay")
    manager.plugins.confirm_token = lambda _n: True
    manager.plugins.token_button.click()
    manager.plugins.secret_dialog.accept()
    manager.show_tab("tokens")
    assert manager.tabs.currentWidget() is manager.tokens
    assert [t["id"] for t in manager.tokens.tokens] == ["relay"]


# ---- providers ----


def test_providers_show_each_slot_and_set_one(manager, fake):
    p = manager.providers
    chat = p.boxes["chat.youtube"]
    assert chat.currentData() == "duplexchat"
    # The engine never reads chat: no Engine choice there.
    assert [chat.itemData(i) for i in range(chat.count())] == ["echo", "relay", "off", "duplexchat"]
    assert chat.itemText(3) == "duplexchat (not installed)"
    events = p.boxes["events.youtube"]
    assert [events.itemData(i) for i in range(events.count())] == ["engine", "echo", "relay", "off"]
    assert events.itemText(1) == "Echo (off)"
    assert "YouTube chat is quiet: duplexchat isn't running." in p.quiet.text()

    events.setCurrentIndex(events.findData("echo"))
    events.activated.emit(events.currentIndex())
    assert fake.called("providers.set")[-1] == {"events.youtube": "echo"}
    assert p.status.text() == "Saved."
    assert manager.plugins.engine.state["providers"]["events.youtube"] == "echo"
    assert "YouTube events is quiet: Echo isn't running." in p.quiet.text()


def test_a_refused_provider_goes_back(manager, fake):
    p = manager.providers
    box = p.boxes["chat.twitch"]
    del fake.plugins["relay"]  # gone from the engine, still in the booth's list
    box.setCurrentIndex(box.findData("relay"))
    box.activated.emit(box.currentIndex())
    assert p.status.text() == "Couldn't change it: no plugin `relay`"
    assert box.currentData() == "duplexchat"


def test_the_providers_event_redraws(manager, fake):
    fake.providers["subs.twitch"] = "off"
    fake.emit("providers", dict(fake.providers))
    assert manager.providers.boxes["subs.twitch"].currentData() == "off"


# ---- plugin docks ----


@pytest.fixture
def window(qtbot, settings, engine):
    w = MainWindow(settings=settings)
    w.url_docks._view_factory = lambda parent, url: FakeView(parent, url)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    w.engine = engine
    engine.changed.connect(w._engine_changed)
    w._fill_plugin_docks()
    return w


def menu_texts(w):
    return [a.text() for a in w.plugin_docks_menu.actions() if a.text()]


def test_plugin_urls():
    assert dock_url("plugin://echo/dock?size=2") == "plugin://echo/dock?size=2"
    assert shown_address("plugin://echo/dock?token=x") == "plugin://echo"
    up = {"echo": {"name": "Echo", "state": "running", "base_url": "http://127.0.0.1:3199/"}}
    assert pm.resolve_plugin_url("plugin://echo/dock?size=2", up) == (
        "http://127.0.0.1:3199/dock?size=2",
        None,
    )
    assert pm.resolve_plugin_url("https://a.example/x", None) == ("https://a.example/x", None)
    assert pm.resolve_plugin_url("plugin://nope/x", up) == (None, "No plugin nope is installed.")
    down = {"echo": {"name": "Echo", "state": "backoff"}}
    assert pm.resolve_plugin_url("plugin://echo/x", down) == (
        None,
        "Echo isn't running (restarting).",
    )
    assert pm.plugin_dock_id("echo", "Main_Dock") == "url-plugin-echo-main-dock"


def test_a_running_plugins_dock_is_in_the_docks_menu_and_opens(qtbot, window, fake):
    assert "No running plugin offers a dock" in menu_texts(window)
    fake.plugins["echo"]["enabled"] = True
    fake.set_state("echo", "running")
    assert "Echo: Echo dock" in menu_texts(window)
    action = next(a for a in window.plugin_docks_menu.actions() if a.text() == "Echo: Echo dock")
    action.trigger()
    d = window.url_docks.docks["url-plugin-echo-dock"]
    assert d.spec.url == "plugin://echo/dock"
    assert d.address.text() == "plugin://echo"
    qtbot.waitUntil(lambda: d.loaded)
    assert d.view.urls == ["http://127.0.0.1:3199/dock"]
    # The layout keeps the plugin, not its port.
    assert "3199" not in window.save_state()

    # Down: the dock says so. Back on another port: it opens there.
    fake.crashes("echo")
    assert not d.loaded
    assert "Echo isn't running" in d._idle.text()
    assert "Echo: Echo dock" not in menu_texts(window)
    fake.comes_back("echo", "http://127.0.0.1:3200")
    qtbot.waitUntil(lambda: d.loaded)
    assert d.view.urls == ["http://127.0.0.1:3200/dock"]
    # Opening it again raises the same dock.
    window.open_plugin_dock("echo", pm.plugin_docks(window._plugins())[0][1])
    assert list(window.url_docks.docks) == ["url-plugin-echo-dock"]


def test_the_manager_opens_a_plugins_dock(qtbot, window, fake):
    m = window.show_plugins()
    panel = enable(m)
    button = panel.docks_box.findChild(type(panel.restart_button), "plugin-dock-dock")
    button.click()
    d = window.url_docks.docks["url-plugin-echo-dock"]
    qtbot.waitUntil(lambda: d.loaded)
    assert d.view.urls == ["http://127.0.0.1:3199/dock"]


def test_the_booth_menu_opens_the_manager(window):
    action = next(a for a in window.menu.actions()[0].menu().actions() if a.text() == "&Plugins…")
    action.trigger()
    assert window.plugin_manager.isVisible()
    assert window.plugin_manager.tabs.currentWidget() is window.plugin_manager.plugins
    assert [r[0] for r in rows(window.plugin_manager.plugins)] == ["broken", "Echo", "Relay"]


def test_chats_no_provider_notice_opens_providers(window, fake):
    chat = window.panels["chat"]
    assert isinstance(chat, ChatPanel)
    chat.set_engine(window.engine)
    fake.providers.update({"chat.twitch": "off", "chat.youtube": "off"})
    fake.emit("providers", dict(fake.providers))
    assert 'href="plugins"' in chat.notice.text()
    chat.notice.linkActivated.emit("plugins")
    assert window.plugin_manager.tabs.currentWidget() is window.plugin_manager.providers
