"""The hit list: every stream event from both platforms in one list, newest first, to tick off
once you've thanked them (booth#26).

Each row has a tick box, the platform, the kind, the name, how much, and the time, with the
viewer's message on a second line cut to fit (the booth is off air, so it's shown here). A click
on the tick box, or Space, ticks a row off or back on; a click anywhere else only selects it.
Ticks go through ``stream-events.ack``, so the tablet and the Stream Deck see them too. The
filters are remembered on this booth.

A gift's recipients fold under the gift's row (booth#44), and a hype train's end updates its
start's row. Over the list, the alert strip holds and lets go of the engine's alert queue, skips
the alert on screen, and replays the selected row's alert (booth#45). The queue lives in the
engine, so every booth shows the same.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QModelIndex, QPointF, QRect, QRectF, QSettings, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QWidget,
)

from .base import PanelWidget, color, current_theme, muted_label
from .format import hype_progress, what, who

#: Kind filters: (id, label, kinds). ``None`` is every kind.
KIND_FILTERS: tuple[tuple[str, str, frozenset[str] | None], ...] = (
    ("all", "All kinds", None),
    ("follows", "Follows", frozenset({"follow"})),
    ("subs", "Subs and members", frozenset({"sub", "resub", "member", "member_milestone"})),
    ("gifts", "Gifts", frozenset({"gift", "member_gift"})),
    ("bits", "Bits", frozenset({"cheer"})),
    (
        "money",
        "Super Chats and tips",
        frozenset({"super_chat", "super_sticker", "donation", "charity"}),
    ),
    ("raids", "Raids", frozenset({"raid"})),
    ("other", "Redemptions and hype trains", frozenset({"redemption", "hype_train"})),
)
PLATFORM_FILTERS = (
    ("all", "Both platforms"),
    ("twitch", "Twitch"),
    ("youtube", "YouTube"),
    ("external", "Other"),
)
#: The badge for each platform: (text, background). Brand colours, so they read at a glance in
#: any theme; the text on them is white.
BADGES = {
    "twitch": ("TW", QColor("#9146FF")),
    "youtube": ("YT", QColor("#E62117")),
    "external": ("EXT", None),
}
#: A glyph per kind, from the shapes every desktop font has.
GLYPHS = {
    "follow": "♥",
    "sub": "★",
    "resub": "★",
    "member": "★",
    "member_milestone": "★",
    "gift": "❖",
    "member_gift": "❖",
    "cheer": "◆",
    "super_chat": "$",
    "super_sticker": "$",
    "donation": "$",
    "charity": "$",
    "raid": "➜",
    "redemption": "●",
    "hype_train": "▲",
}
#: The test events the menu offers: (label, kind, platform).
TESTS = (
    ("Twitch follow", "follow", "twitch"),
    ("Twitch sub", "sub", "twitch"),
    ("Twitch gifted subs", "gift", "twitch"),
    ("Twitch cheer", "cheer", "twitch"),
    ("Twitch raid", "raid", "twitch"),
    ("YouTube Super Chat", "super_chat", "youtube"),
    ("YouTube Super Sticker", "super_sticker", "youtube"),
    ("YouTube member", "member", "youtube"),
    ("YouTube gifted memberships", "member_gift", "youtube"),
    ("Donation", "donation", "external"),
)
SETTING_KIND = "hitlist/kind"
SETTING_PLATFORM = "hitlist/platform"
SETTING_UNTICKED = "hitlist/unticked"

EVENT_ROLE = Qt.ItemDataRole.UserRole
#: Said in place of a message a moderator deleted.
MESSAGE_REMOVED = "Message removed by a moderator"


def at_local(at: Any) -> str:
    """An RFC 3339 time as the booth's local ``h:mm``."""
    try:
        t = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return ""
    t = t.astimezone()
    return f"{t.hour}:{t.minute:02d}"


