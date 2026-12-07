"""Accounts (desk#43): each platform's sign-in, its connections, and YouTube's quota.

- **Twitch:** signed in or not, and whether the sign-in has the event scopes
  (``status.platforms.twitch``: ``events`` is ``ready``, ``sign_in_again`` with the missing
  scopes, or ``unknown``). Its connections are EventSub (``platforms.twitch.eventsub``) and
  the counts reader (``platforms.twitch.counts``).
- **YouTube:** the live chat events reader and the counts reader, which ride along with
  ``/live`` as ``youtube_events`` and ``youtube_counts``, and the day's API quota they share:
  units used of the budget, with the 70 % warning and the 90 % cut marked on the gauge.
- **StreamElements** and the **relay**: shown once the engine reports them
  (castwright/castwright#227, #243); until then they say so.

``/live`` only comes as an event when going live changes, so while this panel is on screen it
asks for it again every :data:`LIVE_POLL_MS`.

Signing in: the engine has no API to start a sign-in yet (castwright/castwright#270), so
**Sign in** shows the command to run on the engine's machine. The desk never sees or stores
a platform token.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QFont, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .base import PanelWidget, color, current_theme, muted_label
from .stats import paint

#: How often ``/live`` is asked for again while the panel shows.
LIVE_POLL_MS = 10_000
#: The engine's quota marks, in percent of the day's budget (``youtube_chat.rs``).
WARN_AT = 70
CUT_AT = 90
#: Where sign-in from the desk is being built.
SIGN_IN_ISSUE = "castwright/castwright#270"


@dataclass(frozen=True)
class Line:
    """One line of the panel: words, and how they're coloured (``ok``, ``warning``,
    ``danger`` or None)."""

    text: str
    level: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class SignIn:
    """What a platform's sign-in looks like from here."""

    line: Line
    #: The scopes line, if there's anything to say.
    scopes: str = ""
    #: The button: ``Sign in``, ``Sign in again``, or None for none.
    button: str | None = None


@dataclass(frozen=True)
class Platform:
    id: str
    name: str
    command: str


PLATFORMS = (
    Platform("twitch", "Twitch", "castwright-engine twitch-login"),
    Platform("youtube", "YouTube", "castwright-engine youtube-login"),
)


def _fits(label: QLabel) -> QLabel:
    """Lets a wrapped label shrink to the dock: a long command or scope name wraps or is cut
    rather than pushing the whole panel wider than the dock."""
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(1)
    return label


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def twitch_status(status: Any) -> dict[str, Any]:
    return _d(_d(_d(status).get("platforms")).get("twitch"))


def twitch_sign_in(status: Any) -> SignIn:
    """Twitch's sign-in, from ``status.platforms.twitch``."""
    t = twitch_status(status)
    events = t.get("events")
    eventsub = _d(t.get("eventsub"))
    counts = _d(t.get("counts"))
    if events == "ready":
        return SignIn(Line("Signed in", "ok"), "Has every event scope")
    if events == "sign_in_again":
        missing = [s for s in t.get("missing_scopes") or [] if isinstance(s, str)]
        return SignIn(
            # The message says what EventSub says just below; the scopes line is enough here.
            Line("Sign in again", "warning"),
            "Missing: " + ", ".join(missing) if missing else "",
            "Sign in again",
        )
    if events == "unknown":
        return SignIn(
            Line("Signed in, scopes unchecked", "warning", t.get("message") or ""),
            "",
            "Sign in again",
        )
    if counts.get("state") == "signed_out":
        return SignIn(
            Line("Twitch refused the sign-in", "danger", counts.get("message") or ""),
            "",
            "Sign in again",
        )
    if eventsub.get("state") == "waiting" or counts.get("state") == "waiting":
        why = eventsub.get("message") or counts.get("message") or ""
        return SignIn(Line("Not signed in", "warning", why), "", "Sign in")
    if not t:
        return SignIn(Line("Not reported by this engine"), "", None)
    return SignIn(Line("Checking…"), "", None)


