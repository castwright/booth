"""The treat queue (booth#93): treats viewers have paid for that still have to be ordered.

The engine keeps the queue and works out the pools (``treats.queue.*``), so nothing is lost
when a booth closes, and two booths show the same thing. This view draws it and sends what's
pressed:

- **Pools:** waiting treats by restaurant, so one delivery fee covers all of them. A pool says
  whether it's worth ordering yet: it reached the amount set with **Order at…**, or the food
  run came round.
- **Can't be ordered:** closed or sold out. Swap it for something else, or keep it as a tip.
- **Done:** the last few, each with an Undo.

Placing the order is still by hand, on the delivery app; **Ordered** only says it was done.
Names and messages are viewers' words: they're always drawn as plain text.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QDateTime, QLocale, Qt, QTime, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from .base import color, muted_label

if TYPE_CHECKING:
    from .treats import TreatsPanel

#: The delivery apps, as the engine and the relay name them.
APPS = (("doordash", "DoorDash"), ("ubereats", "Uber Eats"), ("grubhub", "Grubhub"))
APP_NAMES = dict(APPS)
MAX_TEXT = 80
MAX_MESSAGE = 500
#: How many ordered treats and tips the view lists.
SHOW_DONE = 10
#: The longest a QTimer can wait, about 24 days.
MAX_WAIT_MS = 2_000_000_000

NO_ENGINE = "Not connected."
UNSUPPORTED = "This engine keeps no treat queue. Update it to use this."
EMPTY = "Nothing to order. Add treat puts one in by hand."


def dollars(cents: int | None) -> str:
    if not cents:
        return ""
    return f"${cents // 100}" if cents % 100 == 0 else f"${cents / 100:.2f}"


def clock(ms: int) -> str:
    """``9:00 PM``, or with the day when it isn't today, in this machine's time."""
    at = QDateTime.fromMSecsSinceEpoch(ms)
    text = QLocale().toString(at.time(), QLocale.FormatType.ShortFormat)
    if at.date() != QDateTime.currentDateTime().date():
        text = f"{QLocale().toString(at.date(), 'ddd MMM d')}, {text}"
    return text


def next_at(t: QTime, now: QDateTime) -> int:
    """The next time the clock says ``t``, in ms: today, or tomorrow once it has passed."""
    at = QDateTime(now.date(), QTime(t.hour(), t.minute()))
    if at <= now:
        at = at.addDays(1)
    return at.toMSecsSinceEpoch()


def what(item: dict[str, Any]) -> str:
    """``Burrito · about $9``"""
    price = dollars(item.get("price_cents"))
    return f"{item.get('name') or '?'}" + (f" · about {price}" if price else " · no price")


def pool_text(pool: dict[str, Any]) -> str:
    """Why a pool is ready, or what it's waiting for."""
    at = dollars(pool.get("order_at_cents"))
    match pool.get("reason"):
        case "reached":
            return f"Ready to order: it reached {at}."
        case "food_run":
            return "Ready to order: it's food run time."
        case "short":
            return f"Waiting: {dollars(pool.get('short_cents'))} more to reach {at}."
        case _:
            return "Waiting for the food run, or for an Order at amount."


def total_text(pool: dict[str, Any]) -> str:
    n = len(pool.get("treats") or [])
    text = f"{n} treat{'' if n == 1 else 's'}"
    total = dollars(pool.get("total_cents"))
    if total:
        text += f", about {total}"
    if pool.get("unpriced"):
        text += f" ({pool['unpriced']} with no price)"
    return text


def plain(text: str, name: str = "") -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setWordWrap(True)
    label.setObjectName(name)
    return label


