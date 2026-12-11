"""Accounts (booth#43): each platform's sign-in, its connections, and YouTube's quota.

- **Twitch:** signed in or not, and whether the sign-in has the event scopes
  (``status.platforms.twitch``: ``events`` is ``ready``, ``sign_in_again`` with the missing
  scopes, or ``unknown``). Its connections are EventSub (``platforms.twitch.eventsub``) and
  the counts reader (``platforms.twitch.counts``).
- **YouTube:** signed in or not, the channel and the granted scopes
  (``status.platforms.youtube``, castwright/castwright#272). Its connections are the live chat
  events reader and the counts reader, which ride along with ``/live`` as ``youtube_events``
  and ``youtube_counts``, and the day's API quota they share: units used of the budget, with
  the 70 % warning and the 90 % cut marked on the gauge.
- **StreamElements** (booth#68): signed in or not, the socket to StreamElements
  (``status.platforms.streamelements``, castwright/castwright#227), and the tips, test tips
  and ignored events it has seen. There's no sign-in from the booth: the token is pasted on
  the engine's machine with ``castwright-engine streamelements-login``, so the card says
  that instead of offering a button.
- **Streamlabs** (booth#96): the same card, from ``status.platforms.streamlabs``
  (castwright/castwright#433), signed in on the engine's machine with ``castwright-engine
  streamlabs-login``. Streamlabs has no channel id to show, and it relays more than Twitch, so
  its ignored events are just "relayed events".
- The **relay**: shown once the engine reports it (castwright/castwright#243); until then it
  says so.

``/live`` only comes as an event when going live changes, so while this panel is on screen it
asks for it again every :data:`LIVE_POLL_MS`.

Signing in (castwright/castwright#270, #272): each platform's **Sign in** asks the engine for
a device code (``accounts.sign-in``) and shows it large, with the page to enter it on, a
countdown and **Cancel** (``accounts.cancel``). Twitch's code goes in at twitch.tv/activate,
YouTube's at google.com/device (Google's flow for "TVs and Limited Input devices"). Every booth
follows the ``accounts`` events, so they all show the same code and all close it when the
sign-in ends; a booth that connects mid-sign-in finds the code in
``status.platforms.<platform>.sign_in``. When the engine refuses (no client set up, say), its
message shows as it is: it says what to set up. The booth never sees or stores a platform
token.
"""

from __future__ import annotations

import html
import time
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QPainter, QPainterPath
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
#: How often the code screen's countdown ticks.
COUNTDOWN_MS = 1000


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
    #: Who the code is entered with, and who declines it: Twitch, or Google for YouTube.
    authority: str


PLATFORMS = (
    Platform("twitch", "Twitch", "Twitch"),
    Platform("youtube", "YouTube", "Google"),
)
#: Signed in on the engine's machine only, so it isn't in :data:`PLATFORMS`.
STREAMELEMENTS = Platform("streamelements", "StreamElements", "StreamElements")
STREAMLABS = Platform("streamlabs", "Streamlabs", "Streamlabs")
PLATFORM = {p.id: p for p in PLATFORMS}


def _fits(label: QLabel) -> QLabel:
    """Lets a wrapped label shrink to the dock: a long command or scope name wraps or is cut
    rather than pushing the whole panel wider than the dock."""
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(1)
    return label


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def platform_status(status: Any, platform: str) -> dict[str, Any]:
    return _d(_d(_d(status).get("platforms")).get(platform))


def twitch_status(status: Any) -> dict[str, Any]:
    return platform_status(status, "twitch")


def _strings(v: Any) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _scopes_text(granted: list[str], missing: list[str]) -> str:
    parts = []
    if missing:
        parts.append("Missing: " + ", ".join(missing))
    if granted:
        parts.append("Granted: " + ", ".join(granted))
    return "\n".join(parts)