def youtube_readers(live: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The YouTube events and counts readers' status, from ``/live`` (empty when not
    running)."""
    lv = _d(live)
    return _d(lv.get("youtube_events")), _d(lv.get("youtube_counts"))


def _signed_out(message: Any) -> bool:
    return isinstance(message, str) and "youtube-login" in message


def youtube_sign_in(live: Any) -> SignIn:
    """YouTube's sign-in. The engine doesn't report it on its own: the readers do, once a
    broadcast has them running, and their errors say when it needs signing in."""
    ev, counts = youtube_readers(live)
    for r in (ev, counts):
        why = r.get("error") or r.get("message")
        if _signed_out(why):
            again = "again" in why or "unreadable" in why
            return SignIn(
                Line("Sign in again" if again else "Not signed in", "danger", why),
                "",
                "Sign in again" if again else "Sign in",
            )
    if ev or counts:
        return SignIn(Line("Signed in", "ok"))
    return SignIn(
        Line("Shown once a YouTube broadcast starts"),
        "",
        "Sign in",
    )


EVENTSUB_WORDS = {
    "starting": ("Starting", None),
    "waiting": ("Waiting for sign-in", "warning"),
    "connecting": ("Connecting", "warning"),
    "live": ("Connected", "ok"),
    "offline": ("Reconnecting", "warning"),
}
TWITCH_COUNTS_WORDS = {
    "starting": ("Starting", None),
    "waiting": ("Waiting for sign-in", "warning"),
    "signed_out": ("Signed out", "danger"),
    "backing_off": ("Rate limited", "warning"),
    "live": ("Reading", "ok"),
    "offline": ("Channel off air", None),
}
YOUTUBE_EVENTS_WORDS = {
    "connecting": ("Connecting", "warning"),
    "reading": ("Reading chat", "ok"),
    "paused": ("Paused for quota", "danger"),
    "ended": ("Broadcast ended", None),
    "stopped": ("Stopped", None),
    "error": ("Error", "danger"),
}
YOUTUBE_COUNTS_WORDS = {
    "connecting": ("Connecting", "warning"),
    "waiting": ("Waiting for the broadcast", None),
    "live": ("Reading", "ok"),
    "ended": ("Broadcast ended", None),
    "paused": ("Paused for quota", "danger"),
    "error": ("Error", "danger"),
    "stopped": ("Stopped", None),
}


def _seconds(ms: Any) -> str:
    return f"{max(1, round(ms / 1000))} s" if isinstance(ms, int | float) else ""


def eventsub_line(status: Any) -> Line:
    e = twitch_status(status).get("eventsub")
    if not isinstance(e, dict):
        return Line("Not running")
    text, level = EVENTSUB_WORDS.get(e.get("state"), (str(e.get("state") or "Unknown"), None))
    if e.get("state") == "offline" and e.get("retry_in_ms"):
        text += f" in {_seconds(e['retry_in_ms'])}"
    details = [e.get("message") or ""]
    revoked = _d(e.get("revoked"))
    failed = _d(e.get("failed"))
    if revoked:
        level = "danger"
        details.append("Revoked: " + ", ".join(sorted(revoked)))
    if failed:
        level = "danger" if level != "ok" else "warning"
        details.append("Refused: " + ", ".join(f"{k} ({v})" for k, v in sorted(failed.items())))
    if e.get("state") == "live":
        text += f" · {len(e.get('subscribed') or [])} subscriptions"
    return Line(text, level, " · ".join(d for d in details if d))


def _reader_line(r: Any, words: dict[str, tuple[str, str | None]], idle: str) -> Line:
    if not isinstance(r, dict) or not r:
        return Line(idle)
    state = r.get("state")
    text, level = words.get(state, (str(state or "Unknown"), None))
    if r.get("retry_in_ms"):
        text += f", retrying in {_seconds(r['retry_in_ms'])}"
    return Line(text, level, r.get("error") or r.get("message") or "")


def twitch_counts_line(status: Any) -> Line:
    return _reader_line(twitch_status(status).get("counts"), TWITCH_COUNTS_WORDS, "Not running")


def youtube_events_line(live: Any) -> Line:
    return _reader_line(
        youtube_readers(live)[0], YOUTUBE_EVENTS_WORDS, "Not running (no broadcast)"
    )


def youtube_counts_line(live: Any) -> Line:
    return _reader_line(
        youtube_readers(live)[1], YOUTUBE_COUNTS_WORDS, "Not running (no broadcast)"
    )


def other_line(status: Any, key: str, issue: str) -> Line:
    """A connection the engine doesn't have yet: StreamElements, the relay. Once it reports
    one under ``status.platforms`` (or ``status``) it shows like the others."""
    s = _d(status)
    r = _d(s.get("platforms")).get(key)
    if r is None:
        r = s.get(key)
    if not isinstance(r, dict):
        return Line(f"Not in this engine yet ({issue})")
    state = r.get("state")
    level = {"live": "ok", "connected": "ok", "error": "danger", "signed_out": "danger"}.get(
        state, "warning" if state in ("connecting", "offline", "waiting") else None
    )
    return Line(
        str(state or "Unknown").replace("_", " ").capitalize(), level, r.get("message") or ""
    )


def quota(live: Any) -> dict[str, Any] | None:
    """The YouTube quota ledger, from either reader (they share it)."""
    for r in youtube_readers(live):
        q = r.get("quota")
        if isinstance(q, dict) and isinstance(q.get("budget"), int) and q["budget"] > 0:
            return q
    return None


def quota_text(q: dict[str, Any]) -> tuple[str, str | None]:
    """The gauge's caption and level."""
    used, budget = int(q.get("used") or 0), int(q["budget"])
    pct = used * 100 // budget
    text = f"{used:,} of {budget:,} units ({pct} %)"
    if q.get("cut"):
        return text + f" · cut at {CUT_AT} %: reading paused until the day resets", "danger"
    if q.get("warning"):
        return text + f" · past {WARN_AT} %: reading slows down", "warning"
    return text, None


