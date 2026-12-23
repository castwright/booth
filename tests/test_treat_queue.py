"""The treat queue (booth#93), against a fake engine: the pools, marking, swapping, adding by
hand, the food run and an engine without a queue. The engine's own rules are tested there."""

import pytest
from PySide6.QtCore import QDateTime, Qt, QTime
from PySide6.QtWidgets import QApplication, QLabel

from castwright_booth.panels import TreatsPanel
from castwright_booth.panels.treat_queue import EMPTY, UNSUPPORTED, next_at, pool_text, total_text
from test_panels import Rig
from test_treats import MENU

NOW = 1_797_900_000_000


def treat(i, state="waiting", name="Burrito", restaurant="Taco Spot", price=900, **more):
    item = {"app": "doordash", "restaurant": restaurant, "name": name, "price_cents": price}
    return {"id": i, "from": "Pat", "item": item, "state": state,
            "added_ms": NOW, "changed_ms": NOW + i, **more}  # fmt: skip


def pool(*ids, restaurant="Taco Spot", ready=False, reason="no_threshold", **more):
    return {"app": "doordash", "restaurant": restaurant, "treats": list(ids), "unpriced": 0,
            "total_cents": 900 * len(ids), "ready": ready, "reason": reason, **more}  # fmt: skip


def queue(treats=(), pools=(), **more):
    return {"treats": list(treats), "pools": list(pools), "thresholds": [], "food_run_ms": None,
            "now_ms": NOW, **more}  # fmt: skip


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def panel(rig):
    p = rig.start(TreatsPanel())
    rig.reply("treats.menu.get", {"menu": MENU})
    rig.reply("treats.queue.get", queue())
    return p


@pytest.fixture
def q(panel):
    return panel.queue


def show(rig, *args, **more):
    rig.send({"event": "treats.queue", "data": queue(*args, **more)})


def sent(rig, method):
    return [c["params"] for c in rig.calls(f"treats.queue.{method}")]


def words(view):
    # Rows added to a layout show on the next pass of the event loop.
    QApplication.processEvents()
    return [w.text() for w in view.findChildren(QLabel) if w.isVisible()]


def test_words():
    assert pool_text({"reason": "short", "short_cents": 600, "order_at_cents": 1500}) == (
        "Waiting: $6 more to reach $15."
    )
    assert "it reached $15" in pool_text({"reason": "reached", "order_at_cents": 1500})
    assert total_text(pool(1, 2)) == "2 treats, about $18"
    assert total_text(pool(1, unpriced=1) | {"total_cents": 0}) == "1 treat (1 with no price)"


def test_the_food_run_is_the_next_time_the_clock_says_so():
    now = QDateTime(2026, 12, 22, 20, 0, 30)
    at = QDateTime.fromMSecsSinceEpoch(next_at(QTime(21, 0), now))
    assert (at.date().day(), at.time()) == (22, QTime(21, 0))
    at = QDateTime.fromMSecsSinceEpoch(next_at(QTime(20, 0), now))
    assert (at.date().day(), at.time()) == (23, QTime(20, 0))


def test_an_empty_queue_and_an_engine_without_one(panel, q, rig):
    assert q.heading.text() == EMPTY and q.heading.isVisible()
    assert panel.tabs.tabText(0) == "Queue"
    other = Rig(rig.qtbot, rig.engine.parent())
    p = other.start(TreatsPanel())
    other.reply("treats.queue.get", error="unknown method", code=404)
    assert p.queue.heading.text() == UNSUPPORTED
    assert not p.queue.add.isEnabled()


def test_a_pool_shows_and_ordered_marks_what_was_shown(panel, q, rig):
    more = {"order_at_cents": 1500}
    show(rig, [treat(1), treat(2)], [pool(1, 2, ready=True, reason="reached", **more)])
    assert panel.tabs.tabText(0) == "Queue (2)"
    assert "Taco Spot (DoorDash)" in words(q)
    assert "Ready to order: it reached $15." in words(q)
    assert not q.heading.isVisible()
    q.buttons["ordered-0"].click()
    assert sent(rig, "mark") == [{"ids": [1, 2], "state": "ordered"}]
    rig.reply("treats.queue.mark", queue([treat(1, "ordered"), treat(2, "ordered")]))
    assert panel.tabs.tabText(0) == "Queue"
    assert set(q.buttons) == {"undo-1", "undo-2"}
    q.buttons["undo-2"].click()
    assert sent(rig, "mark")[-1] == {"ids": [2], "state": "waiting"}


def test_viewers_words_are_plain_text(q, rig):
    nasty = '<img src="http://x/y.png"><b>hi</b>'
    t = treat(1, name=nasty, message=nasty, restaurant=nasty) | {"from": nasty}
    show(rig, [t], [pool(1, restaurant=nasty)])
    words(q)
    labels = [w for w in q.findChildren(QLabel) if w.isVisible() and "<img" in w.text()]
    assert len(labels) >= 3
    assert all(w.textFormat() == Qt.TextFormat.PlainText for w in labels)


def test_one_that_cant_be_ordered_is_swapped_or_kept_as_a_tip(q, rig):
    show(rig, [treat(1)], [pool(1)])
    q.buttons["stuck-1"].click()
    assert sent(rig, "mark") == [{"ids": [1], "state": "unfillable"}]
    show(rig, [treat(1, "unfillable")])
    q.buttons["tip-1"].click()
    assert sent(rig, "mark")[-1] == {"ids": [1], "state": "tip"}
    q.buttons["swap-1"].click()
    assert q.form.isVisible() and q.form.name.text() == "Burrito"
    assert not q.form.who.isVisible()
    q.form.pick.setCurrentIndex(1)
    q.form.pick.activated.emit(1)
    q.form.done.click()
    assert sent(rig, "swap") == [{"id": 1, "item": {"app": "doordash", "name": "Iced latte",
                                  "restaurant": "Corner Coffee", "price_cents": 900}}]  # fmt: skip
    rig.reply("treats.queue.swap", queue([treat(1, name="Iced latte")]))
    assert not q.form.isVisible()


