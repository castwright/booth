"""The hit list (desk#26) and the engine's stream-event state, against a fake engine."""

import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyleOptionViewItem

from castwright_desk.panels import HitListPanel, make_panel
from castwright_desk.panels.format import money, tier, what, who
from castwright_desk.panels.hitlist import EVENT_ROLE, RowDelegate, at_local
from castwright_desk.window import MainWindow
from test_panels import HELLO, Rig

AT = "2026-12-06T20:15:00Z"


def ev(id, kind, platform="twitch", name="viewer", **kw):
    e = {"id": id, "at": AT, "platform": platform, "kind": kind, "user": {"display": name}}
    e.update(kw)
    return e


EVENTS = [
    ev(1, "follow", name="ada"),
    ev(2, "gift", name="grace", amount={"count": 10, "tier": "1000"}),
    ev(
        3,
        "super_chat",
        "youtube",
        "linus",
        amount={"micros": 5_000_000, "currency": "USD"},
        message="love the\nstream",
    ),
    ev(4, "cheer", name="ken", amount={"bits": 500}, ack=True),
]


def hello(session=7, events=EVENTS, **kw):
    h = json.loads(json.dumps(HELLO))
    h["stream_events"] = {
        "session": session,
        "totals": {"counts": {}, "bits": 0, "money": {}, "usd_cents": 0, "gifts": 0, "raids": []},
        "leaderboard": [],
        "all_time": [],
        "events": json.loads(json.dumps(events)),
        **kw,
    }
    return h


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def panel(rig, settings):
    return rig.start(HitListPanel(settings), hello())


def names(panel):
    return [
        panel.list.item(i).data(EVENT_ROLE)["user"]["display"] for i in range(panel.list.count())
    ]


def click(panel, row):
    panel.list.itemClicked.emit(panel.list.item(row))


# ---- what a row says ----


def test_rows_say_who_did_what():
    assert what(ev(1, "follow")) == "followed"
    assert what(ev(1, "gift", amount={"count": 10, "tier": "1000"})) == "gifted 10 (Tier 1)"
    assert what(ev(1, "member_gift", amount={"count": 1})) == "gifted 1 membership"
    assert what(ev(1, "cheer", amount={"bits": 1500})) == "1,500 bits"
    assert what(ev(1, "raid", amount={"viewers": 42})) == "raided with 42"
    assert what(ev(1, "member", amount={"count": 1, "tier": "Gold"})) == "became a member (Gold)"
    sc = ev(1, "super_chat", amount={"micros": 5_000_000, "currency": "usd"})
    assert what(sc) == "Super Chat $5.00"
    assert money(500_000_000, "JPY") == "¥500"
    assert money(12_500_000, "BRL") == "12.50 BRL"
    assert tier("2000") == "Tier 2"
    assert who({"user": {"display": "", "login": "kenny"}}) == "kenny"
    assert who({"user": {"display": "x", "anonymous": True}}) == "Anonymous"
    assert at_local("not a time") == ""
    assert ":" in at_local(AT)


# ---- the list ----


def test_hello_fills_the_list_newest_first(panel):
    assert names(panel) == ["ken", "linus", "grace", "ada"]
    assert panel.count.text() == "3 to thank"
    assert panel.list.item(1).toolTip() == "linus Super Chat $5.00\n\nlove the\nstream"
    assert "not thanked yet" in panel.list.item(1).data(Qt.ItemDataRole.AccessibleTextRole)
    assert panel.test.isEnabled()


def test_a_message_gets_a_second_line(panel):
    d = panel.list.itemDelegate()
    assert isinstance(d, RowDelegate)
    opt = QStyleOptionViewItem()
    opt.font = panel.list.font()
    with_msg = d.sizeHint(opt, panel.list.model().index(1, 0)).height()
    without = d.sizeHint(opt, panel.list.model().index(0, 0)).height()
    assert with_msg > without
    # It paints without falling over.
    panel.list.grab()


def test_new_events_go_on_top_once(rig, panel):
    rig.send({"event": "stream.event", "data": ev(5, "raid", name="mia", amount={"viewers": 9})})
    rig.send({"event": "stream.event", "data": ev(5, "raid", name="mia", amount={"viewers": 9})})
    assert names(panel)[:2] == ["mia", "ken"]
    assert len(names(panel)) == 5
    assert panel.count.text() == "4 to thank"


def test_a_click_ticks_it_off_through_the_engine(rig, panel):
    click(panel, 2)  # grace
    assert rig.calls("stream-events.ack")[-1]["params"] == {"id": 2, "ack": True}
    assert panel.list.item(2).data(EVENT_ROLE)["ack"] is True
    assert panel.count.text() == "2 to thank"
    rig.reply("stream-events.ack", {"id": 2, "ack": True})
    # And again puts it back.
    click(panel, 2)
    assert rig.calls("stream-events.ack")[-1]["params"] == {"id": 2, "ack": False}


def test_space_ticks_the_current_row(rig, panel, qtbot):
    panel.list.setCurrentRow(0)  # ken, already ticked
    qtbot.keyClick(panel.list, Qt.Key.Key_Space)
    assert rig.calls("stream-events.ack")[-1]["params"] == {"id": 4, "ack": False}
    # The same row stays current after the redraw.
    assert panel.list.currentRow() == 0