class QuotaGauge(QWidget):
    """Units used of the day's budget, with the warning and cut marks drawn on it."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.share = 0.0
        self.level: str | None = None
        self.setObjectName("quotaGauge")
        self.setFixedHeight(14)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, share: float, level: str | None) -> None:
        if (share, level) != (self.share, self.level):
            self.share, self.level = share, level
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        radius = current_theme().radius_control
        path = QPainterPath()
        path.addRoundedRect(r, radius, radius)
        p.fillPath(path, color("track"))
        p.setClipPath(path)
        fill = {"danger": "danger", "warning": "warning-border"}.get(self.level or "", "accent")
        p.fillRect(
            QRectF(r.left(), r.top(), r.width() * min(1.0, self.share), r.height()), color(fill)
        )
        p.setClipping(False)
        for mark, key in ((WARN_AT, "warning-border"), (CUT_AT, "danger")):
            x = r.left() + r.width() * mark / 100
            p.fillRect(QRectF(x - 1, r.top(), 2, r.height()), color(key))


class _Row:
    """A caption and a state line, with its detail under it."""

    def __init__(self, grid: QGridLayout, row: int, caption: str, name: str) -> None:
        cap = muted_label(caption)
        cap.setWordWrap(False)
        self.state = _fits(QLabel())
        self.state.setWordWrap(True)
        self.state.setObjectName(f"{name}State")
        self.detail = _fits(muted_label())
        self.detail.setObjectName(f"{name}Detail")
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(cap, row, 0, Qt.AlignmentFlag.AlignTop)
        box = QVBoxLayout()
        box.setSpacing(0)
        box.addWidget(self.state)
        box.addWidget(self.detail)
        grid.addLayout(box, row, 1)

    def show_line(self, line: Line) -> None:
        self.state.setText(line.text)
        paint(self.state, line.level)
        self.detail.setText(line.detail)
        self.detail.setVisible(bool(line.detail))


class _Card(QWidget):
    """One platform: its sign-in, its connections, and the sign-in button."""

    def __init__(self, platform: Platform, connections: tuple[tuple[str, str], ...]) -> None:
        super().__init__()
        self.platform = platform
        self.setObjectName(f"{platform.id}Card")
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)

        head = QHBoxLayout()
        title = QLabel(platform.name)
        f = QFont(title.font())
        f.setBold(True)
        title.setFont(f)
        head.addWidget(title)
        head.addStretch(1)
        self.button = QPushButton("Sign in")
        self.button.setObjectName(f"{platform.id}SignIn")
        self.button.clicked.connect(self._toggle_help)
        head.addWidget(self.button)
        col.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        self.sign_in = _Row(grid, 0, "Sign-in", f"{platform.id}SignIn")
        self.scopes = _fits(muted_label())
        self.scopes.setObjectName(f"{platform.id}Scopes")
        grid.addWidget(self.scopes, 1, 1)
        self.rows: dict[str, _Row] = {}
        for i, (key, caption) in enumerate(connections, start=2):
            self.rows[key] = _Row(grid, i, caption, key)
        col.addLayout(grid)

        self.help = _fits(
            muted_label(
                f"Signing in from the desk isn't in the engine yet ({SIGN_IN_ISSUE}). On the "
                f"engine's machine, run:\n\n    {platform.command}\n\nThe engine keeps the "
                "sign-in in its own keyring; the desk never sees it. This page updates by "
                "itself once it's done."
            )
        )
        self.help.setObjectName(f"{platform.id}SignInHelp")
        self.help.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.help.hide()
        col.addWidget(self.help)

    def _toggle_help(self) -> None:
        self.help.setVisible(not self.help.isVisible())

    def show_sign_in(self, s: SignIn) -> None:
        self.sign_in.show_line(s.line)
        self.scopes.setText(s.scopes)
        self.scopes.setVisible(bool(s.scopes))
        self.button.setVisible(s.button is not None)
        if s.button is not None:
            self.button.setText(s.button)
            self.button.setProperty("cwRole", "accent" if s.button == "Sign in again" else None)
            self.button.style().unpolish(self.button)
            self.button.style().polish(self.button)
        else:
            self.help.hide()


class AccountsPanel(PanelWidget):
    redraw_on = ("status", "live")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        body = QWidget()
        col = self.column(body, spacing=12)

        self.offline = muted_label("Not connected to the engine.")
        col.addWidget(self.offline)

        self.twitch = _Card(PLATFORMS[0], (("eventsub", "EventSub"), ("twitchCounts", "Counts")))
        col.addWidget(self.twitch)

        self.youtube = _Card(
            PLATFORMS[1], (("youtubeEvents", "Chat events"), ("youtubeCounts", "Counts"))
        )
        col.addWidget(self.youtube)
        quota_box = QVBoxLayout()
        quota_box.setSpacing(2)
        self.quota_title = muted_label("API quota today")
        self.quota_gauge = QuotaGauge()
        self.quota_label = _fits(QLabel())
        self.quota_label.setObjectName("quotaLabel")
        self.quota_label.setWordWrap(True)
        for w in (self.quota_title, self.quota_gauge, self.quota_label):
            quota_box.addWidget(w)
        self.youtube.layout().addLayout(quota_box)

        others = QWidget()
        og = QGridLayout(others)
        og.setContentsMargins(0, 0, 0, 0)
        og.setHorizontalSpacing(10)
        og.setColumnStretch(1, 1)
        title = QLabel("Other connections")
        f = QFont(title.font())
        f.setBold(True)
        title.setFont(f)
        og.addWidget(title, 0, 0, 1, 2)
        self.streamelements = _Row(og, 1, "StreamElements", "streamelements")
        self.relay = _Row(og, 2, "Relay", "relay")
        col.addWidget(others)
        col.addStretch(1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.scrolled(body))

        self.poll = QTimer(self)
        self.poll.setInterval(LIVE_POLL_MS)
        self.poll.timeout.connect(self._refresh_live)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.poll.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.poll.stop()

    def _refresh_live(self) -> None:
        if self.engine is not None and self.engine.is_open:
            self.engine.refresh_live()

    def render(self, change: str) -> None:
        connected = self.engine is not None and self.engine.is_open
        self.offline.setVisible(not connected)
        status, live = self.state.get("status"), self.state.get("live")

        self.twitch.show_sign_in(twitch_sign_in(status))
        self.twitch.rows["eventsub"].show_line(eventsub_line(status))
        self.twitch.rows["twitchCounts"].show_line(twitch_counts_line(status))

        self.youtube.show_sign_in(youtube_sign_in(live))
        self.youtube.rows["youtubeEvents"].show_line(youtube_events_line(live))
        self.youtube.rows["youtubeCounts"].show_line(youtube_counts_line(live))
        q = quota(live)
        if q is None:
            self.quota_gauge.set_value(0.0, None)
            self.quota_label.setText("Counted once a YouTube reader runs")
            paint(self.quota_label, None)
        else:
            text, level = quota_text(q)
            self.quota_gauge.set_value(int(q.get("used") or 0) / q["budget"], level)
            day = q.get("day")
            self.quota_label.setText(text + (f" · {day} (Pacific)" if day else ""))
            paint(self.quota_label, level)

        self.streamelements.show_line(
            other_line(status, "streamelements", "castwright/castwright#227")
        )
        self.relay.show_line(other_line(status, "relay", "castwright/castwright#243"))