class TreatForm(QWidget):
    """Add a treat by hand, or swap one that can't be ordered. Picking from the menu fills in
    the rest."""

    def __init__(self, view: TreatQueueView) -> None:
        super().__init__()
        self.setObjectName("treat-queue-form")
        self.view = view
        #: The treat being swapped, or None for a new one.
        self.treat_id: int | None = None
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 4, 0, 4)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        font = self.heading.font()
        font.setBold(True)
        self.heading.setFont(font)
        col.addWidget(self.heading)
        self.fields = form = QFormLayout()
        self.pick = QComboBox()
        self.pick.setAccessibleName("From the menu")
        self.pick.activated.connect(self._picked)
        self.who = QLineEdit()
        self.who.setAccessibleName("Who it's from")
        self.who.setMaxLength(MAX_TEXT)
        self.who.setPlaceholderText("Anonymous")
        self.message = QLineEdit()
        self.message.setAccessibleName("Their message")
        self.message.setMaxLength(MAX_MESSAGE)
        self.app = QComboBox()
        self.app.setAccessibleName("App")
        for app_id, name in APPS:
            self.app.addItem(name, app_id)
        self.restaurant = QLineEdit()
        self.restaurant.setAccessibleName("Restaurant")
        self.restaurant.setMaxLength(MAX_TEXT)
        self.name = QLineEdit()
        self.name.setAccessibleName("Treat")
        self.name.setMaxLength(MAX_TEXT)
        self.price = QDoubleSpinBox()
        self.price.setAccessibleName("Rough price with delivery")
        self.price.setPrefix("$")
        self.price.setRange(0, 1000)
        self.price.setSpecialValueText("No price")
        form.addRow("From the menu", self.pick)
        form.addRow("Who", self.who)
        form.addRow("Message", self.message)
        form.addRow("App", self.app)
        form.addRow("Restaurant", self.restaurant)
        form.addRow("Treat", self.name)
        form.addRow("Price", self.price)
        col.addLayout(form)
        self.error = plain("", "treat-queue-form-error")
        self.error.setStyleSheet(f"color: {color('danger').name()};")
        self.error.hide()
        col.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.close_form)
        self.done = QPushButton()
        self.done.setObjectName("treat-queue-form-done")
        self.done.clicked.connect(self._send)
        buttons.addWidget(cancel)
        buttons.addWidget(self.done)
        col.addLayout(buttons)
        self.hide()

    def open_form(self, treat: dict[str, Any] | None = None) -> None:
        self.treat_id = treat["id"] if treat else None
        self.heading.setText(f"Swap {treat['item']['name']} for…" if treat else "New treat")
        self.done.setText("Swap" if treat else "Add")
        self.fields.setRowVisible(self.who, treat is None)
        self.fields.setRowVisible(self.message, treat is None)
        self.pick.clear()
        self.pick.addItem("Something else", None)
        for it in self.view.panel.items:
            self.pick.addItem(f"{it.get('name')} · {it.get('restaurant')}", it)
        self.fields.setRowVisible(self.pick, self.pick.count() > 1)
        self.who.clear()
        self.message.clear()
        self._fill(treat["item"] if treat else {})
        self.done.setEnabled(True)
        self.error.hide()
        self.show()
        self.view.scroll.verticalScrollBar().setValue(0)
        (self.name if treat else self.who).setFocus()

    def close_form(self) -> None:
        self.treat_id = None
        self.hide()

    def _fill(self, item: dict[str, Any]) -> None:
        self.app.setCurrentIndex(max(0, self.app.findData(item.get("app"))))
        self.restaurant.setText(str(item.get("restaurant") or ""))
        self.name.setText(str(item.get("name") or ""))
        self.price.setValue((item.get("price_cents") or 0) / 100)

    def _picked(self, _i: int) -> None:
        item = self.pick.currentData()
        if isinstance(item, dict):
            self._fill(item)

    def item(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "app": self.app.currentData(),
            "restaurant": self.restaurant.text().strip(),
            "name": self.name.text().strip(),
        }
        cents = round(self.price.value() * 100)
        if cents:
            out["price_cents"] = cents
        return out

    def fail(self, why: str) -> None:
        self.done.setEnabled(True)
        self.error.setText(str(why))
        self.error.show()

    def _send(self) -> None:
        item = self.item()
        if not item["name"] or not item["restaurant"]:
            self.fail("A treat needs a name and a restaurant.")
            return
        self.done.setEnabled(False)
        self.error.hide()
        if self.treat_id is not None:
            method, params = "swap", {"id": self.treat_id, "item": item}
        else:
            method = "add"
            params = {"from": self.who.text().strip(), "message": self.message.text().strip(),
                      "item": item}  # fmt: skip
        self.view.send(method, params, ok=self.close_form, err=self.fail)


