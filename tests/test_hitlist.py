"""The hit list (booth#26) and the engine's stream-event state, against a fake engine."""

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyleOptionViewItem

from castwright_booth.panels import HitListPanel, make_panel
from castwright_booth.panels.format import hype_progress, money, tier, what, who
from castwright_booth.panels.hitlist import EVENT_ROLE, MESSAGE_REMOVED, RowDelegate, at_local
from castwright_booth.window import MainWindow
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
    """A real click on the row's tick box."""
    rect = panel.list.visualItemRect(panel.list.item(row))
    pos = QPoint(rect.left() + RowDelegate.PAD + RowDelegate.TICK // 2, rect.center().y())
    QTest.mouseClick(panel.list.viewport(), Qt.MouseButton.LeftButton, pos=pos)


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
    assert rig.calls("stream-events.get")[-1]["params"] == {"limit": 1000}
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
    # A real click on the tick box: the row under it is the one ticked.
    seen = []
    panel.list.tick = seen.append
    click(panel, 3)
    assert [e["id"] for e in seen] == [1]


def test_a_click_off_the_tick_box_only_selects(rig, panel):
    # Selecting a row to read or replay it mustn't tick it (booth#127).
    rect = panel.list.visualItemRect(panel.list.item(2))
    QTest.mouseClick(panel.list.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert panel.list.currentRow() == 2
    assert not rig.calls("stream-events.ack")
    assert not panel.list.item(2).data(EVENT_ROLE).get("ack")


# ---- moderators' removals (booth#40) ----

FRAMES = json.loads((Path(__file__).parent / "frames" / "stream_removed.json").read_text())


def recorded(rig, settings):
    return rig.start(HitListPanel(settings), hello(events=FRAMES["events"]))


def test_a_removed_user_leaves_the_list(rig, settings):
    panel = recorded(rig, settings)
    assert names(panel) == ["Pat", "Troll"]
    rig.send(FRAMES["frames"][0])
    assert names(panel) == ["Pat"]
    assert [e["id"] for e in rig.engine.state["stream"]["events"]] == [2]
    assert panel.count.text() == "1 to thank"


def test_a_deleted_message_leaves_the_row(rig, settings):
    panel = recorded(rig, settings)
    for frame in FRAMES["frames"]:
        rig.send(frame)
    row = panel.list.item(0).data(EVENT_ROLE)
    assert row["id"] == 2
    assert "message" not in row
    assert row["message_removed"] is True
    assert panel.list.item(0).toolTip() == f"Pat gifted 2\n\n{MESSAGE_REMOVED}"
    # It still says so on a second line, and paints.
    opt = QStyleOptionViewItem()
    opt.font = panel.list.font()
    d = panel.list.itemDelegate()
    plain = dict(row, message_removed=False)
    item = panel.list.item(0)
    tall = d.sizeHint(opt, panel.list.model().index(0, 0)).height()
    item.setData(EVENT_ROLE, plain)
    assert d.sizeHint(opt, panel.list.model().index(0, 0)).height() < tall
    item.setData(EVENT_ROLE, row)
    panel.list.grab()


def test_a_fresh_read_matches_the_removal(rig, settings):
    # A reconnect gets the engine's own view: the same rows, the same flags.
    panel = recorded(rig, settings)
    for frame in FRAMES["frames"]:
        rig.send(frame)
    live = [dict(e) for e in rig.engine.state["stream"]["events"]]
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: rig.engine.phase == "reconnecting", timeout=1000)
    rig.restart(hello(events=FRAMES["fresh_read"]["events"]))
    assert rig.engine.state["stream"]["events"] == live
    assert names(panel) == ["Pat"]


def test_a_removal_missed_while_away_goes_on_reconnect(rig, panel):
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: rig.engine.phase == "reconnecting", timeout=1000)
    # Meanwhile grace was banned and linus's message deleted. The hello has the newest two.
    linus = {k: v for k, v in EVENTS[2].items() if k != "message"}
    rig.restart(hello(events=[dict(linus, message_removed=True), EVENTS[3]]))
    assert names(panel) == ["ken", "linus", "grace", "ada"]
    assert panel.list.item(1).data(EVENT_ROLE).get("message") is None
    # The fresh read covers the rest.
    rig.reply("stream-events.get", {"session": 7, "events": [EVENTS[0], linus, EVENTS[3]]})
    assert names(panel) == ["ken", "linus", "ada"]


def test_a_removal_that_misses_redraws_nothing(rig, panel):
    seen = []
    rig.engine.changed.connect(seen.append)
    rig.send({"event": "stream.removed", "data": {"hidden": [404], "messages": [405]}})
    rig.send({"event": "stream.removed", "data": "nonsense"})
    assert seen == []
    assert len(names(panel)) == 4


