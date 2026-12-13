"""The chat panel (booth#29) against a fake engine: the backlog and live lines, emotes,
removals, following the newest line, the provider's state, replying, and that chat text
reaches no log and no setting."""

import json
import logging

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QColor, QImage, QTextDocument

from castwright_booth import engine as engine_mod
from castwright_booth.panels import ChatPanel, make_panel
from castwright_booth.panels.chat import message_text, name_color
from castwright_booth.window import PANELS
from test_panels import HELLO, Rig

EMOTE = "https://static-cdn.example/emoticons/25/1.0"
BROKEN = "https://static-cdn.example/emoticons/404/1.0"

PROVIDERS = {"chat.twitch": "duplexchat", "chat.youtube": "duplexchat", "events.twitch": "engine"}
#: duplexchat's own `chat.send` schema, in short: `platform` is required (#82).
SEND_SCHEMA = {
    "type": "object",
    "required": ["platform", "text"],
    "properties": {
        "text": {"type": "string", "maxLength": 500},
        "platform": {"enum": ["twitch", "youtube", "both"]},
    },
}


def plugins(state="running", reason=None, schema=SEND_SCHEMA):
    return {
        "plugins": [
            {
                "id": "duplexchat",
                "name": "duplexchat",
                "state": state,
                "reason": reason,
                "provides": {
                    "actions": [
                        {"id": "chat.clear", "name": "Clear chat"},
                        {"id": "chat.send", "name": "Send to chat", "params": schema},
                    ]
                },
            }
        ]
    }


def msg(mid, text="hello there", platform="twitch", user="u1", display="Solder_Fumes", **kw):
    m = {
        "id": mid,
        "at": "2026-12-07T20:15:42.120Z",
        "platform": platform,
        "channel": "iammrcupp",
        "user": {"id": user, "display": display, "color": "#1E90FF", "roles": ["vip"]},
        "parts": [{"type": "text", "text": text}],
        "kind": "chat",
        "provider": "duplexchat",
    }
    m.update(kw)
    return m


class FakeFetch:
    """Emote fetches that wait until the test answers them."""

    def __init__(self) -> None:
        self.calls: dict[str, tuple] = {}

    def __call__(self, url, ok, err) -> None:
        self.calls[url] = (ok, err)

    def answer(self, url, data=None) -> None:
        ok, err = self.calls.pop(url)
        if data is None:
            err("404")
        else:
            ok(data)


def png(w=56, h=28) -> bytes:
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ff8800"))
    buf = QByteArray()
    io = QBuffer(buf)
    io.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(io, "PNG")
    return bytes(buf.data())


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def fetch():
    return FakeFetch()


def start(rig, fetch, backlog=(), providers=PROVIDERS, plugin_list=None):
    panel = rig.start(ChatPanel(fetch=fetch), json.loads(json.dumps(HELLO)))
    rig.reply("chat.get", {"messages": [json.loads(json.dumps(m)) for m in backlog]})
    if providers is not None:
        rig.reply("providers.get", providers)
    rig.reply("plugins.list", plugin_list if plugin_list is not None else plugins())
    return panel


def lines(panel):
    doc = panel.view.document()
    if not panel.messages:
        return []
    return [doc.findBlockByNumber(i).text() for i in range(doc.blockCount())]


def say(rig, m):
    rig.send({"event": "chat.message", "data": json.loads(json.dumps(m))})


# ---- the backlog and live lines ----


def test_it_asks_for_the_backlog_and_shows_it_then_live_lines(rig, fetch):
    panel = start(rig, fetch, [msg("1", "first"), msg("2", "second", platform="youtube")])
    assert rig.calls("chat.get")[-1]["params"] == {"limit": engine_mod.CHAT_BACKLOG}
    assert [message_text(m) for m in panel.messages] == ["first", "second"]
    got = lines(panel)
    assert len(got) == 2
    assert got[0].endswith("Solder_Fumes: first")
    assert "TW" in got[0] and "VIP" in got[0]
    assert "YT" in got[1]
    say(rig, msg("3", "third"))
    assert lines(panel)[-1].endswith("Solder_Fumes: third")
    assert panel.view.isVisible() and not panel.empty.isVisible()


