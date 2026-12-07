"""Stream totals and the gifter leaderboard (booth#27).

Up top, this stream's numbers: live viewers per platform, follows, subs, members, gifts, bits,
Super Chat and tip money per currency, and raids. Under them, who gifted the most subs and
memberships, this stream or all time, both platforms ranked together.

Between them, the goals (:mod:`.goals`): each one's progress, and a form to make, change, reset
or delete them.

Everything comes from the engine as it changes: ``stream.totals`` for the stream, the
``viewers.*``, ``subs.*`` and ``followers.*`` data keys for the counts, and ``goals`` for the
goals. Nothing polls. Test events never reach these numbers.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .base import PanelWidget, color, muted_label
from .format import money
from .goals import GoalsSection
from .hitlist import BADGES

#: The tiles: (id, caption, kinds counted). ``gifts`` and ``bits`` come from their own totals.
TILES = (
    ("follows", "Follows", ("follow",)),
    ("subs", "Subs", ("sub", "resub")),
    ("members", "Members", ("member", "member_milestone")),
    ("gifts", "Gifted", None),
    ("bits", "Bits", None),
    ("raids", "Raids", ("raid",)),
)
BOARDS = (("session", "This stream"), ("all_time", "All time"))
SETTING_BOARD = "totals/board"
#: The most leaderboard rows shown.
BOARD_ROWS = 50


def n(value: Any) -> str:
    """A count with thousands separators, or a dash when there's none."""
    return f"{value:,}" if isinstance(value, int) else "—"


def tile_values(totals: dict[str, Any] | None) -> dict[str, int | None]:
    if not totals:
        return {t: None for t, _, _ in TILES}
    counts = totals.get("counts") or {}
    out: dict[str, int | None] = {}
    for t, _, kinds in TILES:
        if t == "gifts":
            out[t] = int(totals.get("gifts") or 0)
        elif t == "bits":
            out[t] = int(totals.get("bits") or 0)
        else:
            out[t] = sum(int(counts.get(k) or 0) for k in kinds or ())
    return out


def money_text(totals: dict[str, Any] | None) -> str:
    """Super Chat and tip money per currency, biggest first: ``$25.00 · CA$7.50``."""
    m = (totals or {}).get("money") or {}
    rows = sorted(m.items(), key=lambda kv: -kv[1])
    return " · ".join(money(v, cur) for cur, v in rows) if rows else "—"


def raids_text(totals: dict[str, Any] | None) -> str:
    raids = (totals or {}).get("raids") or []
    return ", ".join(f"{r.get('from', '?')} ({n(r.get('viewers'))})" for r in raids) or "—"


def viewers_text(counts: dict[str, Any]) -> str:
    """``Twitch 120 · YouTube 48 · 168 in all``, leaving out what the engine doesn't know."""
    bits = []
    for key, name in (("viewers.twitch", "Twitch"), ("viewers.youtube", "YouTube")):
        if isinstance(counts.get(key), int):
            bits.append(f"{name} {counts[key]:,}")
    total = counts.get("viewers.total")
    if isinstance(total, int) and len(bits) > 1:
        bits.append(f"{total:,} in all")
    return " · ".join(bits) or "—"


def audience_text(counts: dict[str, Any]) -> str:
    """Subscribers and followers in all, as the platforms count them."""
    bits = []
    for key, label in (
        ("subs.twitch", "Twitch subs"),
        ("followers.twitch", "Twitch followers"),
        ("subs.youtube", "YouTube subscribers"),
    ):
        if isinstance(counts.get(key), int):
            bits.append(f"{label} {counts[key]:,}")
    return " · ".join(bits)


class Tile(QWidget):
    def __init__(self, tile_id: str, caption: str) -> None:
        super().__init__()
        self.setObjectName(f"totals-{tile_id}")
        self.value = QLabel("—")
        f = QFont(self.value.font())
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.4)
        self.value.setFont(f)
        self.caption = muted_label(caption)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self.value)
        col.addWidget(self.caption)


def badge(platform: str) -> QLabel:
    text, bg = BADGES.get(platform, ("EXT", None))
    b = QLabel(text)
    f = QFont(b.font())
    f.setBold(True)
    f.setPointSizeF(max(7.0, f.pointSizeF() * 0.85))
    b.setFont(f)
    b.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if bg is not None:
        b.setStyleSheet(
            f"background: {bg.name()}; color: white; border-radius: 3px; padding: 0 4px;"
        )
    else:
        b.setStyleSheet(
            f"color: {color('muted').name()}; border: 1px solid {color('border').name()};"
            " border-radius: 3px; padding: 0 4px;"
        )
    b.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return b