# ---- hype trains (booth#44) ----


def train(id, level, total, goal=None, ended=False, platform="twitch", **kw):
    amount = {"level": level, "total": total}
    if goal is not None:
        amount["goal"] = goal
    if ended:
        amount["ended"] = True
    return {
        "id": id,
        "at": AT,
        "platform": platform,
        "kind": "hype_train",
        "user": {},
        "amount": amount,
        **kw,
    }


def row_text(panel, row):
    return panel.list.item(row).data(Qt.ItemDataRole.AccessibleTextRole)


def test_a_hype_train_says_its_level():
    assert who(train(1, 3, 1200, 1800)) == "Hype train"
    assert what(train(1, 3, 1200, 1800)) == "level 3"
    assert what(train(1, 4, 2000, ended=True)) == "ended at level 4"
    assert hype_progress(train(1, 3, 1200, 1800)) == "1,200 of 1,800 points for level 4"
    assert hype_progress(train(1, 4, 2000, ended=True)) == "2,000 points in all"
    # An older payload, with no detail.
    bare = {"kind": "hype_train", "user": {}}
    assert f"{who(bare)} {what(bare)}" == "Hype train started"
    assert hype_progress(bare) == ""


def test_a_hype_train_begins_and_ends_on_one_row(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(events=[ev(1, "follow", name="ada")]))
    rig.send({"event": "stream.event", "data": train(2, 3, 1200, 1800)})
    assert row_text(panel, 0) == "Hype train level 3, not thanked yet"
    assert panel.list.item(0).toolTip() == "Hype train level 3\n1,200 of 1,800 points for level 4"
    rig.send({"event": "stream.event", "data": ev(3, "sub", name="sam")})
    rig.send({"event": "stream.event", "data": train(4, 4, 2000, ended=True)})
    # The end updates the start's row, where it was; no second row.
    assert names_or_kinds(panel) == ["sam", "hype_train", "ada"]
    assert row_text(panel, 1) == "Hype train ended at level 4, not thanked yet"
    assert panel.list.item(1).toolTip() == "Hype train ended at level 4\n2,000 points in all"
    assert panel.count.text() == "3 to thank"
    # Ticking it ticks both events, so other booths agree.
    click(panel, 1)
    acks = [c["params"] for c in rig.calls("stream-events.ack")]
    assert acks == [{"id": 2, "ack": True}, {"id": 4, "ack": True}]
    assert panel.count.text() == "2 to thank"
    panel.kind.setCurrentIndex(panel.kind.findData("other"))
    assert names_or_kinds(panel) == ["hype_train"]
    panel.list.grab()


def test_a_hype_train_end_without_its_start_gets_its_own_row(rig, settings):
    panel = rig.start(
        HitListPanel(settings),
        hello(events=[train(1, 2, 500, 900, platform="youtube"), train(2, 4, 2000, ended=True)]),
    )
    # The start was on another platform (or was before the booth's window): two rows.
    assert [row_text(panel, i) for i in range(2)] == [
        "Hype train ended at level 4, not thanked yet",
        "Hype train level 2, not thanked yet",
    ]
    # A second train starts fresh after the first one ended.
    rig.send({"event": "stream.event", "data": train(3, 1, 100, 300)})
    rig.send({"event": "stream.event", "data": train(4, 2, 600, ended=True)})
    assert row_text(panel, 0) == "Hype train ended at level 2, not thanked yet"
    assert panel.list.count() == 3


def names_or_kinds(panel):
    out = []
    for i in range(panel.list.count()):
        e = panel.list.item(i).data(EVENT_ROLE)
        out.append(e["user"].get("display") or e["kind"])
    return out


# ---- the alert queue (booth#45), from frames a real engine sent ----

ALERTS = json.loads((Path(__file__).parent / "frames" / "alerts.json").read_text())


def alerting(rig, settings, events=None):
    return rig.start(
        HitListPanel(settings), hello(events=events or [], alerts=ALERTS["hello_alerts"])
    )


def test_the_alert_strip_shows_the_queue(rig, settings):
    panel = alerting(rig, settings)
    assert panel.alert_strip.isVisibleTo(panel)
    assert panel.alert_state.text() == "Alerts on · none waiting"
    assert panel.pause.text() == "Pause"
    assert not panel.pause.isChecked()
    assert panel.pause.isEnabled()
    assert not panel.skip.isEnabled()  # nothing on screen
    assert not panel.replay.isEnabled()  # no row picked


def test_an_engine_without_a_queue_has_no_strip(panel):
    assert not panel.alert_strip.isVisibleTo(panel)