def test_an_empty_chat_and_an_engine_without_one_say_so(rig, fetch):
    panel = start(rig, fetch)
    assert panel.empty.isVisible() and panel.empty.text() == "No chat yet."
    assert not panel.view.isVisible()
    # An engine without a chat stream answers chat.get with an error.
    rig.restart(json.loads(json.dumps(HELLO)))
    rig.reply("chat.get", error="unknown method", code=404)
    assert rig.engine.state["chat"] is None
    assert panel.empty.text() == "This engine has no chat stream."


def test_a_reconnect_replaces_the_lines_with_the_new_backlog(rig, fetch):
    panel = start(rig, fetch, [msg("1", "old")])
    rig.restart(json.loads(json.dumps(HELLO)))
    rig.reply("chat.get", {"messages": [msg("9", "new")]})
    assert [m["id"] for m in panel.messages] == ["9"]
    assert len(lines(panel)) == 1


def test_the_kept_lines_are_capped(rig, fetch, monkeypatch):
    monkeypatch.setattr(engine_mod, "CHAT_KEEP", 5)
    panel = start(rig, fetch, [msg(str(i), f"m{i}") for i in range(3)])
    for i in range(3, 9):
        say(rig, msg(str(i), f"m{i}", kind="highlight" if i == 4 else "chat"))
    assert [m["id"] for m in panel.messages] == ["4", "5", "6", "7", "8"]
    assert [m["id"] for m in rig.engine.state["chat"]["messages"]] == ["4", "5", "6", "7", "8"]
    got = lines(panel)
    assert len(got) == 5 and got[0].endswith("m4") and got[-1].endswith("m8")
    # The first line kept its own (highlight) look after the ones before it went.
    first = panel.view.document().findBlockByNumber(0).blockFormat()
    assert first.background().style() != Qt.BrushStyle.NoBrush
    second = panel.view.document().findBlockByNumber(1).blockFormat()
    assert second.background().style() == Qt.BrushStyle.NoBrush


def test_highlights_and_system_lines_are_drawn_apart(rig, fetch):
    panel = start(
        rig,
        fetch,
        [
            msg("1", "a raid!", kind="system"),
            msg("2", "pinned", kind="highlight"),
            msg("3", "plain"),
        ],
    )
    doc = panel.view.document()
    system, highlight, plain = (doc.findBlockByNumber(i) for i in range(3))
    assert "Solder_Fumes" not in system.text()  # a system line is just its text
    it = system.begin()
    fonts = []
    while not it.atEnd():
        fonts.append(it.fragment().charFormat().fontItalic())
        it += 1
    assert fonts[-1] is True
    assert highlight.blockFormat().background().style() != Qt.BrushStyle.NoBrush
    assert plain.blockFormat().background().style() == Qt.BrushStyle.NoBrush


def test_names_are_readable_on_the_theme():
    dark_navy = name_color({"id": "x", "color": "#000080"}, dark=True)
    assert dark_navy.lightnessF() > 0.5
    pale = name_color({"id": "x", "color": "#FFFF99"}, dark=False)
    assert pale.lightnessF() < 0.5
    # No colour: one picked by user id, the same every time.
    assert name_color({"id": "abc"}, True) == name_color({"id": "abc"}, True)


# ---- emotes ----


def emote_msg(mid, url, alt="Kappa"):
    return msg(
        mid,
        parts=[
            {"type": "text", "text": "look "},
            {"type": "emote", "url": url, "alt": alt},
        ],
    )


def images_in(panel, row):
    block = panel.view.document().findBlockByNumber(row)
    it = block.begin()
    out = []
    while not it.atEnd():
        f = it.fragment().charFormat()
        if f.isImageFormat():
            out.append(f.toImageFormat().name())
        it += 1
    return out