class TotalsPanel(PanelWidget):
    redraw_on = ("totals", "counts", "goals")

    def __init__(self, settings: QSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-totals-body")
        self.settings = settings if settings is not None else QSettings()
        b = self.settings.value(SETTING_BOARD)
        self.board = b if b in dict(BOARDS) else "session"

        self.heading = muted_label()
        self.heading.setObjectName("totals-heading")
        self.viewers = QLabel("—")
        self.viewers.setObjectName("totals-viewers")
        f = QFont(self.viewers.font())
        f.setBold(True)
        self.viewers.setFont(f)
        self.audience = muted_label()
        self.audience.setObjectName("totals-audience")

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        self.tiles: dict[str, Tile] = {}
        for i, (t, caption, _) in enumerate(TILES):
            tile = Tile(t, caption)
            self.tiles[t] = tile
            grid.addWidget(tile, i // 3, i % 3)

        self.money = QLabel("—")
        self.money.setObjectName("totals-money")
        self.money.setWordWrap(True)
        self.raids = QLabel("—")
        self.raids.setObjectName("totals-raids")
        self.raids.setWordWrap(True)
        extra = QGridLayout()
        extra.setHorizontalSpacing(12)
        extra.addWidget(muted_label("Super Chats and tips"), 0, 0)
        extra.addWidget(self.money, 0, 1)
        extra.addWidget(muted_label("Raided by"), 1, 0)
        extra.addWidget(self.raids, 1, 1)
        extra.setColumnStretch(1, 1)

        self.goals = GoalsSection(self)

        seg = QButtonGroup(self)
        seg.setExclusive(True)
        bar = QHBoxLayout()
        bar.setSpacing(0)
        title = QLabel("Gifters")
        title.setFont(f)
        bar.addWidget(title)
        bar.addStretch(1)
        self.board_buttons: dict[str, QPushButton] = {}
        for b_id, label in BOARDS:
            btn = QPushButton(label)
            btn.setObjectName(f"totals-board-{b_id}")
            btn.setCheckable(True)
            btn.setChecked(b_id == self.board)
            btn.clicked.connect(lambda _=False, b_id=b_id: self.set_board(b_id))
            seg.addButton(btn)
            self.board_buttons[b_id] = btn
            bar.addWidget(btn)

        self.rows_host = QWidget()
        self.rows = QGridLayout(self.rows_host)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setHorizontalSpacing(8)
        self.rows.setVerticalSpacing(4)
        self.rows.setColumnStretch(2, 1)
        self.board_empty = muted_label()
        self.board_empty.setObjectName("totals-board-empty")
        # One scroll for the lot: goals and their form can make the panel tall.
        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addWidget(self.heading)
        row = QHBoxLayout()
        row.addWidget(muted_label("Viewers"))
        row.addWidget(self.viewers, 1)
        col.addLayout(row)
        col.addWidget(self.audience)
        col.addLayout(grid)
        col.addLayout(extra)
        col.addSpacing(6)
        col.addWidget(self.goals)
        col.addSpacing(6)
        col.addLayout(bar)
        col.addWidget(self.rows_host)
        col.addWidget(self.board_empty)
        col.addStretch(1)
        outer = self.column(self)
        outer.addWidget(self.scrolled(inner), 1)
        self.board_rows: list[tuple[str, str, int]] = []
        #: The name labels of the rows shown, best first.
        self.gifter_labels: list[QLabel] = []
        self.render("all")

    def set_board(self, b: str) -> None:
        self.board = b
        self.settings.setValue(SETTING_BOARD, b)
        self.board_buttons[b].setChecked(True)
        self.render("totals")

    def render(self, change: str = "all") -> None:
        if change in ("all", "phase", "goals"):
            self.goals.render()
        if change == "goals":
            return
        st = self.state.get("stream") or {}
        counts = self.state.get("counts") or {}
        totals = st.get("totals")
        live = st.get("session") is not None
        self.heading.setText(
            "This stream (test events aren't counted)"
            if live
            else "Off air: the totals start when you go live."
        )
        self.viewers.setText(viewers_text(counts))
        aud = audience_text(counts)
        self.audience.setText(aud)
        self.audience.setVisible(bool(aud))
        for t, v in tile_values(totals).items():
            self.tiles[t].value.setText(n(v))
        self.money.setText(money_text(totals))
        self.raids.setText(raids_text(totals))
        self._render_board(st)

    def _render_board(self, st: dict[str, Any]) -> None:
        board = st.get("leaderboard" if self.board == "session" else "all_time") or []
        rows = [
            (g.get("platform", ""), g.get("display") or "Anonymous", int(g.get("count") or 0))
            for g in board[:BOARD_ROWS]
            if isinstance(g, dict)
        ]
        if rows != self.board_rows:
            self.board_rows = rows
            while self.rows.count():
                item = self.rows.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            self.gifter_labels = []
            bold = QFont(self.font())
            bold.setBold(True)
            for i, (platform, name, count) in enumerate(rows):
                rank = muted_label(f"{i + 1}.")
                rank.setWordWrap(False)
                who = QLabel(name)
                who.setObjectName(f"totals-gifter-{i}")
                self.gifter_labels.append(who)
                gifts = QLabel(f"{count:,}")
                gifts.setFont(bold)
                gifts.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.rows.addWidget(rank, i, 0)
                self.rows.addWidget(badge(platform), i, 1)
                self.rows.addWidget(who, i, 2)
                self.rows.addWidget(gifts, i, 3)
        self.board_empty.setText(
            "No gifted subs or memberships this stream yet."
            if self.board == "session"
            else "No gifted subs or memberships yet."
        )
        self.board_empty.setVisible(not rows)
        self.rows_host.setVisible(bool(rows))
