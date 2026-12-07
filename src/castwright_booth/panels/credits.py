"""End-of-stream credits (booth#46): who the credits overlay will list, and the buttons that
roll it and stop it.

The engine works the credits out from the stream's own events (castwright/castwright#290):
gifters, subs and members, cheerers, Super Chats, tips and raiders, names only. They come in
``hello`` and every ``stream.totals``, so the preview keeps up by itself. After the stream ends
they're that stream's until the next one starts, which leaves time for an outro.

**Roll credits** sends the ``credits.roll`` cue. Every ``/overlays/credits`` page hears it and
starts from the top; a page opened with ``start=command`` waits for it. **Stop** hides them. The
cue changes nothing else in the engine, so it's safe to press either one again.

Test events show on the page but never reach the engine's credits, so they aren't listed here.
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QWidget

from .base import PanelWidget, color, muted_label
from .totals import badge

#: What the panel says above the names, by where the credits stand.
NO_ENGINE = "Not connected."
UNSUPPORTED = "This engine has no credits. Update it to roll them from here."
NOTHING_YET = "No credits yet: they start with your first stream."
LIVE = "This stream so far. Test events roll on the page but aren't listed here."
ENDED = "The last stream's credits, until the next one starts."
HINT = "Open the credits overlay with start=command so it waits for Roll."


def preview_rows(credits: dict[str, Any] | None) -> list[tuple[str, list[tuple[str, str]]]]:
    """``[(heading, [(platform, name), ...]), ...]`` in roll order, leaving out empty groups."""
    out = []
    for g in (credits or {}).get("groups") or []:
        if not isinstance(g, dict):
            continue
        names = [
            (
                str(n.get("platform") or ""),
                "Anonymous" if n.get("anonymous") else str(n.get("display") or "Anonymous"),
            )
            for n in g.get("names") or []
            if isinstance(n, dict)
        ]
        if names:
            out.append((str(g.get("heading") or g.get("group") or ""), names))
    return out


def cue_text(cue: dict[str, Any] | None) -> str:
    """``Rolling since 21:04:05`` or ``Stopped at 21:06:10``, in this machine's time."""
    if not cue:
        return ""
    at = cue.get("at_ms")
    when = time.strftime("%H:%M:%S", time.localtime(at / 1000)) if isinstance(at, int) else ""
    if cue.get("action") == "roll":
        return f"Rolling since {when}" if when else "Rolling"
    return f"Stopped at {when}" if when else "Stopped"


class CreditsPanel(PanelWidget):
    redraw_on = ("credits",)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-credits-body")

        self.roll = QPushButton("Roll credits")
        self.roll.setObjectName("credits-roll")
        self.roll.setToolTip("Start every credits overlay from the top")
        self.roll.clicked.connect(lambda: self.send("roll"))
        self.stop = QPushButton("Stop")
        self.stop.setObjectName("credits-stop")
        self.stop.setToolTip("Hide every credits overlay")
        self.stop.clicked.connect(lambda: self.send("stop"))
        self.cue = muted_label()
        self.cue.setObjectName("credits-cue")
        self.cue.setWordWrap(False)
        buttons = QHBoxLayout()
        buttons.addWidget(self.roll)
        buttons.addWidget(self.stop)
        buttons.addWidget(self.cue, 1)

        self.error = QLabel()
        self.error.setObjectName("credits-error")
        self.error.setWordWrap(True)
        self.error.hide()
        self.heading = muted_label()
        self.heading.setObjectName("credits-heading")
        self.hint = muted_label(HINT)
        self.hint.setObjectName("credits-hint")

        self.rows_host = QWidget()
        self.rows = QGridLayout(self.rows_host)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setHorizontalSpacing(8)
        self.rows.setVerticalSpacing(3)
        self.rows.setColumnStretch(1, 1)
        self.empty = muted_label("Nobody to credit yet.")
        self.empty.setObjectName("credits-empty")

        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addWidget(self.heading)
        col.addWidget(self.rows_host)
        col.addWidget(self.empty)
        col.addStretch(1)
        outer = self.column(self)
        outer.addLayout(buttons)
        outer.addWidget(self.error)
        outer.addWidget(self.hint)
        outer.addWidget(self.scrolled(inner), 1)

        self.shown: list[tuple[str, list[tuple[str, str]]]] = []
        #: The heading labels and the name labels shown, in roll order, for tests.
        self.heading_labels: list[QLabel] = []
        self.name_labels: list[QLabel] = []
        self.render("all")

    # ---- the cue ----

    def send(self, action: str) -> None:
        e = self.engine
        if e is None or not e.is_open or self.state.get("credits") is None:
            return
        self.error.hide()

        def failed(why: str) -> None:
            verb = "roll" if action == "roll" else "stop"
            self.error.setStyleSheet(f"color: {color('danger').name()};")
            self.error.setText(f"Couldn't {verb} the credits: {why}")
            self.error.show()

        e.roll_credits(action, err=failed)

    # ---- drawing ----

    def render(self, change: str = "all") -> None:
        e = self.engine
        c = self.state.get("credits")
        up = bool(e and e.is_open)
        self.roll.setEnabled(up and c is not None)
        self.stop.setEnabled(up and c is not None)
        if change in ("all", "phase"):
            self.error.hide()
        credits = (c or {}).get("credits")
        if not up:
            text = NO_ENGINE
        elif c is None:
            text = UNSUPPORTED
        elif credits is None:
            text = NOTHING_YET
        elif credits.get("live"):
            text = LIVE
        else:
            text = ENDED
        self.heading.setText(text)
        self.hint.setVisible(up and c is not None)
        self.cue.setText(cue_text((c or {}).get("cue")))
        self._render_rows(preview_rows(credits), show_empty=credits is not None)

    def _render_rows(self, rows: list[tuple[str, list[tuple[str, str]]]], show_empty: bool) -> None:
        if rows != self.shown:
            self.shown = rows
            while self.rows.count():
                item = self.rows.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            self.heading_labels = []
            self.name_labels = []
            bold = QFont(self.font())
            bold.setBold(True)
            r = 0
            for heading, names in rows:
                h = QLabel(f"{heading} ({len(names)})")
                h.setFont(bold)
                h.setObjectName(f"credits-group-{len(self.heading_labels)}")
                if r:
                    self.rows.setRowMinimumHeight(r, 6)
                    r += 1
                self.rows.addWidget(h, r, 0, 1, 2)
                self.heading_labels.append(h)
                r += 1
                for platform, name in names:
                    who = QLabel(name)
                    self.rows.addWidget(badge(platform), r, 0)
                    self.rows.addWidget(who, r, 1)
                    self.name_labels.append(who)
                    r += 1
        self.rows_host.setVisible(bool(rows))
        self.empty.setVisible(show_empty and not rows)