def test_emotes_are_fetched_once_and_drawn_a_line_high(rig, fetch):
    panel = start(rig, fetch, [emote_msg("1", EMOTE)])
    panel.view.viewport().repaint()  # layout asks for the image
    assert images_in(panel, 0) == [EMOTE]
    assert list(fetch.calls) == [EMOTE]
    fetch.answer(EMOTE, png())
    doc = panel.view.document()
    got = doc.resource(QTextDocument.ResourceType.ImageResource.value, EMOTE)
    assert isinstance(got, QImage) and got.width() == 56
    say(rig, emote_msg("2", EMOTE))
    panel.view.viewport().repaint()
    assert fetch.calls == {}  # cached
    block = doc.findBlockByNumber(1)
    it = block.begin()
    while not it.atEnd():
        f = it.fragment().charFormat()
        if f.isImageFormat():
            assert f.toImageFormat().height() == panel.view.line_height()
        it += 1
    panel.grab()


def test_an_emote_that_fails_shows_its_alt_text(rig, fetch, qtbot):
    panel = start(rig, fetch, [emote_msg("1", BROKEN, alt="NotLikeThis")])
    panel.view.viewport().repaint()
    fetch.answer(BROKEN)
    qtbot.waitUntil(lambda: images_in(panel, 0) == [], timeout=1000)
    assert lines(panel)[0].endswith("look NotLikeThis")
    # It isn't asked for again.
    say(rig, emote_msg("2", BROKEN, alt="NotLikeThis"))
    panel.view.viewport().repaint()
    assert fetch.calls == {}
    assert lines(panel)[1].endswith("look NotLikeThis")


def test_only_https_emotes_are_fetched(rig, fetch):
    panel = start(rig, fetch, [emote_msg("1", "http://plain.example/e.png", alt="Plain")])
    panel.view.viewport().repaint()
    assert fetch.calls == {}
    assert lines(panel)[0].endswith("look Plain")


def test_bad_image_bytes_count_as_a_failure(rig, fetch, qtbot):
    panel = start(rig, fetch, [emote_msg("1", EMOTE, alt="Kappa")])
    panel.view.viewport().repaint()
    fetch.answer(EMOTE, b"not an image")
    qtbot.waitUntil(lambda: lines(panel)[0].endswith("look Kappa"), timeout=1000)


# ---- removals ----


def test_deletes_and_clears_apply_live(rig, fetch):
    panel = start(
        rig,
        fetch,
        [
            msg("1", "spam", user="bad"),
            msg("2", "ok"),
            msg("3", "more spam", user="bad"),
            msg("4", "yt", platform="youtube", user="bad"),
            msg("5", "bye"),
        ],
    )
    rig.send({"event": "chat.delete", "data": {"platform": "twitch", "id": "2"}})
    assert [m["id"] for m in panel.messages] == ["1", "3", "4", "5"]
    rig.send({"event": "chat.delete-user", "data": {"platform": "twitch", "user": {"id": "bad"}}})
    # The same user id on YouTube is someone else.
    assert [m["id"] for m in panel.messages] == ["4", "5"]
    assert len(lines(panel)) == 2
    rig.send({"event": "chat.clear", "data": {"platform": "youtube"}})
    assert [m["id"] for m in panel.messages] == ["5"]
    rig.send({"event": "chat.clear", "data": {}})
    assert panel.messages == []
    assert panel.empty.isVisible() and panel.empty.text() == "No chat yet."


def test_a_delete_for_a_line_not_here_changes_nothing(rig, fetch):
    panel = start(rig, fetch, [msg("1")])
    seen = []
    rig.engine.chat.connect(lambda kind, _d: seen.append(kind))
    rig.send({"event": "chat.delete", "data": {"platform": "twitch", "id": "nope"}})
    assert seen == [] and len(panel.messages) == 1


# ---- scrolling ----


def many(n, start=0):
    return [msg(str(i), f"line {i} " + "words " * 8) for i in range(start, start + n)]


