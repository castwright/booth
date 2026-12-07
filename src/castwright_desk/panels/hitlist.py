"""The hit list: every stream event from both platforms in one list, newest first, to tick off
once you've thanked them (desk#26).

Each row has a tick box, the platform, the kind, the name, how much, and the time, with the
viewer's message on a second line cut to fit (the desk is off air, so it's shown here). A click
or Space ticks a row off or back on. Ticks go through ``stream-events.ack``, so the tablet and
the Stream Deck see them too. The filters are remembered on this desk.

A gift's recipients fold under the gift's row (desk#44), and a hype train's end updates its
start's row.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import QModelIndex, QPointF, QRect, QRectF, QSettings, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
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
    """An RFC 3339 time as the desk's local ``h:mm``."""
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
    first. A recipient whose gift isn't in the list (hidden, or older than what this desk has)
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
    """The rows. A click or Space ticks the row; ``tick`` is called with its event."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tick = lambda _event: None
        self.setObjectName("hitlist-rows")
        self.setItemDelegate(RowDelegate(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setUniformItemSizes(False)
        self.setFrameShape(QListWidget.Shape.NoFrame)
        self.itemClicked.connect(lambda item: self.tick(item.data(EVENT_ROLE)))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        item = self.currentItem()
        if event.key() == Qt.Key.Key_Space and item is not None:
            self.tick(item.data(EVENT_ROLE))
            return
        super().keyPressEvent(event)


class HitListPanel(PanelWidget):
    redraw_on = ("stream",)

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
        self.empty = muted_label()
        self.empty.setObjectName("hitlist-empty")

        col = self.column(self)
        col.addLayout(bar)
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

    # ---- actions ----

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