def twitch_sign_in(status: Any) -> SignIn:
    """Twitch's sign-in, from ``status.platforms.twitch``: ``signed_in``, ``account`` and the
    granted ``scopes`` (engines with castwright/castwright#270), and ``events`` with the
    ``missing_scopes``."""
    t = twitch_status(status)
    events = t.get("events")
    eventsub = _d(t.get("eventsub"))
    counts = _d(t.get("counts"))
    account = t.get("account") if isinstance(t.get("account"), str) else None
    granted = _strings(t.get("scopes"))
    signed_in_as = f"Signed in as {account}" if account else "Signed in"
    if events == "ready":
        scopes = _scopes_text(granted, []) or "Has every event scope"
        return SignIn(Line(signed_in_as, "ok"), scopes)
    if events == "sign_in_again":
        return SignIn(
            # The message says what EventSub says just below; the scopes line is enough here.
            Line(f"Sign in again ({account})" if account else "Sign in again", "warning"),
            _scopes_text(granted, _strings(t.get("missing_scopes"))),
            "Sign in again",
        )
    if events == "unknown":
        return SignIn(
            Line(signed_in_as + ", scopes unchecked", "warning", t.get("message") or ""),
            _scopes_text(granted, []),
            "Sign in again",
        )
    if counts.get("state") == "signed_out":
        return SignIn(
            Line("Twitch refused the sign-in", "danger", counts.get("message") or ""),
            "",
            "Sign in again",
        )
    if (
        t.get("signed_in") is False
        or eventsub.get("state") == "waiting"
        or counts.get("state") == "waiting"
    ):
        why = eventsub.get("message") or counts.get("message") or ""
        return SignIn(Line("Not signed in", "warning", why), "", "Sign in")
    if t.get("signed_in") is True:
        # Stored, but the engine hasn't connected with it yet.
        return SignIn(Line(signed_in_as, "ok"), _scopes_text(granted, []), "Sign in again")
    if not t:
        return SignIn(Line("Not reported by this engine"), "", None)
    return SignIn(Line("Checking…"), "", None)


RESULT_WORDS = {
    "expired": ("The code ran out before anyone entered it. Sign in to get a new one.", "warning"),
    "denied": ("The sign-in was declined on {authority}.", "danger"),
    "cancelled": ("Sign-in cancelled.", None),
    "error": ("Sign-in failed", "danger"),
}


def sign_in_result_line(result: Any, platform: str = "twitch") -> Line | None:
    """How the last sign-in ended, from the ``accounts`` event. YouTube's ``account`` is the
    channel's title."""
    r = _d(result)
    state = r.get("state")
    if not state:
        return None
    if state == "signed_in":
        who = r.get("account")
        return Line(f"Signed in as {who}." if who else "Signed in.", "ok")
    text, level = RESULT_WORDS.get(state, ("Sign-in failed", "danger"))
    text = text.format(authority=PLATFORM[platform].authority if platform in PLATFORM else "")
    message = r.get("message") or ""
    if state == "error" and message:
        return Line(f"{text}: {message}", level)
    return Line(text, level, "" if state in ("cancelled", "expired") else message)


def countdown(seconds: float) -> str:
    """``29:41`` left on a code."""
    s = max(0, int(seconds + 0.999))
    return f"{s // 60}:{s % 60:02d}"


