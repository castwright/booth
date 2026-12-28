"""Radio (castwright/castwright#857): the engine's audio-only streams to Icecast and SHOUTcast,
one row per ``[[radio]]``.

Each row has the server, the codec and bitrate, the state (Disconnected, Connecting, Live,
Reconnecting with its retry count, or Error with the engine's message), listeners, uptime,
bytes sent and Now Playing. **Start** and **Stop** run that radio on its own, so a radio-only
show needs no video stream. **Send** pushes the Now Playing line to the server while it's live.

The list comes from ``GET /radio`` on connect, then each ``radio`` event carries one output's
whole status. That event only comes on a change of state, listeners or Now Playing, so while
one is on air the uptime counts on here every second and the list is read again every few
seconds for the bytes sent. An engine with no radios (or one too old to have them) gets no
Radio dock at all: the window hides it (:func:`has_radios`).
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .base import PanelWidget, muted_label
from .format import clock, data_size
from .health import Pill

#: The engine's longest Now Playing line, in characters.
MAX_SONG = 512
#: How often a live radio's uptime counts on, and every how many ticks the list is read again.
TICK_MS = 1000
REFRESH_TICKS = 5

STATE_WORDS = {
    "disconnected": "Disconnected",
    "connecting": "Connecting",
    "live": "Live",
    "reconnecting": "Reconnecting",
    "error": "Error",
}
STATE_COLORS = {
    "live": ("ok", "ok-soft"),
    "connecting": ("warning", "warning-soft"),
    "reconnecting": ("warning", "warning-soft"),
    "error": ("danger", "danger-soft"),
}
#: The states a Stop button goes with: the engine is working on it, or on air.
RUNNING = ("connecting", "live", "reconnecting")
CODECS = {"mp3": "MP3", "opus": "Opus", "vorbis": "Vorbis"}

NO_ENGINE = "Not connected."
LOADING = "Asking the engine for its radio outputs…"


def has_radios(state: dict[str, Any]) -> bool | None:
    """Whether the engine has radio outputs: None until it's answered."""
    radios = state.get("radios")
    return None if radios is None else bool(radios)


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def state_text(r: dict[str, Any]) -> str:
    """The pill's words: ``Reconnecting (try 3)`` counts the failed tries."""
    state = r.get("state") or "disconnected"
    words = STATE_WORDS.get(state, str(state))
    retries = _int(r.get("retries")) or 0
    if state == "reconnecting" and retries:
        return f"{words} (try {retries})"
    return words


def where_text(r: dict[str, Any]) -> str:
    """``radio.example.net:8443/live · Icecast · TLS · MP3 192 kbps``."""
    bits = [str(r.get("server") or "?")]
    protocol = r.get("protocol")
    if protocol:
        bits.append({"icecast": "Icecast", "shoutcast": "SHOUTcast"}.get(protocol, protocol))
    if r.get("tls"):
        bits.append("TLS")
    codec = CODECS.get(r.get("codec") or "", str(r.get("codec") or "?"))
    rate = _int(r.get("bitrate_kbps"))
    bits.append(f"{codec} {rate} kbps" if rate else codec)
    return " · ".join(bits)


def uptime(r: dict[str, Any], now: float) -> float | None:
    """Seconds on air, counted on from when the status came. None when it isn't live."""
    up = r.get("uptime_s")
    if r.get("state") != "live" or not isinstance(up, (int, float)) or isinstance(up, bool):
        return None
    heard = r.get("heard_at")
    since = now - heard if isinstance(heard, (int, float)) else 0.0
    return up + max(0.0, since)


def numbers_text(r: dict[str, Any], now: float) -> str:
    """``12 listeners · up 1:02:05 · 14.2 MB sent``, leaving out what isn't known."""
    bits = []
    n = _int(r.get("listeners"))
    if n is not None:
        bits.append(f"{n:,} listener{'' if n == 1 else 's'}")
    up = uptime(r, now)
    if up is not None:
        bits.append(f"up {clock(up)}")
    sent = _int(r.get("bytes_sent"))
    if sent:
        bits.append(f"{data_size(sent)} sent")
    return " · ".join(bits)