def fold_hype_trains(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows to show, oldest first: each event as a copy, except that a hype train's end
    updates its start's row instead of adding one. The engine sends them as two events with
    nothing to tie them but order, so an end goes on the latest open train on its platform.
    A folded row keeps the start's id and time and lists both ids in ``ids``; it counts as
    ticked when both are."""
    rows: list[dict[str, Any]] = []
    open_trains: dict[Any, dict[str, Any]] = {}
    for e in events:
        if e.get("kind") != "hype_train":
            rows.append(dict(e))
            continue
        ended = bool((e.get("amount") or {}).get("ended"))
        start = open_trains.pop(e.get("platform"), None) if ended else None
        if start is None:
            row = dict(e)
            row["ids"] = [e.get("id")]
            rows.append(row)
            if not ended:
                open_trains[e.get("platform")] = row
            continue
        start["amount"] = e.get("amount")
        start["ids"].append(e.get("id"))
        start["ack"] = bool(start.get("ack")) and bool(e.get("ack"))
    return rows


#: Gift kinds whose rows take their recipients.
GIFT_KINDS = frozenset({"gift", "member_gift"})
#: How many recipients a gift row names before ``…``; the tooltip has them all.
RECIPIENTS_SHOWN = 3


def fold_gifts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Folds gift recipients (``gift_of``) into their gift's row as ``recipients``, oldest
    first. A recipient whose gift isn't in the list (hidden, or older than what this booth has)
    keeps its own row. Order doesn't matter: a recipient can come before its gift."""
    gifts = {r.get("id"): r for r in rows if r.get("kind") in GIFT_KINDS}
    out: list[dict[str, Any]] = []
    for r in rows:
        gift = gifts.get(r.get("gift_of")) if r.get("gift_of") is not None else None
        if gift is not None and gift is not r:
            gift.setdefault("recipients", []).append(r)
        else:
            out.append(r)
    return out


def fold(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows to show, oldest first: hype trains and gift recipients folded."""
    return fold_gifts(fold_hype_trains(events))


def recipients_line(event: dict[str, Any], shown: int = RECIPIENTS_SHOWN) -> str:
    """``→ alice, bob, …`` for a gift row with recipients; empty without."""
    names = [who(r) for r in event.get("recipients") or []]
    if not names:
        return ""
    more = ", …" if len(names) > shown else ""
    return "→ " + ", ".join(names[:shown]) + more


def recipients_tip(event: dict[str, Any]) -> str:
    """Every recipient, for the tooltip: ``To alice, bob and cy (3 of 5 arrived)``."""
    names = [who(r) for r in event.get("recipients") or []]
    if not names:
        return ""
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    count = (event.get("amount") or {}).get("count") or 0
    tail = f" ({len(names)} of {count:,} arrived)" if count > len(names) else ""
    return f"To {listed}{tail}"


def alert_line(alerts: dict[str, Any] | None) -> str:
    """What the alert strip says: the queue's state in a few words."""
    if not alerts:
        return ""
    queued = alerts.get("queued") or 0
    waiting = f"{queued} waiting" if queued else "none waiting"
    current = alerts.get("current")
    if alerts.get("paused"):
        head = "Alerts paused"
        if current:
            head += ", finishing this one"
        return f"{head} · {waiting}"
    if current:
        text = current.get("text") or current.get("user") or current.get("kind") or ""
        tag = " (replay)" if current.get("replay") else ""
        return f"On screen: {text}{tag} · {waiting}"
    return f"Alerts on · {waiting}"


def matches(event: dict[str, Any], kind: str, platform: str, unticked: bool) -> bool:
    kinds = {k: v for k, _, v in KIND_FILTERS}.get(kind)
    if kinds is not None and event.get("kind") not in kinds:
        return False
    if platform != "all" and event.get("platform") != platform:
        return False
    return not (unticked and event.get("ack"))


class RowDelegate(QStyledItemDelegate):
    """Draws one event: tick, badge, glyph, name and amount, time; the message under them."""

    PAD = 6
    TICK = 16

    @classmethod
    def in_tick(cls, rect: QRect, x: int) -> bool:
        """Whether ``x`` is in the tick box's column of a row drawn in ``rect``, padding and
        all, so a click needn't land on the box's few pixels."""
        return rect.left() <= x < rect.left() + cls.PAD + cls.TICK + 4

    def _fonts(self, option: QStyleOptionViewItem) -> tuple[QFont, QFont]:
        base = QFont(option.font)
        bold = QFont(base)
        bold.setBold(True)
        small = QFont(base)
        small.setPointSizeF(max(7.0, base.pointSizeF() * 0.85))
        small.setBold(True)
        return bold, small

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        e = index.data(EVENT_ROLE) or {}
        fm = QFontMetrics(option.font)
        lines = 2 if e.get("message") or e.get("message_removed") else 1
        return QSize(200, fm.height() * lines + (lines - 1) * 2 + 2 * self.PAD + 2)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        e: dict[str, Any] = index.data(EVENT_ROLE) or {}
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRect(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        if selected:
            p.fillRect(r, color("accent-soft"))
        p.setPen(QPen(color("border"), 1))
        p.drawLine(r.bottomLeft(), r.bottomRight())

        acked = bool(e.get("ack"))
        fg = color("muted") if acked else color("fg")
        bold, small = self._fonts(option)
        fm = QFontMetrics(option.font)
        line_h = fm.height()
        x = r.left() + self.PAD
        y = r.top() + self.PAD
        mid = y + line_h / 2

        # The tick box.
        rc = current_theme().radius_control
        box = QRectF(x, mid - self.TICK / 2, self.TICK, self.TICK)
        path = QPainterPath()
        path.addRoundedRect(box, min(rc, 4), min(rc, 4))
        if acked:
            p.fillPath(path, color("ok"))
            p.setPen(QPen(color("bg"), 2))
            o = box.topLeft()
            p.drawPolyline([o + QPointF(4, 8.5), o + QPointF(7, 11.5), o + QPointF(12.5, 4.5)])
        else:
            p.setPen(QPen(color("accent") if focused else color("control-border"), 1.5))
            p.drawPath(path)
        x += self.TICK + 8

        # The platform badge.
        text, bg = BADGES.get(e.get("platform", ""), ("EXT", None))
        sfm = QFontMetrics(small)
        bw = sfm.horizontalAdvance(text) + 10
        bh = sfm.height() + 2
        badge = QRectF(x, mid - bh / 2, bw, bh)
        bpath = QPainterPath()
        bpath.addRoundedRect(badge, 3, 3)
        if bg is not None:
            fill = QColor(bg)
            if acked:
                fill.setAlphaF(0.5)
            p.fillPath(bpath, fill)
            p.setPen(QColor("white"))
        else:
            p.setPen(QPen(color("border"), 1))
            p.drawPath(bpath)
            p.setPen(color("muted"))
        p.setFont(small)
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
        x += bw + 8

        # The kind's glyph.
        p.setFont(bold)
        bfm = QFontMetrics(bold)
        glyph = GLYPHS.get(e.get("kind", ""), "•")
        gw = max(bfm.horizontalAdvance(glyph), bfm.horizontalAdvance("★"))
        p.setPen(color("muted") if acked else color("accent"))
        p.drawText(QRectF(x, y, gw, line_h), Qt.AlignmentFlag.AlignCenter, glyph)
        x += gw + 8

        # The time, and a TEST tag, from the right.
        right = r.right() - self.PAD
        when = at_local(e.get("at"))
        p.setFont(option.font)
        tw = fm.horizontalAdvance(when)
        p.setPen(color("muted"))
        p.drawText(
            QRectF(right - tw, y, tw, line_h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            when,
        )
        right -= tw + 8
        if e.get("test"):
            p.setFont(small)
            tag = "TEST"
            tgw = sfm.horizontalAdvance(tag) + 10
            trect = QRectF(right - tgw, mid - bh / 2, tgw, bh)
            tpath = QPainterPath()
            tpath.addRoundedRect(trect, 3, 3)
            p.fillPath(tpath, color("warning-soft"))
            p.setPen(color("warning"))
            p.drawText(trect, Qt.AlignmentFlag.AlignCenter, tag)
            right -= tgw + 8

        # The name, then what they did.
        name = who(e)
        did = what(e)
        to = recipients_line(e)
        if to:
            did += " " + to
        avail = max(0, int(right - x))
        p.setFont(bold)
        name_text = bfm.elidedText(name, Qt.TextElideMode.ElideRight, avail)
        nw = bfm.horizontalAdvance(name_text)
        p.setPen(fg)
        p.drawText(
            QRectF(x, y, nw, line_h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            name_text,
        )
        p.setFont(option.font)
        rest = fm.elidedText(" " + did, Qt.TextElideMode.ElideRight, max(0, avail - nw))
        p.setPen(color("muted") if acked else color("accent"))
        p.drawText(
            QRectF(x + nw, y, max(0, avail - nw), line_h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            rest,
        )

        # The message, one line, or a note where a moderator deleted it.
        msg = " ".join(str(e.get("message") or "").split())
        if not msg and e.get("message_removed"):
            msg = MESSAGE_REMOVED
            italic = QFont(option.font)
            italic.setItalic(True)
            p.setFont(italic)
        if msg:
            my = y + line_h + 2
            mw = max(0, int(r.right() - self.PAD - x))
            p.setPen(color("muted"))
            p.drawText(
                QRectF(x, my, mw, line_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                fm.elidedText(msg, Qt.TextElideMode.ElideRight, mw),
            )
        p.restore()


class EventList(QListWidget):
    """The rows. A click on the tick box or Space ticks the row (``tick`` is called with its
    event); a click elsewhere only selects it, to read its alerts or replay it."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tick = lambda _event: None
        self.replay = lambda _event: None
        self.can_replay = lambda: False
        self.setObjectName("hitlist-rows")
        self.setItemDelegate(RowDelegate(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setUniformItemSizes(False)
        self.setFrameShape(QListWidget.Shape.NoFrame)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and item is not None
            and RowDelegate.in_tick(self.visualItemRect(item), pos.x())
        ):
            self.tick(item.data(EVENT_ROLE))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        item = self.currentItem()
        if event.key() == Qt.Key.Key_Space and item is not None:
            self.tick(item.data(EVENT_ROLE))
            return
        if event.key() == Qt.Key.Key_R and item is not None and self.can_replay():
            self.replay(item.data(EVENT_ROLE))
            return
        super().keyPressEvent(event)

    def row_menu(self, item: QListWidgetItem) -> QMenu:
        """A row's menu: tick it, or play its alert again."""
        e = item.data(EVENT_ROLE) or {}
        menu = QMenu(self)
        tick = menu.addAction("Untick" if e.get("ack") else "Tick off")
        tick.triggered.connect(lambda _=False: self.tick(e))
        replay = menu.addAction("Replay alert")
        replay.setObjectName("hitlist-replay-row")
        replay.setShortcut("R")
        replay.setEnabled(self.can_replay())
        replay.triggered.connect(lambda _=False: self.replay(e))
        return menu

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        item = self.itemAt(event.pos())
        if item is None:
            return
        self.setCurrentItem(item)
        self.row_menu(item).exec(event.globalPos())


class HitListPanel(PanelWidget):
    redraw_on = ("stream", "alerts")

    def __init__(self, settings: QSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-hitlist-body")
        self.settings = settings if settings is not None else QSettings()

        self.kind = QComboBox()
        self.kind.setObjectName("hitlist-kind")
        for k, label, _ in KIND_FILTERS:
            self.kind.addItem(label, k)
        self.platform = QComboBox()
        self.platform.setObjectName("hitlist-platform")
        for k, label in PLATFORM_FILTERS:
            self.platform.addItem(label, k)
        self.unticked = QCheckBox("Unticked only")
        self.unticked.setObjectName("hitlist-unticked")
        self._restore_filters()
        self.kind.currentIndexChanged.connect(self._filters_changed)
        self.platform.currentIndexChanged.connect(self._filters_changed)
        self.unticked.toggled.connect(self._filters_changed)

        self.test = QToolButton()
        self.test.setObjectName("hitlist-test")
        self.test.setText("Test event")
        self.test.setToolTip("Send a fake event: shown everywhere, never counted")
        self.test.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.test)
        for label, kind, platform in TESTS:
            a = menu.addAction(label)
            a.triggered.connect(lambda _=False, k=kind, pf=platform: self.send_test(k, pf))
        self.test.setMenu(menu)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(self.kind, 1)
        bar.addWidget(self.platform, 1)
        bar.addWidget(self.unticked)
        bar.addWidget(self.test)

        # The alert strip: the engine's queue, the same on every booth.
        self.alert_strip = QFrame()
        self.alert_strip.setObjectName("hitlist-alerts")
        self.alert_state = QLabel()
        self.alert_state.setObjectName("hitlist-alerts-state")
        self.alert_state.setMinimumWidth(40)
        self.pause = QToolButton()
        self.pause.setObjectName("hitlist-alerts-pause")
        self.pause.setCheckable(True)
        self.pause.setToolTip(
            "Hold new alerts back. The one on screen finishes. Every booth sees this."
        )
        self.pause.clicked.connect(self.set_paused)
        self.skip = QToolButton()
        self.skip.setObjectName("hitlist-alerts-skip")
        self.skip.setText("Skip")
        self.skip.setToolTip("End the alert on screen now")
        self.skip.clicked.connect(self.skip_alert)
        self.replay = QToolButton()
        self.replay.setObjectName("hitlist-alerts-replay")
        self.replay.setText("Replay")
        self.replay.setToolTip(
            "Play the selected row's alert again (R, or right-click a row). Never counted twice."
        )
        self.replay.clicked.connect(lambda: self.replay_row(self._current_row()))
        strip = QHBoxLayout(self.alert_strip)
        strip.setContentsMargins(6, 3, 3, 3)
        strip.setSpacing(4)
        strip.addWidget(self.alert_state, 1)
        strip.addWidget(self.replay)
        strip.addWidget(self.skip)
        strip.addWidget(self.pause)

        self.count = QLabel()
        self.count.setObjectName("hitlist-count")
        f = QFont(self.count.font())
        f.setBold(True)
        self.count.setFont(f)
        self.error = QLabel()
        self.error.setObjectName("hitlist-error")
        self.error.setWordWrap(True)
        self.error.hide()
        self.list = EventList()
        self.list.tick = self.toggle
        self.list.replay = self.replay_row
        self.list.can_replay = self._can_replay
        self.list.currentItemChanged.connect(lambda *_: self._render_alerts())
        self.empty = muted_label()
        self.empty.setObjectName("hitlist-empty")

        col = self.column(self)
        col.addLayout(bar)
        col.addWidget(self.alert_strip)
        col.addWidget(self.count)
        col.addWidget(self.error)
        col.addWidget(self.list, 1)
        col.addWidget(self.empty)
        self.render("all")

    # ---- filters ----

    def _restore_filters(self) -> None:
        k = self.settings.value(SETTING_KIND)
        pf = self.settings.value(SETTING_PLATFORM)
        i = self.kind.findData(k)
        self.kind.setCurrentIndex(max(0, i))
        i = self.platform.findData(pf)
        self.platform.setCurrentIndex(max(0, i))
        self.unticked.setChecked(self.settings.value(SETTING_UNTICKED) in (True, "true"))

    def _filters_changed(self, *_args) -> None:
        self.settings.setValue(SETTING_KIND, self.kind.currentData())
        self.settings.setValue(SETTING_PLATFORM, self.platform.currentData())
        self.settings.setValue(SETTING_UNTICKED, self.unticked.isChecked())
        self.render()

    def shown(self) -> list[dict[str, Any]]:
        """The rows the list shows, newest first."""
        events = fold((self.state.get("stream") or {}).get("events") or [])
        kind, platform = self.kind.currentData(), self.platform.currentData()
        unticked = self.unticked.isChecked()
        return [e for e in reversed(events) if matches(e, kind, platform, unticked)]

    # ---- drawing ----

    def render(self, change: str = "all") -> None:
        self._render_alerts()
        if change == "alerts":
            return
        events = fold((self.state.get("stream") or {}).get("events") or [])
        rows = self.shown()
        current = self.list.currentItem()
        current_id = (current.data(EVENT_ROLE) or {}).get("id") if current else None
        bar = self.list.verticalScrollBar()
        at_top = bar.value() == bar.minimum()
        scroll = bar.value()
        self.list.setUpdatesEnabled(False)
        self.list.clear()
        for e in rows:
            item = QListWidgetItem()
            item.setData(EVENT_ROLE, e)
            name, did = who(e), what(e)
            done = "thanked" if e.get("ack") else "not thanked yet"
            to = recipients_tip(e)
            spoken = f"{name} {did}".strip() + (f", {to}" if to else "")
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{spoken}, {done}")
            tip = f"{name} {did}".strip()
            progress = hype_progress(e)
            if progress:
                tip += f"\n{progress}"
            if to:
                tip += f"\n{to}"
            if e.get("message"):
                tip += f"\n\n{e['message']}"
            elif e.get("message_removed"):
                tip += f"\n\n{MESSAGE_REMOVED}"
            item.setToolTip(tip)
            self.list.addItem(item)
            if e.get("id") == current_id:
                self.list.setCurrentItem(item)
        # New events go in at the top: stay there if that's where the list was.
        bar.setValue(bar.minimum() if at_top else scroll)
        self.list.setUpdatesEnabled(True)

        left = sum(1 for e in events if not e.get("ack"))
        self.count.setText(f"{left} to thank" if left else ("All thanked" if events else ""))
        self.count.setVisible(bool(events))
        if not events:
            self.empty.setText(
                "Nothing yet this stream. Follows, subs, gifts, cheers, Super Chats and raids "
                "show up here."
            )
        elif not rows:
            self.empty.setText("Nothing matches these filters.")
        self.empty.setVisible(not rows)
        self.list.setVisible(bool(rows))
        self.test.setEnabled(self.engine is not None and self.engine.is_open)

    def _render_alerts(self) -> None:
        """The alert strip, from the engine's queue. Hidden for an engine without one."""
        alerts = self.state.get("alerts")
        self.alert_strip.setVisible(isinstance(alerts, dict))
        if not isinstance(alerts, dict):
            return
        live = self.engine is not None and self.engine.is_open
        paused = bool(alerts.get("paused"))
        self.alert_state.setText(alert_line(alerts))
        self.alert_state.setToolTip(alert_line(alerts))
        self.pause.setChecked(paused)
        self.pause.setText("Resume" if paused else "Pause")
        self.pause.setEnabled(live)
        self.skip.setEnabled(live and bool(alerts.get("current")))
        self.replay.setEnabled(self._can_replay() and self._current_row() is not None)
        # Paused is the state to notice: the strip turns amber and says so in bold.
        if paused:
            self.alert_strip.setStyleSheet(
                f"#hitlist-alerts {{ background: {color('warning-soft').name()};"
                f" border: 1px solid {color('warning').name()};"
                f" border-radius: {current_theme().radius_control}px; }}"
                f" #hitlist-alerts-state {{ color: {color('warning').name()}; font-weight: bold; }}"
            )
        else:
            self.alert_strip.setStyleSheet(
                f"#hitlist-alerts {{ border: 1px solid {color('border').name()};"
                f" border-radius: {current_theme().radius_control}px; }}"
            )

    def _can_replay(self) -> bool:
        return (
            self.engine is not None
            and self.engine.is_open
            and isinstance(self.state.get("alerts"), dict)
        )

    def _current_row(self) -> dict[str, Any] | None:
        item = self.list.currentItem()
        return item.data(EVENT_ROLE) if item is not None else None

    # ---- actions ----

    def set_paused(self, paused: bool) -> None:
        if self.engine is None:
            return
        self.error.hide()
        # The button shows the engine's word, not the click, until the reply comes.
        self.pause.setChecked(not paused)
        self.engine.alerts(pause=paused, err=self._failed)

    def skip_alert(self) -> None:
        if self.engine is None:
            return
        self.error.hide()
        self.engine.alerts(skip=True, err=self._failed)

    def replay_row(self, event: dict[str, Any] | None) -> None:
        """Plays the row's alert again: the engine's alert-only replay, never counted. A
        folded hype train replays its latest event, a gift row the gift."""
        if not event or self.engine is None:
            return
        self.error.hide()
        ids = event.get("ids") or [event.get("id")]
        event_id = ids[-1]
        if isinstance(event_id, int):
            self.engine.replay_alert(event_id, err=self._replay_failed)

    def _replay_failed(self, why: str) -> None:
        self._failed(why)
        self.error.setText(f"Couldn't replay that: {why}")

    def toggle(self, event: dict[str, Any] | None) -> None:
        if not event or self.engine is None:
            return
        self.error.hide()
        ack = not event.get("ack")
        # A folded hype train ticks its start and its end together.
        for event_id in event.get("ids") or [event["id"]]:
            self.engine.ack_stream_event(event_id, ack, err=self._failed)

    def send_test(self, kind: str, platform: str) -> None:
        if self.engine is None:
            return
        self.error.hide()
        self.engine.call(
            "stream-events.test", {"kind": kind, "platform": platform}, err=self._failed
        )

    def _failed(self, why: str) -> None:
        self.error.setText(f"Couldn't do that: {why}")
        self.error.setStyleSheet(f"color: {color('danger').name()};")
        self.error.show()