def youtube_readers(live: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The YouTube events and counts readers' status, from ``/live`` (empty when not
    running)."""
    lv = _d(live)
    return _d(lv.get("youtube_events")), _d(lv.get("youtube_counts"))


def _signed_out(message: Any) -> bool:
    return isinstance(message, str) and "youtube-login" in message


def youtube_status(status: Any) -> dict[str, Any]:
    return platform_status(status, "youtube")


def youtube_sign_in(status: Any, live: Any = None) -> SignIn:
    """YouTube's sign-in, from ``status.platforms.youtube`` (castwright/castwright#272):
    ``signed_in``, ``account`` (the channel's title), ``channel`` (its id) and the granted
    ``scopes``. The readers have the last word when they say the sign-in stopped working.
    An engine from before #272 doesn't report it, so then it comes from the readers alone,
    once a broadcast has them running."""
    y = youtube_status(status)
    if y.get("disabled"):
        return SignIn(Line("Off on this engine", None, y.get("message") or ""), "", None)
    ev, counts = youtube_readers(live)
    for r in (ev, counts):
        why = r.get("error") or r.get("message")
        if _signed_out(why):
            again = "again" in why or "unreadable" in why or y.get("signed_in") is True
            return SignIn(
                Line("Sign in again" if again else "Not signed in", "danger", why),
                "",
                "Sign in again" if again else "Sign in",
            )
    if "signed_in" in y:
        account = y.get("account") if isinstance(y.get("account"), str) else None
        channel = y.get("channel") if isinstance(y.get("channel"), str) else ""
        granted = _scopes_text(_strings(y.get("scopes")), [])
        if y.get("signed_in") is True:
            if account:
                return SignIn(
                    Line(f"Signed in as {account}", "ok", f"Channel {channel}" if channel else ""),
                    granted,
                )
            # Stored, but the engine couldn't look the channel up (YouTube unreachable).
            return SignIn(Line("Signed in", "ok"), granted, "Sign in again")
        if y.get("signed_in") is False:
            return SignIn(Line("Not signed in", "warning"), "", "Sign in")
        return SignIn(Line("Checking…"), "", None)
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


SOCKET_WORDS = {
    "waiting": ("Waiting for a token", "warning"),
    "connecting": ("Connecting", "warning"),
    "live": ("Connected", "ok"),
    "offline": ("Reconnecting", "warning"),
    "off": ("Off", None),
}


@dataclass(frozen=True)
class TipSocket:
    """A tip service the engine reads over its own socket, signed in on the engine's machine:
    StreamElements or Streamlabs. Its card reads ``status.platforms.<platform.id>``."""

    platform: Platform
    #: The command that stores its token, on the engine's machine.
    login: str
    #: The engine issue that added it, for an engine from before.
    issue: str
    #: What its ignored events are, one and many.
    ignored: tuple[str, str]


SE = TipSocket(
    STREAMELEMENTS,
    "castwright-engine streamelements-login",
    "castwright/castwright#227",
    ("relayed Twitch event", "relayed Twitch events"),
)
SL = TipSocket(
    STREAMLABS,
    "castwright-engine streamlabs-login",
    "castwright/castwright#433",
    ("relayed event", "relayed events"),
)


def tip_socket_sign_in(src: TipSocket, status: Any) -> SignIn:
    """The sign-in, from ``status.platforms.<id>``: ``signed_in`` says a token is stored;
    ``state: waiting`` with one stored means the service refused it. It never has a button:
    the token goes in on the engine's machine."""
    s = platform_status(status, src.platform.id)
    if not s:
        return SignIn(Line("Not reported by this engine", None, f"Needs {src.issue}"))
    if s.get("disabled") or s.get("state") == "off":
        return SignIn(Line("Off on this engine", None, s.get("message") or ""))
    how = f"Sign in on the engine's machine: {src.login}"
    if s.get("signed_in") is not True:
        return SignIn(Line("Not signed in", "warning", how))
    if s.get("state") == "waiting":
        why = s.get("message") or ""
        again = f"Store a new token on the engine's machine: {src.login}"
        return SignIn(
            Line(
                f"{src.platform.name} refused the token",
                "danger",
                f"{why}\n{again}" if why else again,
            )
        )
    channel = s.get("channel") if isinstance(s.get("channel"), str) else ""
    return SignIn(Line("Signed in", "ok", f"Channel {channel}" if channel else ""))


def tip_socket_line(src: TipSocket, status: Any) -> Line:
    s = platform_status(status, src.platform.id)
    if not s:
        return Line("Not running")
    state = s.get("state")
    text, level = SOCKET_WORDS.get(state, (str(state or "Unknown"), None))
    if state == "offline" and s.get("retry_in_ms"):
        text += f" in {_seconds(s['retry_in_ms'])}"
    details = []
    if state != "waiting":
        # A waiting socket's message is the sign-in's: it's said once, there.
        details.append(s.get("message") or "")
    restarts = s.get("restarts")
    if isinstance(restarts, int) and restarts > 0:
        details.append(f"{restarts} reconnect" + ("" if restarts == 1 else "s"))
    return Line(text, level, " · ".join(d for d in details if d))


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def tip_socket_tips_line(src: TipSocket, status: Any) -> Line:
    """Tips kept, test tips and relayed events ignored, since the engine started."""
    s = platform_status(status, src.platform.id)
    if not s or s.get("state") == "off" or s.get("disabled"):
        return Line("None")

    def n(key: str) -> int:
        v = s.get(key)
        return v if isinstance(v, int) else 0

    text = _count(n("tips"), "tip", "tips") + " · " + _count(n("tests"), "test", "tests")
    ignored = n("ignored")
    detail = f"{_count(ignored, *src.ignored)} ignored" if ignored else ""
    return Line(text, None, detail)


def other_line(status: Any, key: str, issue: str) -> Line:
    """A connection the engine doesn't have yet: the relay. Once it reports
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


class _CodeScreen(QWidget):
    """A waiting device code: the code in large letters, the page to enter it on, how long
    it has left, and Cancel."""

    def __init__(self, platform: Platform) -> None:
        super().__init__()
        self.setObjectName(f"{platform.id}Code")
        self.deadline = 0.0
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 6, 0, 6)
        col.setSpacing(4)
        col.addWidget(_fits(muted_label(f"Enter this code on {platform.authority}:")))
        self.code = QLabel()
        self.code.setObjectName(f"{platform.id}UserCode")
        f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        f.setPointSize(max(24, QFont().pointSize() * 2))
        f.setBold(True)
        self.code.setFont(f)
        self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.code)
        self.link = _fits(QLabel())
        self.link.setObjectName(f"{platform.id}VerifyLink")
        self.link.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.link.setTextFormat(Qt.TextFormat.RichText)
        self.link.setOpenExternalLinks(True)
        col.addWidget(self.link)
        row = QHBoxLayout()
        self.left = muted_label()
        self.left.setObjectName(f"{platform.id}Countdown")
        row.addWidget(self.left)
        row.addStretch(1)
        self.cancel = QPushButton("Cancel")
        self.cancel.setObjectName(f"{platform.id}Cancel")
        row.addWidget(self.cancel)
        col.addLayout(row)

    def show_code(self, waiting: dict[str, Any]) -> None:
        self.code.setText(waiting["user_code"])
        uri = html.escape(waiting["verification_uri"], quote=True)
        self.link.setText(f'<a href="{uri}">Open {html.escape(waiting["verification_uri"])}</a>')
        self.deadline = waiting["deadline"]
        self.tick()

    def tick(self) -> None:
        left = self.deadline - time.monotonic()
        self.left.setText(f"Expires in {countdown(left)}" if left > 0 else "Code expired")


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
        head.addWidget(self.button)
        col.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        self.sign_in = _Row(grid, 0, "Sign-in", f"{platform.id}SignIn")
        self.scopes = _fits(muted_label())
        self.scopes.setObjectName(f"{platform.id}Scopes")
        self.scopes.setWordWrap(True)
        grid.addWidget(self.scopes, 1, 1)
        self.rows: dict[str, _Row] = {}
        for i, (key, caption) in enumerate(connections, start=2):
            self.rows[key] = _Row(grid, i, caption, key)
        col.addLayout(grid)

        self.code = _CodeScreen(platform)
        self.code.hide()
        col.addWidget(self.code)
        self.result = _fits(QLabel())
        self.result.setObjectName(f"{platform.id}SignInResult")
        self.result.setWordWrap(True)
        # The engine's refusals can run to a paragraph (YouTube's says what to set up in
        # Google Cloud): let the wrapped lines take the height they need.
        policy = self.result.sizePolicy()
        policy.setHeightForWidth(True)
        self.result.setSizePolicy(policy)
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result.hide()
        col.addWidget(self.result)

    def show_sign_in(self, s: SignIn, waiting: dict[str, Any] | None = None) -> None:
        self.sign_in.show_line(s.line)
        self.scopes.setText(s.scopes)
        self.scopes.setVisible(bool(s.scopes))
        if waiting is not None:
            self.code.show_code(waiting)
        self.code.setVisible(waiting is not None)
        # No second Sign in while a code waits: Cancel is the way out.
        self.button.setVisible(s.button is not None and waiting is None)
        if s.button is not None:
            self.button.setText(s.button)
            self.button.setProperty("cwRole", "accent" if s.button == "Sign in again" else None)
            self.button.style().unpolish(self.button)
            self.button.style().polish(self.button)

    def show_result(self, line: Line | None) -> None:
        self.result.setVisible(line is not None)
        if line is not None:
            self.result.setText(line.text + (f"\n{line.detail}" if line.detail else ""))
            paint(self.result, line.level)


class AccountsPanel(PanelWidget):
    redraw_on = ("status", "live", "accounts")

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
        self.cards = (self.twitch, self.youtube)
        for card in self.cards:
            pid = card.platform.id
            card.button.clicked.connect(lambda _=False, pid=pid: self._sign_in(pid))
            card.code.cancel.clicked.connect(lambda _=False, pid=pid: self._cancel(pid))
        # A sign-in call's own failure, by platform: no client set up (Twitch's client ID, or
        # YouTube's "TVs and Limited Input devices" client), or no code handed out. The
        # engine's message says what to do, so it shows as it is.
        self.call_error: dict[str, str] = {}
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
        self.streamelements = _Card(
            STREAMELEMENTS, (("seSocket", "Socket"), ("seTips", "Since start"))
        )
        col.addWidget(self.streamelements)
        self.streamlabs = _Card(STREAMLABS, (("slSocket", "Socket"), ("slTips", "Since start")))
        col.addWidget(self.streamlabs)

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
        self.relay = _Row(og, 1, "Relay", "relay")
        col.addWidget(others)
        col.addStretch(1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.scrolled(body))

        self.poll = QTimer(self)
        self.poll.setInterval(LIVE_POLL_MS)
        self.poll.timeout.connect(self._refresh_live)
        self.ticker = QTimer(self)
        self.ticker.setInterval(COUNTDOWN_MS)
        for card in self.cards:
            self.ticker.timeout.connect(card.code.tick)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.poll.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.poll.stop()

    def _sign_in(self, platform: str) -> None:
        if self.engine is None or not self.engine.is_open:
            return
        self.call_error.pop(platform, None)
        self.engine.state["sign_in_result"].pop(platform, None)
        self.render("accounts")

        def failed(why: str) -> None:
            self.call_error[platform] = why
            self.render("accounts")

        self.engine.sign_in(platform, err=failed)

    def _cancel(self, platform: str) -> None:
        if self.engine is None or not self.engine.is_open:
            return

        def failed(why: str) -> None:
            self.call_error[platform] = f"Couldn't cancel: {why}"
            self.render("accounts")

        self.engine.cancel_sign_in(platform, err=failed)

    def _refresh_live(self) -> None:
        if self.engine is not None and self.engine.is_open:
            self.engine.refresh_live()

    def render(self, change: str) -> None:
        connected = self.engine is not None and self.engine.is_open
        self.offline.setVisible(not connected)
        status, live = self.state.get("status"), self.state.get("live")

        sign_ins = {
            "twitch": twitch_sign_in(status),
            "youtube": youtube_sign_in(status, live),
        }
        any_waiting = False
        for card in self.cards:
            pid = card.platform.id
            waiting = _d(self.state.get("sign_in")).get(pid) if connected else None
            card.show_sign_in(sign_ins[pid], waiting)
            result = sign_in_result_line(_d(self.state.get("sign_in_result")).get(pid), pid)
            if pid in self.call_error:
                result = Line(self.call_error[pid], "danger")
            card.show_result(result if waiting is None else None)
            any_waiting = any_waiting or waiting is not None
        if any_waiting:
            self.ticker.start()
        else:
            self.ticker.stop()
        self.twitch.rows["eventsub"].show_line(eventsub_line(status))
        self.twitch.rows["twitchCounts"].show_line(twitch_counts_line(status))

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

        self.streamelements.show_sign_in(tip_socket_sign_in(SE, status))
        self.streamelements.rows["seSocket"].show_line(tip_socket_line(SE, status))
        self.streamelements.rows["seTips"].show_line(tip_socket_tips_line(SE, status))
        self.streamlabs.show_sign_in(tip_socket_sign_in(SL, status))
        self.streamlabs.rows["slSocket"].show_line(tip_socket_line(SL, status))
        self.streamlabs.rows["slTips"].show_line(tip_socket_tips_line(SL, status))
        self.relay.show_line(other_line(status, "relay", "castwright/castwright#243"))