def test_paused_alerts_say_so_clearly(rig, settings):
    panel = alerting(rig, settings)
    seen = []
    for frame in ALERTS["frames"]:
        rig.send(frame)
        seen.append(panel.alert_state.text())
    assert seen[:5] == [
        "Alerts paused · none waiting",
        "Alerts paused · none waiting",
        "Alerts paused · 1 waiting",
        "Alerts paused · 1 waiting",
        "Alerts paused · 2 waiting",
    ]
    # Let go: Ada plays, Bo waits; Ada skipped; Ada replayed behind Bo; Bo skipped.
    assert seen[5:] == [
        "On screen: Ada followed · 1 waiting",
        "Alerts on · 1 waiting",
        "On screen: Bo followed · none waiting",
        "On screen: Bo followed · 1 waiting",  # Ada's replay waits behind Bo
        "Alerts on · 1 waiting",
        "On screen: Ada followed (replay) · none waiting",
    ]
    # Paused, the strip turns amber and the button reads Resume.
    rig.send(ALERTS["frames"][0])
    assert panel.pause.isChecked()
    assert panel.pause.text() == "Resume"
    assert "font-weight: bold" in panel.alert_strip.styleSheet()
    panel.grab()
    # Every booth hears the same event, so a pause from the tablet shows here too.
    rig.send({"event": "stream.alerts", "data": {"paused": False, "queued": 0, "current": None}})
    assert panel.pause.text() == "Pause"
    assert "font-weight" not in panel.alert_strip.styleSheet()


def test_pause_and_resume_go_through_the_engine(rig, settings):
    panel = alerting(rig, settings)
    panel.pause.click()
    assert rig.calls("stream-events.alerts")[-1]["params"] == {"pause": True}
    # The engine has the last word: the button waits for it.
    assert not panel.pause.isChecked()
    rig.reply("stream-events.alerts", ALERTS["replies"]["pause"]["result"])
    assert panel.pause.isChecked()
    assert rig.engine.state["alerts"]["paused"] is True
    panel.pause.click()
    assert rig.calls("stream-events.alerts")[-1]["params"] == {"pause": False}
    rig.reply("stream-events.alerts", ALERTS["replies"]["resume"]["result"])
    assert panel.alert_state.text() == "On screen: Ada followed · 1 waiting"
    assert panel.skip.isEnabled()


def test_skip_ends_the_alert_on_screen(rig, settings):
    panel = alerting(rig, settings)
    rig.send(ALERTS["frames"][5])  # Ada on screen
    panel.skip.click()
    assert rig.calls("stream-events.alerts")[-1]["params"] == {"skip": True}
    rig.reply("stream-events.alerts", ALERTS["replies"]["skip"]["result"])
    assert panel.alert_state.text() == "Alerts on · 1 waiting"
    assert not panel.skip.isEnabled()


def ada_and_bo():
    return [f["data"] for f in ALERTS["frames"] if f["event"] == "stream.event"]


def test_replay_plays_a_row_again(rig, settings, qtbot):
    panel = alerting(rig, settings, events=ada_and_bo())
    assert names(panel) == ["Bo", "Ada"]
    panel.list.setCurrentRow(1)
    assert panel.replay.isEnabled()
    panel.replay.click()
    assert rig.calls("stream-events.replay")[-1]["params"] == {"id": 1}
    rig.reply("stream-events.replay", ALERTS["replies"]["replay"]["result"])
    # It never adds a row or a count: the list is as it was.
    assert names(panel) == ["Bo", "Ada"]
    assert panel.count.text() == "2 to thank"
    # R on the current row, and the row's menu, do the same.
    panel.list.setCurrentRow(0)
    qtbot.keyClick(panel.list, Qt.Key.Key_R)
    assert rig.calls("stream-events.replay")[-1]["params"] == {"id": 2}
    menu = panel.list.row_menu(panel.list.item(1))
    replay = next(a for a in menu.actions() if a.objectName() == "hitlist-replay-row")
    assert replay.isEnabled()
    replay.trigger()
    assert rig.calls("stream-events.replay")[-1]["params"] == {"id": 1}
    # Replaying never ticks anything.
    assert not rig.calls("stream-events.ack")


def test_a_refused_replay_says_why(rig, settings):
    panel = alerting(rig, settings, events=ada_and_bo())
    panel.list.setCurrentRow(0)
    panel.replay.click()
    why = ALERTS["replies"]["replay_off"]["error"]["message"]
    rig.reply("stream-events.replay", error=why)
    assert panel.error.isVisibleTo(panel)
    assert panel.error.text() == f"Couldn't replay that: {why}"


def test_alert_controls_wait_for_the_engine(rig, settings):
    panel = alerting(rig, settings, events=ada_and_bo())
    panel.list.setCurrentRow(0)
    rig.send(ALERTS["frames"][5])
    rig.sockets[-1].disconnected.emit()
    rig.qtbot.waitUntil(lambda: rig.engine.phase == "reconnecting", timeout=1000)
    assert not panel.pause.isEnabled()
    assert not panel.skip.isEnabled()
    assert not panel.replay.isEnabled()
    assert not panel.list.row_menu(panel.list.item(0)).actions()[1].isEnabled()