def test_it_follows_new_lines_until_you_scroll_up(rig, fetch):
    panel = start(rig, fetch, many(60))
    bar = panel.view.verticalScrollBar()
    assert bar.maximum() > 0
    assert bar.value() == bar.maximum() and panel.pinned
    say(rig, msg("x1", "newest"))
    assert bar.value() == bar.maximum()
    assert not panel.view.jump.isVisible()

    bar.setValue(0)
    assert not panel.pinned
    say(rig, msg("x2", "while you read"))
    assert bar.value() == 0
    assert panel.view.jump.isVisible()

    panel.view.jump.click()
    assert panel.pinned and bar.value() == bar.maximum()
    assert not panel.view.jump.isVisible()


def test_scrolling_back_down_follows_again(rig, fetch):
    panel = start(rig, fetch, many(60))
    bar = panel.view.verticalScrollBar()
    bar.setValue(10)
    say(rig, msg("x", "new"))
    assert panel.view.jump.isVisible()
    bar.setValue(bar.maximum())
    assert panel.pinned and not panel.view.jump.isVisible()
    say(rig, msg("y", "newer"))
    assert bar.value() == bar.maximum()


def test_a_removal_keeps_your_place(rig, fetch):
    panel = start(rig, fetch, many(60))
    bar = panel.view.verticalScrollBar()
    bar.setValue(40)
    rig.send({"event": "chat.delete", "data": {"platform": "twitch", "id": "59"}})
    assert not panel.pinned and bar.value() == 40


def test_lines_dropped_for_the_cap_dont_move_what_youre_reading(rig, fetch, monkeypatch):
    monkeypatch.setattr(engine_mod, "CHAT_KEEP", 60)
    panel = start(rig, fetch, many(60))
    bar = panel.view.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    top = panel.view.cursorForPosition(panel.view.viewport().rect().topLeft()).block().text()
    say(rig, msg("x", "one more " + "words " * 8))
    now = panel.view.cursorForPosition(panel.view.viewport().rect().topLeft()).block().text()
    assert now == top


# ---- the provider ----


def test_no_chat_provider_says_so(rig, fetch):
    off = {"chat.twitch": "off", "chat.youtube": "off"}
    panel = start(rig, fetch, providers=off)
    assert panel.notice.isVisible()
    assert "No chat provider" in panel.notice.text()
    assert not panel.reply.isVisible()


def test_a_provider_thats_down_says_why_and_comes_back(rig, fetch):
    panel = start(rig, fetch, [msg("1")])
    assert not panel.notice.isVisible()
    rig.send(
        {
            "event": "plugin.state",
            "data": {"id": "duplexchat", "state": "backoff", "reason": "exited with status 2"},
        }
    )
    assert panel.notice.isVisible()
    assert panel.notice.text() == "duplexchat is backoff: exited with status 2. Chat is paused."
    assert not panel.reply.isVisible()
    # The backlog stays readable.
    assert panel.view.isVisible()
    rig.send({"event": "plugin.state", "data": {"id": "duplexchat", "state": "running"}})
    rig.reply("plugins.list", plugins())
    assert not panel.notice.isVisible() and panel.reply.isVisible()


def test_a_provider_that_isnt_installed_says_so(rig, fetch):
    panel = start(rig, fetch, plugin_list={"plugins": []})
    assert panel.notice.text() == "The chat provider duplexchat isn't installed."


def test_providers_follow_the_providers_event(rig, fetch):
    panel = start(rig, fetch)
    rig.send({"event": "providers", "data": {"chat.twitch": "off", "chat.youtube": "off"}})
    assert "No chat provider" in panel.notice.text()


def test_an_engine_without_providers_or_plugins_says_nothing(rig, fetch):
    panel = rig.start(ChatPanel(fetch=fetch), json.loads(json.dumps(HELLO)))
    rig.reply("chat.get", {"messages": []})
    rig.reply("providers.get", error="unknown method", code=404)
    rig.reply("plugins.list", error="unknown method", code=404)
    assert not panel.notice.isVisible()
    assert not panel.reply.isVisible()