def why_text(r: dict[str, Any]) -> str:
    """The engine's last error, while it's in error or trying again."""
    err = r.get("error")
    if r.get("state") in ("error", "reconnecting") and isinstance(err, str) and err:
        return err
    return ""


class RadioPill(Pill):
    words = STATE_WORDS
    colors = STATE_COLORS
    blank = "Disconnected"

    def show_radio(self, r: dict[str, Any]) -> None:
        state = r.get("state") or "disconnected"
        text = state_text(r)
        if (state, text) != (self.state, self.text):
            self.state, self.text = state, text
            self.setAccessibleName(f"Radio state: {text}")
            self.updateGeometry()
            self.update()


class RadioRow(QWidget):
    """One radio output: what it is, where it stands, and its controls."""

    def __init__(self, panel: RadioPanel, radio_id: str) -> None:
        super().__init__()
        self.panel = panel
        self.radio_id = radio_id
        self.setObjectName(f"radio-{radio_id}")
        self.radio: dict[str, Any] = {}
        #: A call this row sent and hasn't heard back from.
        self.busy = False

        self.name = QLabel()
        f = QFont(self.name.font())
        f.setBold(True)
        self.name.setFont(f)
        self.pill = RadioPill()
        self.toggle = QPushButton("Start")
        self.toggle.setObjectName(f"radio-{radio_id}-toggle")
        self.toggle.clicked.connect(self.start_or_stop)
        self.where = muted_label()
        self.where.setObjectName(f"radio-{radio_id}-where")
        self.numbers = QLabel()
        self.numbers.setObjectName(f"radio-{radio_id}-numbers")
        self.why = QLabel()
        self.why.setObjectName(f"radio-{radio_id}-why")
        self.why.setWordWrap(True)
        self.why.setProperty("cwRole", "danger")
        self.playing = muted_label()
        self.playing.setObjectName(f"radio-{radio_id}-playing")
        self.song = QLineEdit()
        self.song.setObjectName(f"radio-{radio_id}-song")
        self.song.setMaxLength(MAX_SONG)
        self.song.setPlaceholderText("Artist - Title")
        self.song.setAccessibleName("Now Playing")
        self.song.textChanged.connect(lambda _t: self._render_controls())
        self.song.returnPressed.connect(self.send_song)
        self.send = QPushButton("Send")
        self.send.setObjectName(f"radio-{radio_id}-send")
        self.send.setToolTip("Send this Now Playing line to the server")
        self.send.clicked.connect(self.send_song)
        self.problem = QLabel()
        self.problem.setObjectName(f"radio-{radio_id}-problem")
        self.problem.setWordWrap(True)
        self.problem.setProperty("cwRole", "danger")
        self.problem.hide()

        head = QGridLayout()
        head.setHorizontalSpacing(10)
        head.addWidget(self.name, 0, 0)
        head.addWidget(self.pill, 0, 1)
        head.addWidget(self.toggle, 0, 2)
        head.setColumnStretch(0, 1)
        song = QHBoxLayout()
        song.addWidget(self.song, 1)
        song.addWidget(self.send)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 6, 0, 6)
        col.setSpacing(3)
        col.addLayout(head)
        col.addWidget(self.where)
        col.addWidget(self.numbers)
        col.addWidget(self.why)
        col.addWidget(self.playing)
        col.addLayout(song)
        col.addWidget(self.problem)

    @property
    def running(self) -> bool:
        return self.radio.get("state") in RUNNING

    def show_radio(self, r: dict[str, Any], now: float) -> None:
        self.radio = r
        self.name.setText(str(r.get("name") or r.get("id")))
        self.pill.show_radio(r)
        self.where.setText(where_text(r))
        self.tick(now)
        why = why_text(r)
        self.why.setText(why)
        self.why.setVisible(bool(why))
        playing = r.get("now_playing")
        self.playing.setText(f"Now Playing: {playing}" if playing else "Now Playing: nothing sent")
        self._render_controls()

    def tick(self, now: float) -> None:
        numbers = numbers_text(self.radio, now)
        self.numbers.setText(numbers)
        self.numbers.setVisible(bool(numbers))

    def _render_controls(self) -> None:
        connected = self.panel.connected
        self.toggle.setText("Stop" if self.running else "Start")
        self.toggle.setToolTip(
            "Stop this radio stream"
            if self.running
            else "Start this radio stream (no video stream needed)"
        )
        self.toggle.setEnabled(connected and not self.busy)
        live = self.radio.get("state") == "live"
        self.song.setEnabled(connected)
        self.send.setEnabled(connected and live and bool(self.song.text().strip()))

    def _said(self, why: str | None) -> None:
        self.busy = False
        self.problem.setText(why or "")
        self.problem.setVisible(bool(why))
        self._render_controls()

    def start_or_stop(self) -> None:
        e = self.panel.engine
        if e is None or self.busy:
            return
        self.busy = True
        self._clear_problem()
        call = e.stop_radio if self.running else e.start_radio
        what = "stop" if self.running else "start"
        call(
            self.radio_id,
            ok=lambda _r: self._said(None),
            err=lambda why: self._said(f"Couldn't {what} it: {why}"),
        )

    def _clear_problem(self) -> None:
        self.problem.hide()
        self._render_controls()

    def send_song(self) -> None:
        e = self.panel.engine
        song = self.song.text().strip()
        if e is None or not song or not self.send.isEnabled():
            return
        self.busy = True
        self._clear_problem()

        def sent(_r: Any) -> None:
            self.song.clear()
            self._said(None)

        e.radio_now_playing(
            self.radio_id,
            song,
            ok=sent,
            err=lambda why: self._said(f"The server didn't take it: {why}"),
        )