def test_a_refused_tick_goes_back(rig, panel):
    click(panel, 3)  # ada
    rig.reply("stream-events.ack", error="the disk is full")
    assert not panel.list.item(3).data(EVENT_ROLE).get("ack")
    assert panel.error.isVisibleTo(panel)
    assert "the disk is full" in panel.error.text()


def test_an_off_air_test_event_keeps_its_tick_here(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(session=None, events=[]))
    rig.send({"event": "stream.event", "data": ev(9, "follow", name="Test viewer", test=True)})
    click(panel, 0)
    rig.reply("stream-events.ack", error="no event 9 in this stream")
    assert panel.list.item(0).data(EVENT_ROLE)["ack"] is True
    assert not panel.error.isVisibleTo(panel)


def test_ticks_from_elsewhere_show(rig, panel):
    rig.send({"event": "stream.ack", "data": {"id": 1, "ack": True}})
    assert panel.list.item(3).data(EVENT_ROLE)["ack"] is True
    assert panel.count.text() == "2 to thank"


def test_filters_narrow_it_and_are_remembered(rig, panel, settings):
    panel.kind.setCurrentIndex(panel.kind.findData("gifts"))
    assert names(panel) == ["grace"]
    panel.kind.setCurrentIndex(0)
    panel.platform.setCurrentIndex(panel.platform.findData("youtube"))
    assert names(panel) == ["linus"]
    panel.platform.setCurrentIndex(0)
    panel.unticked.setChecked(True)
    assert names(panel) == ["linus", "grace", "ada"]
    panel.kind.setCurrentIndex(panel.kind.findData("raids"))
    assert panel.empty.isVisibleTo(panel)
    assert panel.empty.text() == "Nothing matches these filters."
    again = HitListPanel(settings)
    rig.qtbot.addWidget(again)
    assert again.kind.currentData() == "raids"
    assert again.unticked.isChecked()


def test_the_test_menu_asks_the_engine(rig, panel):
    menu = panel.test.menu()
    menu.actions()[2].trigger()  # Twitch gifted subs
    assert rig.calls("stream-events.test")[-1]["params"] == {"kind": "gift", "platform": "twitch"}
    rig.reply("stream-events.test", error="bad kind")
    assert "bad kind" in panel.error.text()


def test_empty_off_air(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(session=None, events=[]))
    assert panel.empty.isVisibleTo(panel)
    assert not panel.count.isVisibleTo(panel)
    assert "Nothing yet" in panel.empty.text()


# ---- reconnects and new streams ----


def test_a_reconnect_fills_the_gap(rig, panel):
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: rig.engine.phase == "reconnecting", timeout=1000)
    # The engine's hello has only its last few; one ticked elsewhere meanwhile.
    rig.restart(hello(events=[dict(EVENTS[3]), ev(6, "sub", name="sam")]))
    assert rig.calls("stream-events.get")[-1]["params"] == {"since": 4, "limit": 1000}
    assert names(panel) == ["sam", "ken", "linus", "grace", "ada"]
    rig.reply(
        "stream-events.get",
        {"session": 7, "events": [ev(5, "follow", name="zoe"), ev(6, "sub", name="sam")]},
    )
    assert names(panel) == ["sam", "zoe", "ken", "linus", "grace", "ada"]


def test_a_new_engine_stream_starts_a_new_list(rig, panel):
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: rig.engine.phase == "reconnecting", timeout=1000)
    rig.restart(hello(session=99, events=[ev(1, "follow", name="new")]))
    assert names(panel) == ["new"]
    assert not rig.calls("stream-events.get")


def test_going_live_starts_a_new_list_and_ending_keeps_it(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(session=None, events=[]))
    rig.send({"event": "stream.event", "data": ev(1, "follow", name="Test viewer", test=True)})
    rig.send({"event": "stream.totals", "data": {"session": 50, "totals": {}}})
    assert names(panel) == []
    assert rig.calls("stream-events.get")[-1]["params"] == {"limit": 1000}
    rig.send({"event": "stream.event", "data": ev(2, "sub", name="early")})
    rig.reply("stream-events.get", {"session": 50, "events": [ev(2, "sub", name="early")]})
    assert names(panel) == ["early"]
    # The stream ends: the list stays, to finish thanking people.
    rig.send({"event": "stream.totals", "data": {"session": None, "totals": None}})
    assert names(panel) == ["early"]


def test_the_window_has_a_hit_list(qtbot, settings):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    assert isinstance(w.panels["hitlist"], HitListPanel)
    assert w.docks["hitlist"].windowTitle() == "Hit list"
    assert make_panel("hitlist", settings) is not None


def test_clicks_land_on_rows(panel):
    # A real click, not just the signal: the row under it is the one ticked.
    rect = panel.list.visualItemRect(panel.list.item(3))
    seen = []
    panel.list.tick = seen.append
    QTest.mouseClick(panel.list.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert [e["id"] for e in seen] == [1]