# ---- replying ----


def test_a_reply_goes_through_the_providers_chat_send(rig, fetch):
    panel = start(rig, fetch, [msg("1", platform="youtube")])
    assert panel.reply.isVisible()
    assert [panel.target.itemText(i) for i in range(panel.target.count())] == [
        "Both",
        "Twitch",
        "YouTube",
    ]
    assert panel.input.placeholderText() == "Reply to Twitch and YouTube through duplexchat"
    panel.input.setText("BRB, swapping the board")
    panel.send_button.click()
    call = rig.calls("plugins.invoke")[-1]
    assert call["params"] == {
        "plugin": "duplexchat",
        "action": "chat.send",
        "params": {"text": "BRB, swapping the board", "platform": "both"},
    }
    assert not panel.send_button.isEnabled()
    rig.reply("plugins.invoke", {"result": {"sent": 2}})
    assert panel.result.text() == "Sent."
    assert panel.input.text() == ""  # no local echo: nothing added to the lines
    assert len(panel.messages) == 1


def test_both_without_a_both_value_sends_once_per_platform(rig, fetch):
    schema = json.loads(json.dumps(SEND_SCHEMA))
    schema["properties"]["platform"]["enum"] = ["twitch", "youtube"]
    panel = start(rig, fetch, plugin_list=plugins(schema=schema))
    assert panel.target.currentData() == "both"
    panel.input.setText("hi all")
    panel.send()
    sent = [c["params"]["params"] for c in rig.calls("plugins.invoke")]
    assert sent == [
        {"text": "hi all", "platform": "twitch"},
        {"text": "hi all", "platform": "youtube"},
    ]
    for c in rig.calls("plugins.invoke"):
        rig.send({"id": c["id"], "result": {"result": {"sent": 1}}})
    assert panel.result.text() == "Sent."


def test_a_provider_of_one_platform_gets_that_platform(rig, fetch):
    providers = dict(PROVIDERS, **{"chat.youtube": "off"})
    panel = start(rig, fetch, providers=providers)
    assert not panel.target.isVisible()
    panel.input.setText("hi twitch")
    panel.send()
    assert rig.calls("plugins.invoke")[-1]["params"]["params"] == {
        "text": "hi twitch",
        "platform": "twitch",
    }


def test_clicking_a_line_aims_the_reply_at_its_platform(rig, fetch):
    panel = start(rig, fetch, [msg("1", platform="youtube")])
    panel.view.line_clicked.emit(0)
    assert panel.target.currentData() == "youtube"
    assert panel.input.placeholderText() == "Reply to YouTube through duplexchat"
    panel.input.setText("hi YT")
    panel.send()
    assert rig.calls("plugins.invoke")[-1]["params"]["params"] == {
        "text": "hi YT",
        "platform": "youtube",
    }


def test_a_refused_reply_says_why_and_keeps_the_text(rig, fetch):
    panel = start(rig, fetch)
    panel.input.setText("hello")
    panel.send()
    rig.reply("plugins.invoke", error="YouTube refused the message", code=502)
    assert panel.result.text() == "Not sent: YouTube refused the message"
    assert panel.input.text() == "hello"
    assert panel.send_button.isEnabled()
    panel.send()
    rig.reply("plugins.invoke", error="not running", code=503)
    assert panel.result.text() == "Not sent: the provider isn't running"


def test_without_a_platform_param_theres_one_reply_target(rig, fetch):
    schema = {"type": "object", "properties": {"text": {"type": "string"}}}
    panel = start(rig, fetch, plugin_list=plugins(schema=schema))
    assert panel.reply.isVisible() and not panel.target.isVisible()
    panel.input.setText("hi")
    panel.send()
    assert rig.calls("plugins.invoke")[-1]["params"]["params"] == {"text": "hi"}


# ---- privacy ----


SECRET = "zxq-chat-words-that-must-not-leak"