class RadioPanel(PanelWidget):
    redraw_on = ("radio",)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-radio-body")
        self.status = muted_label()
        self.status.setObjectName("radio-status")
        self.rows: dict[str, RadioRow] = {}
        self.list_host = QWidget()
        self.list = QVBoxLayout(self.list_host)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(4)
        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addWidget(self.status)
        col.addWidget(self.list_host)
        col.addStretch(1)
        outer = self.column(self)
        outer.addWidget(self.scrolled(inner), 1)
        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self._tick)
        self._ticks = 0
        self.render("all")

    @property
    def connected(self) -> bool:
        return self.engine is not None and bool(self.engine.is_open)

    def _now(self) -> float:
        return self.engine.now() if self.engine is not None else time.time()

    def render(self, change: str = "all") -> None:
        radios = self.state.get("radios") if self.connected else None
        why = self.state.get("radios_why")
        if not self.connected:
            self.status.setText(NO_ENGINE)
        elif why:
            self.status.setText(f"Couldn't read the radio outputs: {why}")
        elif radios is None:
            self.status.setText(LOADING)
        elif not radios:
            self.status.setText("This engine has no radio outputs: add a [[radio]] to its config.")
        else:
            self.status.setText("")
        self.status.setVisible(bool(self.status.text()))
        self._render_rows(radios or [])

    def _render_rows(self, radios: list[dict[str, Any]]) -> None:
        ids = [str(r["id"]) for r in radios]
        if ids != list(self.rows):
            for row in self.rows.values():
                self.list.removeWidget(row)
                row.deleteLater()
            self.rows = {i: RadioRow(self, i) for i in ids}
            for row in self.rows.values():
                self.list.addWidget(row)
        now = self._now()
        for r in radios:
            self.rows[str(r["id"])].show_radio(r, now)
        self.list_host.setVisible(bool(self.rows))
        on_air = any(r.get("state") in RUNNING for r in radios)
        if on_air and not self.timer.isActive():
            self._ticks = 0
            self.timer.start()
        elif not on_air:
            self.timer.stop()

    def _tick(self) -> None:
        if not self.connected:
            self.timer.stop()
            return
        now = self._now()
        for row in self.rows.values():
            row.tick(now)
        self._ticks += 1
        if self._ticks % REFRESH_TICKS == 0 and self.engine is not None:
            # The event doesn't come for bytes alone.
            self.engine.fetch_radios()
