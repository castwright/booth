"""What the top bar offers while live, besides ending: the stream marker and YouTube's
waiting screen.

**Marker** (castwright/castwright#687, ``markers.add``): saves this moment of the stream for
clips and VOD chapters, and asks Twitch for a marker of its own. An optional note goes with it
(Twitch's limit, 140 characters). The button and its shortcut (:data:`MARKER_SHORTCUT`) only
work on air: off air there's no stream to mark, and the engine answers 409. What the engine
says comes back under the bar plainly: where it marked, and Twitch's part, or why it couldn't.
A press from the booth never waits on the ``!clip`` cooldown — the engine skips it for the
person at the desk.

**YouTube's waiting screen** (booth#116, castwright/castwright#512): YouTube viewers can sit
on the waiting screen while Twitch is live. ``live.get``'s ``youtube[]`` says so per
destination; a row that isn't ``live`` shows the engine's ``detail`` (or ``error``) with
**Go live on YouTube**, which calls ``live.youtube-retry`` and shows what it did per
destination. The engine doesn't push each of its polls to YouTube, so the booth asks for
``/live`` every :data:`YOUTUBE_POLL_MS` while a destination is still on its way, and stops
once they're all live.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .engine import Engine

#: Drops a marker from anywhere in the booth (Cmd+Shift+M on macOS).
MARKER_SHORTCUT = "Ctrl+Shift+M"
#: Twitch's limit on a marker's description, which the engine keeps to.
NOTE_MAX = 140
#: How often ``/live`` is asked for while a YouTube destination is still on its way.
YOUTUBE_POLL_MS = 5000

DANGER = "#f85149"
WARNING = "#d29922"

#: What Twitch's part of a marker says, by its ``twitch.state``.
TWITCH = {
    "created": "Twitch marked it too.",
    "missing_scope": "No Twitch marker: sign in to Twitch again so it can make them.",
    "not_live": "No Twitch marker: Twitch has no live stream to mark.",
    "not_signed_in": "No Twitch marker: Twitch isn't signed in.",
    "off": "No Twitch marker: platforms are off on this engine.",
    "failed": "No Twitch marker: {message}",
}

#: The YouTube states that still need watching: the engine moves them on its own.
ON_ITS_WAY = ("preparing", "waiting")


def stream_time(ms: Any) -> str:
    """``offset_ms`` as ``h:mm:ss``."""
    s = max(0, int(ms) // 1000) if isinstance(ms, int) and not isinstance(ms, bool) else 0
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def marker_text(m: dict[str, Any]) -> str:
    """``Marked at 0:42:10 — the cap blew. Twitch marked it too.``"""
    out = f"Marked at {stream_time(m.get('offset_ms'))}"
    note = m.get("note")
    if isinstance(note, str) and note:
        out += f": {note}"
    out += "."
    tw = m.get("twitch")
    if isinstance(tw, dict) and tw.get("state") in TWITCH:
        msg = tw.get("message") or "Twitch refused"
        out += " " + TWITCH[tw["state"]].format(message=msg)
    return out


def _live(engine: Engine | None) -> dict[str, Any] | None:
    live = engine.state.get("live") if engine is not None else None
    return live if isinstance(live, dict) else None


def on_air(engine: Engine | None) -> bool:
    live = _live(engine)
    return bool(engine and engine.is_open and live and live.get("live"))


class MarkerControls(QWidget):
    """The note and the **Marker** button, with what the last press got under the bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("marker-controls")
        self.engine: Engine | None = None
        self.busy = False

        self.note = QLineEdit()
        self.note.setObjectName("marker-note")
        self.note.setPlaceholderText("Marker note (optional)")
        self.note.setAccessibleName("Marker note, optional")
        self.note.setMaxLength(NOTE_MAX)
        self.note.setClearButtonEnabled(True)
        self.note.returnPressed.connect(self.drop)
        self.button = QPushButton("Marker")
        self.button.setObjectName("marker")
        keys = QKeySequence(MARKER_SHORTCUT).toString(QKeySequence.SequenceFormat.NativeText)
        self.button.setToolTip(f"Mark this moment of the stream ({keys})")
        self.button.clicked.connect(self.drop)
        self.shortcut = QShortcut(QKeySequence(MARKER_SHORTCUT), self)
        self.shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.shortcut.activated.connect(self.drop)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.note)
        row.addWidget(self.button)

        #: What the last press got; the top bar shows it under the bar.
        self.result = QLabel()
        self.result.setObjectName("marker-result")
        self.result.setWordWrap(True)
        self.result.hide()
        self._shown: Any = None
        self.render()

    def set_engine(self, engine: Engine | None) -> None:
        self.engine = engine
        self.busy = False
        self._shown = None
        self.result.hide()
        self.render()

    def on_change(self, change: str) -> None:
        if change in ("all", "phase", "live"):
            self.render()
        if change == "marker":
            self._take_event()

    def render(self) -> None:
        up = on_air(self.engine)
        self.button.setEnabled(up and not self.busy)
        self.note.setEnabled(up)
        self.button.setText("Marking…" if self.busy else "Marker")
        if not up and not self.busy:
            self.button.setToolTip(
                "Markers need the stream on air"
                if self.engine is not None and self.engine.is_open
                else "Not connected"
            )
        else:
            keys = QKeySequence(MARKER_SHORTCUT).toString(QKeySequence.SequenceFormat.NativeText)
            self.button.setToolTip(f"Mark this moment of the stream ({keys})")

    def drop(self) -> None:
        """``markers.add`` with the note, if any. Does nothing off air or mid-press."""
        e = self.engine
        if e is None or self.busy or not on_air(e):
            return
        note = self.note.text().strip() or None
        self.busy = True
        self.render()

        def done(r: Any) -> None:
            self.busy = False
            m = r.get("marker") if isinstance(r, dict) else None
            if isinstance(m, dict):
                self._show(m)
                self.note.clear()
            self.render()

        def failed(why: str) -> None:
            self.busy = False
            self._say(f"Couldn't mark it: {why}", DANGER)
            self.render()

        e.add_marker(note, ok=done, err=failed)

    def _show(self, m: dict[str, Any]) -> None:
        self._shown = m.get("id")
        tw = m.get("twitch")
        ok = not isinstance(tw, dict) or tw.get("state") in (None, "created")
        self._say(marker_text(m), "" if ok else WARNING)

    def _take_event(self) -> None:
        """The ``marker`` event comes again once Twitch answers: update the line this booth
        shows. Markers from elsewhere (a deck key, ``!clip``) leave it alone."""
        m = self.engine.state.get("marker") if self.engine is not None else None
        if isinstance(m, dict) and self._shown is not None and m.get("id") == self._shown:
            self._show(m)

    def _say(self, text: str, colour: str) -> None:
        self.result.setText(text)
        self.result.setStyleSheet(f"color: {colour};" if colour else "")
        self.result.setVisible(bool(text))