def test_chat_text_reaches_no_log_and_no_setting(rig, fetch, caplog, settings, qtbot):
    caplog.set_level(logging.DEBUG)
    panel = start(rig, fetch, [msg("1", SECRET, display=SECRET + "-name")])
    say(rig, emote_msg("2", BROKEN, alt=SECRET + "-alt"))
    panel.view.viewport().repaint()
    fetch.answer(BROKEN)
    rig.send({"event": "chat.delete", "data": {"platform": "twitch", "id": "1"}})
    rig.send({"event": "chat.message", "data": {"id": 5, "text": SECRET}})  # malformed
    panel.input.setText(SECRET + "-reply")
    panel.send()
    rig.reply("plugins.invoke", error=SECRET + "-refused", code=502)
    rig.send({"event": "chat.clear", "data": {}})
    qtbot.wait(50)
    assert SECRET not in caplog.text
    for key in settings.allKeys():
        assert SECRET not in str(settings.value(key))


def test_the_window_has_a_chat_dock(qtbot, settings):
    from castwright_booth.window import MainWindow

    assert "chat" in [p.id for p in PANELS]
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    assert isinstance(w.docks["chat"].widget(), ChatPanel)
    assert isinstance(make_panel("chat", settings), ChatPanel)


# ---- clearing (booth#100) ----


def test_clear_asks_then_clears_through_the_providers_chat_clear(rig, fetch):
    panel = start(rig, fetch, [msg("1"), msg("2", platform="youtube")])
    assert panel.clear_button.isVisible()
    asked = []
    panel.confirm = lambda title, text: asked.append(text) or True
    panel.clear_button.click()
    assert asked and "overlay" in asked[0] and "Nothing is deleted" in asked[0]
    call = rig.calls("plugins.invoke")[-1]
    assert call["params"] == {"plugin": "duplexchat", "action": "chat.clear", "params": {}}
    assert not panel.clear_button.isEnabled()
    rig.reply("plugins.invoke", {"result": {"cleared": True}})
    assert panel.result.text() == "Cleared."
    assert panel.clear_button.isEnabled()
    # The lines go when the engine relays the provider's clear, not before.
    assert len(panel.messages) == 2
    rig.send({"event": "chat.clear", "data": {}})
    assert panel.messages == []


def test_saying_no_clears_nothing(rig, fetch):
    panel = start(rig, fetch, [msg("1")])
    panel.confirm = lambda *_a: False
    panel.clear_button.click()
    assert rig.calls("plugins.invoke") == []
    assert len(panel.messages) == 1


def test_a_refused_clear_says_why(rig, fetch):
    panel = start(rig, fetch)
    panel.confirm = lambda *_a: True
    panel.clear()
    rig.reply("plugins.invoke", error="not running", code=503)
    assert panel.result.text() == "Not cleared: the provider isn't running"
    assert panel.clear_button.isEnabled()


def test_no_clear_without_a_provider_that_offers_it(rig, fetch):
    listed = plugins()
    listed["plugins"][0]["provides"]["actions"] = [
        a for a in listed["plugins"][0]["provides"]["actions"] if a["id"] != "chat.clear"
    ]
    panel = start(rig, fetch, plugin_list=listed)
    assert not panel.clear_button.isVisible()
    assert panel.send_button.isVisible()
    down = start(rig, fetch, plugin_list=plugins(state="crashed", reason="exit 1"))
    assert not down.clear_button.isVisible()


def test_a_provider_of_one_platform_clears_just_that_platform(rig, fetch):
    listed = plugins()
    listed["plugins"][0]["provides"]["actions"][0]["params"] = {
        "type": "object",
        "properties": {"platform": {"enum": ["twitch", "youtube"]}},
    }
    providers = dict(PROVIDERS, **{"chat.youtube": "off"})
    panel = start(rig, fetch, providers=providers, plugin_list=listed)
    panel.confirm = lambda *_a: True
    panel.clear()
    assert rig.calls("plugins.invoke")[-1]["params"]["params"] == {"platform": "twitch"}
