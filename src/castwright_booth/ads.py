"""Twitch ad breaks, loud: the banner under the top bar (castwright/castwright#870).

While a break runs it says how long is left, counting down here each second from the
engine's ``break_ends_at``: the engine only says when something changes. Outside a break,
while live, it says when Twitch runs the next one and offers **Snooze** (``ads.snooze``)
with the snoozes left, and it turns to a warning once that break is under a minute away.

It follows the ``ads`` state (``ads.get`` on connect, then every ``ads`` event), so a
reconnect brings it back by itself. Nothing shows off air, against an engine from before ad
breaks (``ads.get`` "no method", ``GET /ads`` 404), or with no Twitch sign-in on the engine
(``status.platforms.twitch.signed_in`` false, which platforms being off says too).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .engine import Engine
from .panels.base import restyle

#: Under this many seconds to the next break, the banner warns.
SOON_S = 60

SCOPES_WORDS = "Sign in to Twitch again to see ad breaks"


def _ms(v: Any) -> int | None:
    """``v`` if it's a number of ms (not a bool), else None."""
    return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def clock(secs: int) -> str:
    """``1:12``, or ``1:02:05`` past an hour."""
    secs = max(0, int(secs))
    if secs >= 3600:
        return f"{secs // 3600}:{secs % 3600 // 60:02d}:{secs % 60:02d}"
    return f"{secs // 60}:{secs % 60:02d}"


def span(secs: int) -> str:
    """``45 s``, ``8 min``, ``1 h 05 min``: whole minutes, rounded down."""
    secs = max(0, int(secs))
    if secs < 60:
        return f"{secs} s"
    if secs < 3600:
        return f"{secs // 60} min"
    return f"{secs // 3600} h {secs % 3600 // 60:02d} min"