def test_adding_by_hand(q, rig):
    q.add.click()
    q.form.done.click()
    assert "needs a name" in q.form.error.text() and sent(rig, "add") == []
    q.form.who.setText("know1")
    q.form.message.setText("enjoy")
    q.form.restaurant.setText("Taco Spot")
    q.form.name.setText("Burrito")
    # The queue changing under it doesn't touch what's being typed.
    show(rig, [treat(1)], [pool(1)])
    assert q.form.name.text() == "Burrito"
    q.form.done.click()
    item = {"app": "doordash", "restaurant": "Taco Spot", "name": "Burrito"}
    assert sent(rig, "add") == [{"from": "know1", "message": "enjoy", "item": item}]
    rig.reply("treats.queue.add", error="couldn't save the treat queue: disk full", code=500)
    assert q.form.isVisible() and "disk full" in q.form.error.text()
    assert q.form.done.isEnabled()


def test_amounts_and_removing_ask_first(q, rig):
    show(rig, [treat(1)], [pool(1)])
    q.ask_amount = lambda *_a: None
    q.buttons["amount-0"].click()
    assert sent(rig, "threshold") == []
    q.ask_amount = lambda *_a: 15.0
    q.buttons["amount-0"].click()
    want = {"app": "doordash", "restaurant": "Taco Spot", "order_at_cents": 1500}
    q.ask_amount = lambda *_a: 0.0
    q.buttons["amount-0"].click()
    assert sent(rig, "threshold") == [want, want | {"order_at_cents": None}]
    q.confirm = lambda *_a: False
    q.buttons["remove-1"].click()
    assert sent(rig, "remove") == []
    q.confirm = lambda *_a: True
    q.buttons["remove-1"].click()
    assert sent(rig, "remove") == [{"id": 1}]
    rig.reply("treats.queue.remove", error="no treat 1", code=404)
    assert "no treat 1" in q.error.text() and q.error.isVisible()


def test_the_food_run_asks_the_engine_again_when_it_comes(q, rig, qtbot):
    q.run_set.click()
    assert sent(rig, "food-run")[0]["at_ms"] > QDateTime.currentMSecsSinceEpoch()
    show(rig, [treat(1)], [pool(1)], food_run_ms=NOW + 60_000)
    assert q.run_off.isVisible() and not q.run_set.isVisible()
    assert q._wake.isActive() and q._wake.interval() == 60_500
    asked = len(rig.calls("treats.queue.get"))
    q._wake.timeout.emit()
    assert len(rig.calls("treats.queue.get")) == asked + 1
    ready = pool(1, ready=True, reason="food_run")
    rig.reply("treats.queue.get", queue([treat(1)], [ready], food_run_ms=NOW, now_ms=NOW + 500))
    assert "Ready to order: it's food run time." in words(q)
    assert q.run_set.isVisible() and not q._wake.isActive()
    show(rig, food_run_ms=NOW + 60_000)
    q.run_off.click()
    assert sent(rig, "food-run")[-1] == {"at_ms": None}


def shows(view, w):
    """Whether all of ``w`` shows once the list is scrolled to it."""
    # New rows lay out on one pass and stretch the scroll area on the next.
    QApplication.processEvents()
    QApplication.processEvents()
    # Not ensureWidgetVisible: for a text box that stops at the cursor, not the whole box.
    middle = w.mapTo(view.scroll.widget(), w.rect().center()).y()
    view.scroll.verticalScrollBar().setValue(middle - view.scroll.viewport().height() // 2)
    QApplication.processEvents()
    return w.height() > 0 and w.visibleRegion().boundingRect() == w.rect()


def test_everything_can_be_reached_in_the_default_dock(panel, q, rig):
    # The size the dock has when the booth first opens on the bench.
    panel.resize(470, 200)
    q.add.click()
    QApplication.processEvents()
    f = q.form
    for w in (f.who, f.message, f.app, f.restaurant, f.name, f.price, f.done):
        assert shows(q, w), w.accessibleName() or w.objectName()
    f.close_form()
    treats = [treat(i, restaurant=f"Place {i}") for i in range(1, 6)]
    show(rig, treats, [pool(i, restaurant=f"Place {i}") for i in range(1, 6)])
    QApplication.processEvents()
    for name in ("stuck-1", "remove-5", "amount-4", "ordered-4"):
        assert shows(q, q.buttons[name]), name


def test_a_change_leaves_the_list_where_it_was(panel, q, rig):
    panel.resize(470, 200)
    treats = [treat(i, restaurant=f"Place {i}") for i in range(1, 6)]
    show(rig, treats, [pool(i, restaurant=f"Place {i}") for i in range(1, 6)])
    QApplication.processEvents()
    assert shows(q, q.buttons["stuck-4"])
    at = q.scroll.verticalScrollBar().value()
    assert at > 0
    show(rig, treats, [pool(i, restaurant=f"Place {i}") for i in range(1, 6)], now_ms=NOW + 1)
    QApplication.processEvents()
    assert q.scroll.verticalScrollBar().value() == at