def youtube_entries(live: dict[str, Any] | None) -> list[dict[str, Any]]:
    """``live.get``'s ``youtube[]`` entries, while live."""
    if not live or not live.get("live"):
        return []
    return [e for e in live.get("youtube") or [] if isinstance(e, dict)]


def youtube_why(e: dict[str, Any]) -> str:
    """Why YouTube viewers can't see the stream yet, in the engine's words when it has some."""
    state = e.get("state")
    if state == "waiting":
        return str(
            e.get("detail")
            or e.get("error")
            or "YouTube is getting the video, but the broadcast isn't live yet."
        )
    if state == "error":
        return str(e.get("error") or e.get("detail") or "YouTube failed.")
    if state == "preparing":
        return "Setting up the YouTube broadcast…"
    return str(e.get("error") or f"The YouTube broadcast is {state}.")


def youtube_details(e: dict[str, Any]) -> str:
    """The engine's ``on_air`` progress, a line each, for the row's tooltip."""
    p = e.get("on_air")
    if not isinstance(p, dict):
        return ""
    lines = []
    if p.get("life_cycle"):
        lines.append(f"Broadcast: {p['life_cycle']}")
    if p.get("stream"):
        lines.append(f"Stream: {p['stream']}")
    lines.append("Receiving video" if p.get("receiving") else "Not receiving video yet")
    if p.get("health"):
        lines.append(f"Health: {p['health']}")
    lines.extend(f"Issue: {i}" for i in p.get("issues") or [] if isinstance(i, str))
    if isinstance(p.get("attempts"), int):
        lines.append(f"Attempts to go live: {p['attempts']}")
    refused = p.get("refused")
    if isinstance(refused, dict):
        lines.append(f"YouTube said: {refused.get('message') or refused.get('reason')}")
    if p.get("read_error"):
        lines.append(f"Couldn't read the status: {p['read_error']}")
    return "\n".join(lines)