# ---- gift recipients (booth#44), from frames a real engine sent ----

LINKED = json.loads((Path(__file__).parent / "frames" / "gift_recipients.json").read_text())
GIFT_ROW = "Gifter gifted 5 memberships, To Early, alice and bob (3 of 5 arrived), not thanked yet"


def rows(panel):
    return [row_text(panel, i) for i in range(panel.list.count())]


def test_recipient_lines():
    from castwright_booth.panels.hitlist import recipients_line, recipients_tip

    gift = {"kind": "gift", "amount": {"count": 2}}
    assert recipients_line(gift) == ""
    gift["recipients"] = [{"user": {"display": n}} for n in ("a", "b")]
    assert recipients_line(gift) == "→ a, b"
    assert recipients_tip(gift) == "To a and b"
    gift["recipients"] = [{"user": {"display": n}} for n in "abcd"]
    assert recipients_line(gift) == "→ a, b, c, …"
    assert recipients_tip(gift) == "To a, b, c and d"
    assert what(ev(1, "sub", gifted=True, amount={"tier": "1000"})) == "got a gifted sub (Tier 1)"
    assert what(ev(1, "member", gifted=True)) == "got a gifted membership"


def test_recipients_fold_under_their_gift_as_they_come(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(events=[]))
    frames = [f for f in LINKED["frames"] if f["event"] in ("stream.event", "stream.linked")]
    # A recipient before its gift: its own row for now, and not as a new member.
    rig.send(frames[0])
    assert rows(panel) == ["Early got a gifted membership, not thanked yet"]
    rig.send(frames[1])  # the gift
    assert len(rows(panel)) == 2
    rig.send(frames[2])  # stream.linked moves Early under it
    assert rows(panel) == [
        "Gifter gifted 5 memberships, To Early (1 of 5 arrived), not thanked yet",
    ]
    rig.send(frames[3])
    rig.send(frames[4])  # alice and bob carry gift_of themselves
    assert rows(panel) == [GIFT_ROW]
    item = panel.list.item(0)
    assert item.toolTip() == (
        "Gifter gifted 5 memberships\nTo Early, alice and bob (3 of 5 arrived)\n\nfor the chat"
    )
    assert [r["user"]["display"] for r in item.data(EVENT_ROLE)["recipients"]] == [
        "Early",
        "alice",
        "bob",
    ]
    assert panel.count.text() == "1 to thank"
    # Ticking the gift ticks the gift.
    click(panel, 0)
    assert [c["params"] for c in rig.calls("stream-events.ack")] == [{"id": 5, "ack": True}]
    # Recipients aren't subs or members of their own: the filter shows nothing.
    panel.kind.setCurrentIndex(panel.kind.findData("subs"))
    assert names(panel) == []
    panel.kind.setCurrentIndex(panel.kind.findData("gifts"))
    assert names(panel) == ["Gifter"]
    panel.list.grab()


def test_a_fresh_read_folds_the_same(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(events=LINKED["fresh_read"]["events"]))
    assert rows(panel)[0] == GIFT_ROW
    assert names(panel) == ["Gifter", "Subby", "Bo", "Ada"]


def test_a_hidden_gifter_leaves_its_recipients_as_rows(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(events=LINKED["fresh_read"]["events"]))
    removal = next(f for f in LINKED["frames"] if f["event"] == "stream.removed")
    rig.send(removal)
    assert names(panel) == ["bob", "alice", "Early", "Subby", "Bo", "Ada"]
    assert row_text(panel, 0) == "bob got a gifted membership, not thanked yet"
    # And a fresh read after it agrees.
    live = [dict(e) for e in rig.engine.state["stream"]["events"]]
    rig.restart(hello(events=LINKED["after_removal"]["events"]))
    assert rig.engine.state["stream"]["events"] == live


def test_a_link_to_a_gift_this_booth_doesnt_have_keeps_the_row(rig, settings):
    panel = rig.start(HitListPanel(settings), hello(events=[ev(1, "follow", name="ada")]))
    rig.send({"event": "stream.event", "data": ev(9, "sub", name="sol", gifted=True, gift_of=3)})
    assert names(panel) == ["sol", "ada"]
    # A link that names nothing here, or isn't one, changes nothing.
    seen = []
    rig.engine.changed.connect(seen.append)
    rig.send({"event": "stream.linked", "data": {"gift": 3, "recipients": [404]}})
    rig.send({"event": "stream.linked", "data": {"gift": "x", "recipients": [9]}})
    assert seen == []
