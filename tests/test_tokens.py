"""API tokens (booth#72): make, list and revoke the engine's extra tokens, against a fake engine."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, QSettings, QStandardPaths, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit
from shiboken6 import Shiboken

from castwright_booth import plugins as pm
from castwright_booth import tokens as tk
from castwright_booth.connection import Connection
from castwright_booth.engine import Engine
from castwright_booth.plugins import PluginManager
from castwright_booth.window import MainWindow
from conftest import FakeSocket

API = "a" * 64
#: Shaped like the engine's (`cwt_` + 64 hex) but made up here; never a real token.
SECRET = "cwt_" + "5ec7e7" * 10 + "abcd"
MADE = 1_765_000_000_000


class FakeTokenEngine(QObject):
    """Answers the token routes the way castwright/castwright#309 does, synchronously, and
    sends the ``tokens`` event after each change."""

    changed = Signal(str)

    def __init__(self, tokens=None, has_tokens: bool = True) -> None:
        super().__init__()
        self.conn = Connection("http://e:4466", API)
        self.state = {"tokens": None}
        self.is_open = True
        self.has_tokens = has_tokens
        self.tokens = list(tokens or [])
        self.calls: list[tuple[str, str, object]] = []
        self.next_secret = SECRET

    def stop(self) -> None:
        self.is_open = False

    def listing(self):
        return {"tokens": [dict(t) for t in self.tokens]}

    def event(self) -> None:
        self.state["tokens"] = self.listing()["tokens"]
        self.changed.emit("tokens")

    def http(self, verb, path, body=None, ok=None, err=None, bearer=None):
        self.calls.append((verb, path, body))
        if not self.has_tokens:
            err("Not Found")
        elif verb == "GET" and path == "/tokens":
            ok(self.listing())
        elif verb == "POST" and path == "/tokens":
            taken = any(t["id"] == body["id"] for t in self.tokens)
            if taken and not body.get("replace"):
                err(f"a token `{body['id']}` exists; pass replace to make a new one")
                return
            self.tokens = [t for t in self.tokens if t["id"] != body["id"]]
            t = {"id": body["id"], "scopes": sorted(body["scopes"]), "created_ms": MADE}
            self.tokens.append(t)
            ok({**t, "token": self.next_secret})
            self.event()
        elif verb == "DELETE" and path.startswith("/tokens/"):
            gone = path.removeprefix("/tokens/")
            if not any(t["id"] == gone for t in self.tokens):
                err(f"no token `{gone}`")
                return
            self.tokens = [t for t in self.tokens if t["id"] != gone]
            ok({"revoked": gone})
            self.event()
        else:
            err("Not Found")


def rows(panel: tk.TokensPanel) -> list[list[str]]:
    return [
        [panel.list.topLevelItem(i).text(c) for c in range(3)]
        for i in range(panel.list.topLevelItemCount())
    ]


def pick(panel: tk.TokensPanel, token_id: str) -> None:
    for i in range(panel.list.topLevelItemCount()):
        item = panel.list.topLevelItem(i)
        item.setSelected(item.text(0) == token_id)


@pytest.fixture
def engine(owner):
    e = FakeTokenEngine(
        [
            {"id": "relay", "scopes": ["events:publish:external"], "created_ms": MADE},
            {"id": "deck", "scopes": ["live:control", "state:read"], "created_ms": MADE},
        ]
    )
    e.setParent(owner)
    return e


@pytest.fixture
def panel(qtbot, engine):
    p = tk.TokensPanel()
    qtbot.addWidget(p)
    p.set_engine(engine)
    return p


def test_it_lists_the_tokens_with_their_scopes_and_when_they_were_made(panel, engine):
    assert ("GET", "/tokens", None) in engine.calls
    assert [r[:2] for r in rows(panel)] == [
        ["deck", "live:control, state:read"],
        ["relay", "events:publish:external"],
    ]
    assert rows(panel)[0][2] == tk.created_text(MADE) != ""
    assert panel.status.text() == ""
    # The one that can go live is drawn in red.
    deck = panel.list.topLevelItem(0)
    assert deck.foreground(1).color() == tk.color("danger")
    assert panel.list.topLevelItem(1).foreground(1).color() != tk.color("danger")


def test_it_says_when_there_are_none(qtbot, owner):
    e = FakeTokenEngine()
    e.setParent(owner)
    p = tk.TokensPanel()
    qtbot.addWidget(p)
    p.set_engine(e)
    assert rows(p) == []
    assert p.status.text() == tk.EMPTY
    assert p.make.isEnabled()


def test_without_an_engine_it_says_so(qtbot):
    p = tk.TokensPanel()
    qtbot.addWidget(p)
    p.set_engine(None)
    assert p.status.text() == tk.NO_ENGINE
    assert not p.make.isEnabled() and not p.revoke.isEnabled()


def test_an_engine_without_tokens_says_to_update(qtbot, owner):
    e = FakeTokenEngine(has_tokens=False)
    e.setParent(owner)
    p = tk.TokensPanel()
    qtbot.addWidget(p)
    p.set_engine(e)
    assert p.status.text() == tk.UNSUPPORTED
    assert not p.make.isEnabled()


def test_the_tokens_event_redraws_the_list(panel, engine):
    engine.tokens = [{"id": "solo", "scopes": ["state:read"], "created_ms": MADE}]
    calls = len(engine.calls)
    engine.event()
    assert [r[0] for r in rows(panel)] == ["solo"]
    # The event carries the list: no need to ask again.
    assert len(engine.calls) == calls


def test_the_engine_keeps_the_tokens_event(qtbot, owner):
    e = Engine(Connection("http://e:4466", API), socket_factory=FakeSocket, parent=owner)
    with qtbot.waitSignal(e.changed) as got:
        e.on_message(
            {
                "event": "tokens",
                "data": {"tokens": [{"id": "x", "scopes": ["state:read"], "created_ms": MADE}]},
            }
        )
    assert got.args == ["tokens"]
    assert e.state["tokens"] == [{"id": "x", "scopes": ["state:read"], "created_ms": MADE}]


def test_tokens_of_drops_anything_but_id_scopes_and_created():
    got = tk.tokens_of(
        {
            "tokens": [
                {"id": "b", "scopes": ["state:read"], "created_ms": 1, "token": SECRET},
                {"no": 1},
            ]
        }
    )
    assert got == [{"id": "b", "scopes": ["state:read"], "created_ms": 1}]
    assert tk.tokens_of(None) == []


def test_the_scope_picker_has_the_engines_scopes_and_marks_live_control(panel):
    d = panel.ask_make()
    assert d is not None
    names = [s for s, _ in tk.SCOPES]
    assert "admin" not in names
    assert {
        "state:read",
        "chat:feed:youtube",
        "points:read",
        "points:spend",
        "audio:duck",
        "audio:monitor",
        "events:publish:external",
        "live:control",
        "themes:write",
    } <= set(names)
    assert list(d.boxes) == names
    live = d.boxes["live:control"]
    assert "can go live" in live.text()
    assert tk.color("danger").name() in live.styleSheet()
    assert all(not b.styleSheet() for s, b in d.boxes.items() if s != "live:control")
    d.reject()


#: castwright_api::scopes::SCOPES on the engine's main, less ``admin``. Add a scope here and in
#: tk.SCOPES (with plain words in plugins.PLAIN) once its engine PR has merged.
ENGINE_SCOPES = (
    "state:read",
    "data:read",
    "data:write:own",
    "chat:publish",
    "chat:read",
    "chat:feed:youtube",
    "events:read",
    "actions:provide",
    "actions:invoke",
    "points:read",
    "points:spend",
    "points:award",
    "sources:provide",
    "docks:provide",
    "scenes:switch",
    "scenes:edit",
    "live:control",
    "record:control",
    "markers:write",
    "predictions:run",
    "stream-info:write",
    "audio:write",
    "audio:duck",
    "audio:monitor",
    "themes:write",
)


def test_scopes_match_the_engine_and_each_has_plain_words():
    names = [s for s, _ in tk.SCOPES]
    assert len(names) == len(set(names))
    fixed = [s for s in names if not s.startswith("events:publish:")]
    assert fixed == list(ENGINE_SCOPES)
    assert all(what for _, what in tk.SCOPES)
    missing = [s for s in fixed if s not in pm.PLAIN]
    assert missing == []


def test_make_needs_a_good_id_and_a_scope(panel):
    d = panel.ask_make()
    assert not d.make.isEnabled()
    d.id_field.setText("my-plugin")
    assert not d.make.isEnabled()
    d.boxes["state:read"].setChecked(True)
    assert d.make.isEnabled()
    # The validator refuses what the engine would.
    d.id_field.clear()
    d.id_field.insert("Bad Id")
    assert not d.id_field.hasAcceptableInput()
    d.reject()


def test_an_id_that_exists_needs_replace(panel):
    d = panel.ask_make()
    d.id_field.setText("relay")
    d.boxes["state:read"].setChecked(True)
    assert not d.replace.isHidden()
    assert not d.make.isEnabled()
    d.replace.setChecked(True)
    assert d.make.isEnabled()
    d.id_field.setText("fresh")
    assert d.replace.isHidden()
    d.reject()


def test_making_one_shows_the_secret_once_with_copy(qtbot, panel, engine):
    d = panel.ask_make()
    d.id_field.setText("my-plugin")
    d.boxes["state:read"].setChecked(True)
    d.boxes["data:write:own"].setChecked(True)
    d.make.click()
    posted = next(c[2] for c in engine.calls if c[:2] == ("POST", "/tokens"))
    assert posted == {"id": "my-plugin", "scopes": ["state:read", "data:write:own"]}
    assert "my-plugin" in [r[0] for r in rows(panel)]

    s = panel.secret_dialog
    assert s is not None and s.isVisible()
    assert s.field.text() == SECRET and s.field.isReadOnly()
    assert "won't be shown again" in s.findChild(QLabel, "token-not-shown-again").text()
    s.copy.click()
    assert QGuiApplication.clipboard().text() == SECRET
    QGuiApplication.clipboard().clear()

    s.accept()
    assert s.field.text() == ""
    qtbot.waitUntil(lambda: panel.secret_dialog is None)
    # Nothing in the panel kept it.
    assert SECRET not in repr(vars(panel))


def test_replace_sends_replace(panel, engine):
    panel.make_token("relay", ["events:read"], replace=True)
    posted = next(c[2] for c in engine.calls if c[:2] == ("POST", "/tokens"))
    assert posted == {"id": "relay", "scopes": ["events:read"], "replace": True}
    assert rows(panel)[1][:2] == ["relay", "events:read"]
    panel.secret_dialog.reject()


def test_a_failed_make_says_why_and_shows_no_secret(panel):
    panel.make_token("relay", ["events:read"])
    assert "Couldn't make the token" in panel.status.text()
    assert "exists" in panel.status.text()
    assert panel.secret_dialog is None


def test_revoke_asks_first_and_says_connections_drop(panel, engine):
    asked: list[str] = []
    panel.confirm_revoke = lambda token_id: asked.append(token_id) or False
    assert not panel.revoke.isEnabled()
    pick(panel, "relay")
    assert panel.revoke.isEnabled()
    panel.revoke.click()
    assert asked == ["relay"]
    assert not any(c[0] == "DELETE" for c in engine.calls)

    panel.confirm_revoke = lambda token_id: True
    panel.revoke.click()
    assert ("DELETE", "/tokens/relay", None) in engine.calls
    assert [r[0] for r in rows(panel)] == ["deck"]


def test_the_revoke_confirm_says_connections_drop_at_once(panel, monkeypatch):
    seen = {}

    def warning(parent, title, text, *rest):
        seen["text"] = text
        return tk.QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(tk.QMessageBox, "warning", warning)
    assert panel._ask_revoke("relay") is False
    assert "relay" in seen["text"] and "at once" in seen["text"]


def test_the_booth_menu_opens_the_plugin_managers_tokens_tab(qtbot, settings, engine):
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    action = next(
        a
        for a in window.menu.actions()[0].menu().actions()
        if "tokens" in a.text().replace("&", "").lower()
    )
    window.engine = engine
    action.trigger()
    d = window.plugin_manager
    assert isinstance(d, PluginManager) and d.isVisible()
    assert d.tabs.currentWidget() is d.tokens
    assert [r[0] for r in rows(d.tokens)] == ["deck", "relay"]
    # Asking again raises the same window.
    assert window.show_tokens() is d


def _files_under(*dirs: str | Path) -> list[Path]:
    out = []
    for d in dirs:
        p = Path(d)
        if p.is_dir():
            out += [f for f in p.rglob("*") if f.is_file()]
    return out


def test_the_secret_never_reaches_a_log_or_the_settings(qtbot, tmp_path, caplog, engine):
    """Make a token through the whole booth window with every log at DEBUG, close it all
    (which saves the window's settings), then look for the secret everywhere it could land."""
    caplog.set_level(logging.DEBUG)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "user"))
    settings = QSettings(str(tmp_path / "booth.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.engine = engine
    panel = window.show_tokens().tokens

    d = panel.ask_make()
    d.id_field.setText("leak-check")
    d.boxes["live:control"].setChecked(True)
    d.make.click()
    secret = panel.secret_dialog
    assert secret.field.text() == SECRET
    secret.accept()
    qtbot.waitUntil(lambda: panel.secret_dialog is None)

    window.close()
    settings.sync()

    assert SECRET not in caplog.text
    for key in settings.allKeys():
        assert SECRET not in str(settings.value(key))
    places = [
        tmp_path,
        QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation),
        QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation),
    ]
    for f in _files_under(*places):
        assert SECRET.encode() not in f.read_bytes(), f
    # And no widget still shows it.
    for w in QApplication.allWidgets():
        if Shiboken.isValid(w) and isinstance(w, (QLineEdit, QLabel)):
            assert SECRET not in w.text()
    assert not any(
        isinstance(w, tk.SecretDialog) and w.isVisible() for w in QApplication.topLevelWidgets()
    )