def remaining_s(ads: dict[str, Any], now_ms: float) -> int:
    """Seconds left in the running break, rounded up; 0 outside one or once it's over."""
    end = _ms(ads.get("break_ends_at"))
    if not ads.get("in_break") or end is None:
        return 0
    return max(0, -(-(end - int(now_ms)) // 1000))


def next_in_s(ads: dict[str, Any], now_ms: float) -> int | None:
    """Seconds to the next scheduled break (0 when it's due); None when there isn't one."""
    at = _ms(ads.get("next_break_at"))
    return None if at is None else max(0, (at - int(now_ms)) // 1000)


def break_line(ads: dict[str, Any], now_ms: float) -> str:
    """``Ad break: 1:12 left``, with ``(scheduled)`` when Ads Manager ran it."""
    line = f"Ad break: {clock(remaining_s(ads, now_ms))} left"
    return line + " (scheduled)" if ads.get("automatic") is True else line


def next_line(ads: dict[str, Any], now_ms: float) -> str:
    """``Next ad in 8 min (1:00 long)``. Empty when the schedule isn't known yet."""
    n = next_in_s(ads, now_ms)
    if n is None:
        # The schedule was read (it has snoozes) and Twitch has nothing coming.
        return "No ad break scheduled" if ads.get("snoozes_left") is not None else ""
    line = "Next ad any moment now" if n == 0 else f"Next ad in {span(n)}"
    length = ads.get("next_break_length_s")
    if isinstance(length, int) and not isinstance(length, bool) and length > 0:
        line += f" ({clock(length)} long)"
    return line


def snooze_state(ads: dict[str, Any], now_ms: float) -> tuple[str, bool, str]:
    """The Snooze button's text, whether it can be pressed, and when the next snooze comes
    (``next snooze in 4 min``; empty at the most snoozes)."""
    left = ads.get("snoozes_left")
    left = left if isinstance(left, int) and not isinstance(left, bool) else None
    refresh = _ms(ads.get("next_snooze_at"))
    when = ""
    if refresh is not None and refresh > now_ms:
        word = "next" if left == 0 else "another"
        when = f"{word} snooze in {span(int((refresh - now_ms) // 1000))}"
    if left is None:
        return "Snooze", False, when
    can = left > 0 and next_in_s(ads, now_ms) is not None
    return f"Snooze ({left} left)", can, when


def preroll_line(ads: dict[str, Any]) -> str:
    """``Pre-roll free for 12 min``, when there's any."""
    s = ads.get("preroll_free_s")
    if isinstance(s, int) and not isinstance(s, bool) and s > 0:
        return f"Pre-roll free for {span(s)}"
    return ""


def scopes_line(ads: dict[str, Any]) -> str:
    """What to do when the sign-in lacks the ad scopes; empty when it has them."""
    if ads.get("scopes_ok") is not False:
        return ""
    return str(ads.get("message") or SCOPES_WORDS)


def twitch_signed_out(status: Any) -> bool:
    """The engine says it has no Twitch sign-in (or platforms are off)."""
    p = status.get("platforms") if isinstance(status, dict) else None
    t = p.get("twitch") if isinstance(p, dict) else None
    return isinstance(t, dict) and t.get("signed_in") is False


def snooze_error(why: Any) -> str:
    if getattr(why, "code", None) == 404:
        return "Couldn't snooze: this engine has no Twitch sign-in"
    return f"Couldn't snooze: {why}"


class AdBreakBanner(QWidget):
    """A block under the top bar: the break running now, or the next one with **Snooze**.
    Hidden off air, against older engines, and with no Twitch sign-in."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ad-break")
        # A plain QWidget paints no style-sheet background without this.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.engine: Engine | None = None
        #: The wall clock, in seconds: tests swap it.
        self.now: Callable[[], float] = time.time
        self.busy = False
        #: What the last snooze said, when it was refused.
        self.error = ""

        self.heading = QLabel()
        self.heading.setObjectName("ad-break-heading")
        self.heading.setStyleSheet("font-weight: bold;")
        self.when = QLabel()
        self.when.setObjectName("ad-break-snooze-when")
        self.when.setProperty("cwRole", "muted")
        self.snooze = QPushButton("Snooze")
        self.snooze.setObjectName("ad-break-snooze")
        self.snooze.setToolTip("Push Twitch's next ad break back")
        self.snooze.setAccessibleName("Snooze the next ad break")
        self.snooze.clicked.connect(self.press_snooze)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.heading, 1)
        head.addWidget(self.when)
        head.addWidget(self.snooze)

        self.detail = QLabel()
        self.detail.setObjectName("ad-break-detail")
        self.detail.setWordWrap(True)
        self.result = QLabel()
        self.result.setObjectName("ad-break-result")
        self.result.setWordWrap(True)
        restyle(self.result, "danger")

        col = QVBoxLayout(self)
        col.setContentsMargins(12, 6, 12, 6)
        col.setSpacing(2)
        col.addLayout(head)
        col.addWidget(self.detail)
        col.addWidget(self.result)

        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self.render)
        self.render()

    # ---- wiring ----

    def set_engine(self, engine: Engine | None) -> None:
        self.engine = engine
        self.busy = False
        self.error = ""
        self.render()

    def on_change(self, change: str) -> None:
        if change in ("all", "phase", "ads", "status"):
            self.render()

    def ads(self) -> dict[str, Any] | None:
        """The ad state while it's worth showing: live, on an engine that has it, with a
        Twitch sign-in."""
        e = self.engine
        if e is None or not e.is_open:
            return None
        ads = e.state.get("ads")
        if not isinstance(ads, dict) or ads.get("live") is not True:
            return None
        if twitch_signed_out(e.state.get("status")):
            return None
        return ads

    # ---- snoozing ----

    def press_snooze(self) -> None:
        e = self.engine
        if e is None or self.busy or self.ads() is None:
            return
        self.busy = True
        self.error = ""
        self.render()

        def done(_r: Any) -> None:
            self.busy = False
            self.render()

        def failed(why: str) -> None:
            self.busy = False
            self.error = snooze_error(why)
            self.render()

        e.snooze_ad(ok=done, err=failed)

    # ---- drawing ----

    def render(self) -> None:
        ads = self.ads()
        if ads is None:
            # Off air (or gone): a refusal from before says nothing about the next stream.
            self.error = ""
            self.tick.stop()
            self.hide()
            return
        now_ms = self.now() * 1000
        loud = False
        if remaining_s(ads, now_ms) > 0:
            heading = break_line(ads, now_ms)
            loud = True
            self.snooze.hide()
            self.when.hide()
            details: list[str] = []
        else:
            heading = next_line(ads, now_ms)
            n = next_in_s(ads, now_ms)
            loud = n is not None and n < SOON_S
            text, can, when = snooze_state(ads, now_ms)
            self.snooze.setText("Snoozing…" if self.busy else text)
            self.snooze.setEnabled(can and not self.busy)
            self.snooze.setVisible(n is not None or ads.get("snoozes_left") is not None)
            self.when.setText(when)
            self.when.setVisible(bool(when) and self.snooze.isVisibleTo(self))
            details = [preroll_line(ads)]
        scopes = scopes_line(ads)
        details = [d for d in details if d]
        if scopes:
            details.insert(0, scopes)
        elif not heading and ads.get("message"):
            # The schedule couldn't be read: say why, quietly.
            details.append(str(ads["message"]))

        self.heading.setText(heading)
        self.heading.setVisible(bool(heading))
        restyle(self.heading, "warning" if loud else None)
        self.detail.setText("\n".join(details))
        self.detail.setVisible(bool(details))
        restyle(self.detail, "warning" if scopes else "muted")
        self.result.setText(self.error)
        self.result.setVisible(bool(self.error))
        restyle(self, "ads" if loud else None)

        shown = bool(heading or details or self.error)
        self.setAccessibleName(heading or (details[0] if details else ""))
        self.setAccessibleDescription("; ".join([*details, self.error] if self.error else details))
        # The clock moves the countdown, the next-ad minutes and the warning.
        if shown and not self.tick.isActive():
            self.tick.start()
        elif not shown:
            self.tick.stop()
        self.setVisible(shown)