class TreatQueueView(QWidget):
    """The Queue tab of the Treats panel."""

    def __init__(self, panel: TreatsPanel) -> None:
        super().__init__()
        self.setObjectName("treat-queue")
        self.panel = panel
        #: Asks before a treat is removed, and for a pool's amount; tests swap them.
        self.confirm: Callable[[str, str], bool] = self._confirm
        self.ask_amount: Callable[[str, float], float | None] = self._ask_amount
        #: What's drawn, so a render that changes nothing leaves the widgets alone.
        self._drawn: dict[str, Any] | None = None
        #: The buttons drawn now, by name (``ordered-0``, ``tip-3``, …).
        self.buttons: dict[str, QPushButton] = {}
        self._wake = QTimer(self)
        self._wake.setSingleShot(True)
        self._wake.timeout.connect(self.refresh)

        self.heading = muted_label()
        self.heading.setObjectName("treat-queue-heading")
        self.add = QPushButton("Add treat")
        self.add.setObjectName("treat-queue-add")
        self.add.clicked.connect(lambda: self.form.open_form())
        self.run_label = muted_label()
        self.run_label.setObjectName("treat-queue-run")
        self.run_time = QTimeEdit(QTime(21, 0))
        self.run_time.setAccessibleName("Food run time")
        self.run_set = QPushButton("Set food run")
        self.run_set.setObjectName("treat-queue-run-set")
        self.run_set.setToolTip("At this time, everything waiting is ready to order")
        self.run_set.clicked.connect(self.set_run)
        self.run_off = QPushButton("Cancel food run")
        self.run_off.setObjectName("treat-queue-run-off")
        self.run_off.clicked.connect(lambda: self.send("food-run", {"at_ms": None}))
        top = QHBoxLayout()
        top.addWidget(self.add)
        top.addStretch(1)
        top.addWidget(self.run_time)
        top.addWidget(self.run_set)
        top.addWidget(self.run_off)
        self.error = plain("", "treat-queue-error")
        self.error.setStyleSheet(f"color: {color('danger').name()};")
        self.error.hide()
        self.form = TreatForm(self)

        # The booth's default dock is short: everything but the top row scrolls, the form too.
        inner = QWidget()
        col = panel.column(inner, margins=0)
        col.addWidget(self.run_label)
        col.addWidget(self.form)
        col.addWidget(self.heading)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        col.addLayout(self.body)
        col.addStretch(1)
        outer = panel.column(self, margins=6)
        outer.addLayout(top)
        outer.addWidget(self.error)
        self.scroll = panel.scrolled(inner)
        outer.addWidget(self.scroll, 1)

    # ---- state ----

    def data(self) -> dict[str, Any] | None:
        return self.panel.state.get("treats")

    def treats(self, *states: str) -> list[dict[str, Any]]:
        return [t for t in (self.data() or {}).get("treats") or [] if t.get("state") in states]

    def refresh(self) -> None:
        e = self.panel.engine
        if e is not None and e.is_open:
            e.fetch_treats()

    # ---- actions ----

    def _confirm(self, title: str, text: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _ask_amount(self, restaurant: str, now: float) -> float | None:
        label = f"Order from {restaurant} when its treats reach ($, 0 for no amount):"
        value, ok = QInputDialog.getDouble(self, "Order at", label, now, 0, 1000, 2)
        return value if ok else None

    def send(
        self,
        method: str,
        params: dict[str, Any],
        ok: Callable[[], None] | None = None,
        err: Callable[[str], None] | None = None,
    ) -> None:
        e = self.panel.engine
        if e is None or not e.is_open:
            (err or self.fail)("Not connected.")
            return
        self.error.hide()
        e.change_treats(method, params, ok=ok, err=err or self.fail)

    def fail(self, why: str) -> None:
        self.error.setText(f"That didn't go through: {why}")
        self.error.show()

    def set_run(self) -> None:
        at = next_at(self.run_time.time(), QDateTime.currentDateTime())
        self.send("food-run", {"at_ms": at})

    def set_amount(self, pool: dict[str, Any]) -> None:
        got = self.ask_amount(pool["restaurant"], (pool.get("order_at_cents") or 0) / 100)
        if got is not None:
            cents = round(got * 100) or None
            self.send("threshold", {"app": pool["app"], "restaurant": pool["restaurant"],
                                    "order_at_cents": cents})  # fmt: skip

    def mark(self, ids: list[int], state: str) -> None:
        self.send("mark", {"ids": ids, "state": state})

    def remove(self, treat: dict[str, Any]) -> None:
        text = f"Take {treat['item']['name']} from {treat['from']} off the queue for good?"
        if self.confirm("Remove treat", text):
            self.send("remove", {"id": treat["id"]})

    # ---- drawing ----

    def render(self) -> None:
        e = self.panel.engine
        up = bool(e and e.is_open)
        d = self.data()
        usable = up and d is not None
        for w in (self.add, self.run_time, self.run_set, self.run_off):
            w.setEnabled(usable)
        if not usable:
            self._wake.stop()
            self.form.setEnabled(False)
            self.heading.setText(UNSUPPORTED if up else NO_ENGINE)
            self.heading.show()
            self.run_label.hide()
            self._clear()
            self._drawn = None
            return
        self.form.setEnabled(True)
        if d == self._drawn:
            return
        self._drawn = d
        self._render_run(d)
        self.heading.setText(EMPTY)
        self.heading.setVisible(not self.treats("waiting", "unfillable"))
        self._clear()
        by_id = {t["id"]: t for t in d["treats"]}
        for n, pool in enumerate(d["pools"]):
            self._pool(n, pool, [by_id[i] for i in pool["treats"] if i in by_id])
        self._section("Can't be ordered", self.treats("unfillable"), self._stuck)
        done = sorted(self.treats("ordered", "tip"), key=lambda t: t["changed_ms"], reverse=True)
        self._section("Done", done[:SHOW_DONE], self._done)

    def _render_run(self, d: dict[str, Any]) -> None:
        at, now = d.get("food_run_ms"), d.get("now_ms") or 0
        ahead = at is not None and at > now
        self.run_time.setVisible(not ahead)
        self.run_set.setVisible(not ahead)
        self.run_off.setVisible(ahead)
        self.run_label.setVisible(at is not None)
        if at is None:
            self._wake.stop()
            return
        self.run_label.setText(
            f"Food run at {clock(at)}: everything waiting then is ready to order."
            if ahead
            else f"The last food run was at {clock(at)}."
        )
        if ahead:
            # The engine doesn't announce it, so ask again just after, by the engine's clock.
            self._wake.start(min(at - now + 500, MAX_WAIT_MS))
        else:
            self._wake.stop()

    def _clear(self) -> None:
        self.buttons = {}
        while self.body.count():
            w = self.body.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()

    def _button(self, name: str, text: str, press: Callable[[], None], tip: str = "") -> QWidget:
        b = QPushButton(text)
        b.setObjectName(f"treat-queue-{name}")
        b.setToolTip(tip)
        b.clicked.connect(lambda _=False: press())
        self.buttons[name] = b
        return b

    def _row(self, treat: dict[str, Any], text: str, buttons: list[QWidget]) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(plain(text, f"treat-{treat['id']}"))
        who = f"from {treat['from']}, {clock(treat['added_ms'])}"
        if treat.get("message"):
            who += f": {treat['message']}"
        small = muted_label()
        small.setTextFormat(Qt.TextFormat.PlainText)
        small.setWordWrap(True)
        small.setText(who)
        words.addWidget(small)
        row.addLayout(words, 1)
        for b in buttons:
            row.addWidget(b)
        return w

    def _pool(self, n: int, pool: dict[str, Any], treats: list[dict[str, Any]]) -> None:
        card = QFrame()
        card.setFrameShape(QFrame.Shape.StyledPanel)
        card.setObjectName(f"treat-pool-{n}")
        col = QVBoxLayout(card)
        title = plain(f"{pool['restaurant']} ({APP_NAMES.get(pool['app'], pool['app'])})")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        col.addWidget(title)
        why = plain(pool_text(pool), f"treat-pool-why-{n}")
        if pool.get("ready"):
            why.setStyleSheet(f"color: {color('ok').name()};")
        col.addWidget(why)
        for t in treats:
            i = t["id"]
            col.addWidget(self._row(t, what(t["item"]), [
                self._button(f"stuck-{i}", "Can't order", lambda i=i: self.mark([i], "unfillable"),
                             "The place is closed, or it's sold out"),
                self._button(f"remove-{i}", "Remove", lambda t=t: self.remove(t),
                             "It was added by mistake"),
            ]))  # fmt: skip
        foot = QHBoxLayout()
        foot.addWidget(plain(total_text(pool)), 1)
        foot.addWidget(self._button(f"amount-{n}", "Order at…", lambda: self.set_amount(pool),
                                    "How much makes an order worth its delivery fee"))  # fmt: skip
        ids = [t["id"] for t in treats]
        # Only what's drawn: a treat that comes in just before the press stays in the queue.
        b = self._button(f"ordered-{n}", "Ordered", lambda: self.mark(ids, "ordered"),
                         "You've placed this order on the delivery app")  # fmt: skip
        if pool.get("ready"):
            b.setProperty("cwRole", "accent")
        foot.addWidget(b)
        col.addLayout(foot)
        self.body.addWidget(card)

    def _section(
        self, title: str, treats: list[dict[str, Any]], row: Callable[[dict[str, Any]], QWidget]
    ) -> None:
        if not treats:
            return
        self.body.addWidget(QLabel(f"<b>{title}</b>"))
        for t in treats:
            self.body.addWidget(row(t))

    def _stuck(self, t: dict[str, Any]) -> QWidget:
        i = t["id"]
        return self._row(t, f"{what(t['item'])} · {t['item']['restaurant']}", [
            self._button(f"swap-{i}", "Swap…", lambda: self.form.open_form(t)),
            self._button(f"tip-{i}", "Keep as tip", lambda: self.mark([i], "tip")),
            self._button(f"undo-{i}", "Undo", lambda: self.mark([i], "waiting"),
                         "Back to waiting"),
        ])  # fmt: skip

    def _done(self, t: dict[str, Any]) -> QWidget:
        word = "Ordered" if t["state"] == "ordered" else "Kept as a tip"
        return self._row(t, f"{word}: {what(t['item'])} · {t['item']['restaurant']}", [
            self._button(f"undo-{t['id']}", "Undo", lambda: self.mark([t["id"]], "waiting"),
                         "Back to waiting"),
        ])  # fmt: skip