def retry_lines(r: Any) -> dict[str, str]:
    """``live.youtube-retry``'s reply as ``{output: what it did}``; ``""`` for all of them
    when it started over."""
    if not isinstance(r, dict):
        return {}
    if r.get("restarted"):
        return {"": "Started over: finding the YouTube broadcast again."}
    out = {}
    for d in r.get("youtube") or []:
        if isinstance(d, dict) and isinstance(d.get("output"), str):
            out[d["output"]] = str(d.get("result") or "")
    return out


class YouTubeWaiting(QWidget):
    """A line per YouTube destination that isn't on air while the stream is, and **Go live
    on YouTube**. Hidden when there's nothing to say."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("youtube-waiting")
        self.engine: Engine | None = None
        self.busy = False
        #: What the last retry said, by output (``""``: about all of them).
        self.results: dict[str, str] = {}
        self.error = ""

        self.heading = QLabel()
        self.heading.setObjectName("youtube-waiting-heading")
        self.heading.setWordWrap(True)
        self.heading.setStyleSheet(f"color: {WARNING}; font-weight: bold;")
        self.retry = QPushButton("Go live on YouTube")
        self.retry.setObjectName("youtube-retry")
        self.retry.setToolTip("Ask YouTube again now to put the broadcast on air")
        self.retry.clicked.connect(self.try_again)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.heading, 1)
        head.addWidget(self.retry)

        self.rows_host = QWidget()
        self.rows = QVBoxLayout(self.rows_host)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(2)
        #: The rows shown, for tests.
        self.lines: list[QLabel] = []

        col = QVBoxLayout(self)
        col.setContentsMargins(12, 0, 12, 6)
        col.setSpacing(2)
        col.addLayout(head)
        col.addWidget(self.rows_host)

        self.poll = QTimer(self)
        self.poll.setInterval(YOUTUBE_POLL_MS)
        self.poll.timeout.connect(self._refresh)
        self.render()

    def set_engine(self, engine: Engine | None) -> None:
        self.engine = engine
        self.busy = False
        self.results = {}
        self.error = ""
        self.render()

    def on_change(self, change: str) -> None:
        if change in ("all", "phase", "live"):
            self.render()

    def waiting(self) -> list[dict[str, Any]]:
        """The YouTube destinations viewers can't see the stream on, while live."""
        if self.engine is None or not self.engine.is_open:
            return []
        return [e for e in youtube_entries(_live(self.engine)) if e.get("state") != "live"]

    def render(self) -> None:
        entries = self.waiting()
        if not on_air(self.engine):
            self.results = {}
            self.error = ""
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.lines = []
        many = len(youtube_entries(_live(self.engine))) > 1
        for e in entries:
            output = str(e.get("output") or "")
            name = f"YouTube ({output})" if many and output else "YouTube"
            text = f"{name}: {youtube_why(e)}"
            said = self.results.get(output) or self.results.get("")
            if said:
                text += f" — retry: {said}"
            row = QLabel(f"• {text}")
            row.setWordWrap(True)
            row.setObjectName(f"youtube-waiting-{e.get('state')}")
            row.setStyleSheet(f"color: {DANGER if e.get('state') == 'error' else WARNING};")
            row.setToolTip(youtube_details(e))
            self.rows.addWidget(row)
            self.lines.append(row)
        if self.error:
            row = QLabel(f"Couldn't retry: {self.error}")
            row.setObjectName("youtube-retry-error")
            row.setWordWrap(True)
            row.setStyleSheet(f"color: {DANGER};")
            self.rows.addWidget(row)
            self.lines.append(row)
        on_screen = any(e.get("state") == "waiting" for e in entries)
        self.heading.setText(
            "YouTube viewers are on the waiting screen."
            if on_screen
            else "YouTube viewers can't see the stream."
        )
        self.retry.setEnabled(bool(entries) and not self.busy)
        self.retry.setText("Asking YouTube…" if self.busy else "Go live on YouTube")
        self.setVisible(bool(entries))
        if any(e.get("state") in ON_ITS_WAY for e in entries):
            if not self.poll.isActive():
                self.poll.start()
        else:
            self.poll.stop()

    def _refresh(self) -> None:
        if self.engine is not None and self.engine.is_open:
            self.engine.refresh_live()

    def try_again(self) -> None:
        """``live.youtube-retry``, then what it did beside each row."""
        e = self.engine
        if e is None or self.busy or not self.waiting():
            return
        self.busy = True
        self.error = ""
        self.render()

        def done(r: Any) -> None:
            self.busy = False
            self.results = retry_lines(r)
            self.render()

        def failed(why: str) -> None:
            self.busy = False
            self.results = {}
            self.error = str(why)
            self.render()

        e.retry_youtube(ok=done, err=failed)
