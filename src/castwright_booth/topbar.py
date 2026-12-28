"""The top bar: which engine and whether it's up, the profile, and going live.

Going live and ending both take a hold, so a stray click can't do either. When the engine
refuses to go live, its preflight problems are listed under the bar in its own plain words,
with a "Go live anyway" when going live anyway would get past them: an offline source, but not
a missing stream key or an unreachable destination. Mirrors the Tauri desk's ``main.ts``.

Ending runs the End stream sequence when the engine has one configured — outro, credits, a
raid, then the outputs and the recording stop — and shows it under the bar while it runs
(:mod:`.end_stream`). Without one, or on an engine from before it, ending just stops, as it
always has. Holding again while the sequence runs ends the stream at once.

While live, it also has the stream marker and says when YouTube viewers are on the waiting
screen (:mod:`.live_tools`). While recording, it pauses and resumes the recording
(:mod:`.recording`).
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QEasingCurve, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .ads import AdBreakBanner
from .end_stream import EndStreamBanner
from .engine import OPEN, UNAUTHORIZED, Engine, is_unknown_method
from .live_tools import MarkerControls, YouTubeWaiting
from .mic_lost import MicLostBanner
from .muted_talking import MutedTalkingBanner
from .recording import RecordPause

HOLD_MS = 1200
PREFLIGHT_EVERY_MS = 30_000
REFUSED = "Not going live"
#: Preflight areas whose fatal problems going live anyway gets past: the stream goes out, with
#: a hole where the source is until it's back (booth#126). A missing key, an unreachable
#: destination or a full disk would only fail or go out broken, so they get no "anyway".
FORCEABLE = frozenset({"source"})


def forceable(problems: list[dict[str, Any]]) -> bool:
    """Whether there are fatal problems and going live anyway gets past every one."""
    fatal = [p for p in problems if p.get("severity") == "fatal"]
    return bool(fatal) and all(p.get("area") in FORCEABLE for p in fatal)


def clock(secs: float) -> str:
    """``h:mm:ss``."""
    s = max(0, int(secs))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


class HoldButton(QPushButton):
    """A button that fires ``held`` once it's been held down for :data:`HOLD_MS`, by mouse,
    touch or the space bar. Letting go early does nothing. It fills up while held."""

    held = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hold")
        self.progress = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(HOLD_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self._done)
        self.pressed.connect(self._start)
        self.released.connect(self._cancel)

    @property
    def holding(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def _start(self) -> None:
        if self.isEnabled() and not self.holding:
            self._anim.start()

    def _cancel(self) -> None:
        if self.holding:
            self._anim.stop()
        self._step(0.0)

    def _step(self, v: Any) -> None:
        self.progress = float(v)
        self.update()

    def _done(self) -> None:
        self._step(0.0)
        if self.isEnabled():
            self.held.emit()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.progress <= 0:
            return
        p = QPainter(self)
        r = self.rect()
        r.setWidth(int(r.width() * self.progress))
        p.fillRect(r, QColor(255, 255, 255, 70))


class TopBar(QWidget):
    #: The user asked for the engine settings (the status was clicked, or the token failed).
    connection_wanted = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("topbar")
        self.engine: Engine | None = None
        self.busy = False

        self.dot = QLabel("●")
        self.dot.setObjectName("conn-dot")
        self.conn = QPushButton("not set up")
        self.conn.setObjectName("conn")
        self.conn.setFlat(True)
        self.conn.setToolTip("Engine settings")
        self.conn.clicked.connect(self.connection_wanted)

        self.profile = QComboBox()
        self.profile.setObjectName("profile")
        self.profile.setToolTip("Profile")
        self.profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.profile.activated.connect(self._switch_profile)

        self.error = QLabel()
        self.error.setObjectName("live-error")
        self.error.setWordWrap(True)
        self.error.hide()

        # Whether the last go-live was a preflight refusal: "Go live anyway" may show then.
        self.refused = False
        self.anyway = QPushButton("Go live anyway")
        self.anyway.setObjectName("anyway")
        self.anyway.hide()
        self.anyway.clicked.connect(lambda: None if self.busy else self.set_live(True, True))

        self.hold = HoldButton()
        self.hold.setMinimumWidth(150)
        self.hold.held.connect(self._held)

        self.marker = MarkerControls()
        self.youtube = YouTubeWaiting()
        self.mic_lost = MicLostBanner()
        self.muted_talking = MutedTalkingBanner()
        self.ads = AdBreakBanner()
        self.record = RecordPause()
        self.end_stream = EndStreamBanner()

        bar = QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 4)
        bar.addWidget(self.dot)
        bar.addWidget(self.conn)
        bar.addSpacing(12)
        bar.addWidget(self.profile)
        bar.addStretch(1)
        bar.addWidget(self.error, 3)
        bar.addWidget(self.anyway)
        bar.addWidget(self.marker)
        bar.addWidget(self.record)
        bar.addWidget(self.hold)

        self.problems = QWidget()
        self.problems.setObjectName("preflight")
        self.problems_layout = QVBoxLayout(self.problems)
        self.problems_layout.setContentsMargins(12, 0, 12, 6)
        self.problems_layout.setSpacing(2)
        self.problems.hide()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addLayout(bar)
        self.marker.result.setContentsMargins(12, 0, 12, 4)
        outer.addWidget(self.marker.result)
        self.record.result.setContentsMargins(12, 0, 12, 4)
        outer.addWidget(self.record.result)
        outer.addWidget(self.end_stream)
        outer.addWidget(self.mic_lost)
        outer.addWidget(self.muted_talking)
        outer.addWidget(self.ads)
        outer.addWidget(self.youtube)
        outer.addWidget(self.problems)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        self._tick = QTimer(self)
        self._tick.timeout.connect(self._clock)
        self._tick.start(1000)
        self._preflight = QTimer(self)
        self._preflight.timeout.connect(self.check_preflight)
        self._preflight.start(PREFLIGHT_EVERY_MS)
        self.render_all()

    # ---- wiring ----

    def set_engine(self, engine: Engine | None) -> None:
        self.engine = engine
        self.busy = False
        self.refused = False
        self.error.hide()
        self.anyway.hide()
        if engine is not None:
            engine.changed.connect(self._on_change)
        self.marker.set_engine(engine)
        self.youtube.set_engine(engine)
        self.mic_lost.set_engine(engine)
        self.muted_talking.set_engine(engine)
        self.ads.set_engine(engine)
        self.record.set_engine(engine)
        self.end_stream.set_engine(engine)
        self.render_all()

    def _on_change(self, change: str) -> None:
        if self.sender() is not self.engine:
            return
        self.marker.on_change(change)
        self.youtube.on_change(change)
        self.mic_lost.on_change(change)
        self.muted_talking.on_change(change)
        self.ads.on_change(change)
        self.record.on_change(change)
        self.end_stream.on_change(change)
        if change == "all":
            self.check_preflight()
        if change in ("all", "live", "phase", "end_stream"):
            self.render_live()
        if change in ("all", "phase"):
            self.render_conn()
        if change in ("all", "profile", "phase"):
            self.render_profiles()
        if change == "preflight":
            self.render_preflight()
        if change == "phase" and self.engine and self.engine.phase == UNAUTHORIZED:
            self.connection_wanted.emit()

    def render_all(self) -> None:
        self.render_conn()
        self.render_profiles()
        self.render_live()

    # ---- connection ----

    def render_conn(self) -> None:
        e = self.engine
        phase = e.phase if e else None
        up = phase == OPEN
        self.dot.setProperty("up", up)
        self.dot.setStyleSheet(f"color: {'#3fb950' if up else '#f85149'};")
        if e is None:
            text = "not set up"
        elif up:
            text = e.conn.host
        elif phase == UNAUTHORIZED:
            text = "wrong token"
        else:
            text = "reconnecting…" if phase != "connecting" else "connecting…"
        self.conn.setText(text)

    # ---- profiles ----

    def render_profiles(self) -> None:
        e = self.engine
        profiles = e.state["profiles"] if e else []
        active = e.state["profile"] if e else None
        self.profile.blockSignals(True)
        self.profile.clear()
        for p in profiles:
            self.profile.addItem(p["name"], p["id"])
        i = self.profile.findData(active)
        self.profile.setCurrentIndex(i)
        self.profile.blockSignals(False)
        self.profile.setVisible(bool(profiles))
        self.profile.setEnabled(bool(e and e.is_open and len(profiles) > 1))

    def _switch_profile(self, index: int) -> None:
        e = self.engine
        target = self.profile.itemData(index)
        if not e or target == e.state["profile"]:
            return

        def failed(why: str) -> None:
            self._show_error(f"Couldn't switch profile: {why}")
            self.render_profiles()

        e.call("profiles.switch", {"profile": target}, err=failed)

    # ---- going live ----

    def _show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))

    def render_live(self) -> None:
        e = self.engine
        live = e.state["live"] if e else None
        self.hold.setEnabled(bool(live) and bool(e and e.is_open) and not self.busy)
        on = bool(live and live.get("live"))
        ending = bool(e and e.end_stream_running())
        if ending and not on:
            # The outputs are down and the rest of the sequence runs: not a time to go live.
            self.hold.setEnabled(False)
        self.hold.setProperty("on", on)
        self.hold.style().unpolish(self.hold)
        self.hold.style().polish(self.hold)
        if not self.busy:
            if not live and e and not e.heard:
                # Not heard yet: the engine's `hello` says whether it has outputs.
                self.hold.setText("Connecting…")
            elif not live:
                self.hold.setText("No outputs to go live on")
            elif on:
                since = live.get("since_unix") or time.time()
                then = "hold to end now" if ending else "hold to end"
                self.hold.setText(f"LIVE {clock(time.time() - since)}\n{then}")
                self.anyway.hide()
            elif ending:
                self.hold.setText("Ending…")
            else:
                self.hold.setText("Hold to go live")
        self.render_preflight()

    def _clock(self) -> None:
        e = self.engine
        if e and not self.busy and (e.state["live"] or {}).get("live"):
            self.render_live()

    def render_preflight(self) -> None:
        e = self.engine
        live = (e.state["live"] or {}).get("live") if e else False
        problems = [] if live or not e else ((e.state["preflight"] or {}).get("problems") or [])
        while self.problems_layout.count():
            w = self.problems_layout.takeAt(0).widget()
            if w:
                w.deleteLater()
        for p in problems:
            row = QLabel(f"• {p.get('message', '')}")
            row.setWordWrap(True)
            fatal = p.get("severity") == "fatal"
            row.setObjectName("problem-fatal" if fatal else "problem-warning")
            row.setStyleSheet(f"color: {'#f85149' if fatal else '#d29922'};")
            self.problems_layout.addWidget(row)
        self.problems.setVisible(bool(problems))
        self.anyway.setVisible(self.refused and not self.busy and forceable(problems))

    def check_preflight(self) -> None:
        e = self.engine
        if not e or not e.is_open or (e.state["live"] or {}).get("live"):
            return

        def got(report: Any) -> None:
            if e is self.engine and isinstance(report, dict):
                e.state["preflight"] = report
                self.render_preflight()

        e.call("live.preflight", ok=got)

    def _held(self) -> None:
        e = self.engine
        if not e or self.busy:
            return
        if not (e.state["live"] or {}).get("live"):
            self.set_live(True, False)
        elif e.end_stream_running():
            self.end_now()
        elif e.end_stream_configured():
            self.start_end_stream()
        else:
            self.set_live(False, False)

    def start_end_stream(self) -> None:
        """``end-stream.start``: runs the configured sequence. An engine that turns out not to
        have it ("no method") just stops, as before."""
        e = self.engine
        if not e:
            return
        self.busy = True
        self.hold.setText("Ending…")
        self.hold.setEnabled(False)
        self._show_error("")

        def ok(_r: Any) -> None:
            self.busy = False
            self.render_live()

        def failed(why: str) -> None:
            self.busy = False
            if is_unknown_method(why):
                e.state["end_stream"] = None
                self.set_live(False, False)
                return
            self._show_error(f"Couldn't end: {why}")
            self.render_live()

        e.end_stream("start", ok=ok, err=failed)

    def end_now(self) -> None:
        """Holding to end while the sequence runs: cancel it and stop now, the plain way."""
        e = self.engine
        if not e:
            return
        e.end_stream("cancel")
        self.set_live(False, False)

    def set_live(self, going_live: bool, force: bool) -> None:
        e = self.engine
        if not e:
            return
        self.busy = True
        self.hold.setText("Starting…" if going_live else "Ending…")
        self.hold.setEnabled(False)
        self._show_error("")
        self.refused = False
        self.anyway.hide()

        def done() -> None:
            self.busy = False
            self.render_live()

        def ok(result: Any) -> None:
            if isinstance(result, dict):
                e.take_live(result, emit=False)
                self.marker.render()
                self.youtube.render()
                self.record.render()
            done()

        def failed(why: str) -> None:
            # A preflight refusal: its problems are listed already, so don't repeat them.
            refused = why.startswith(REFUSED)
            if refused:
                self._show_error("Not going live until the problems are fixed.")
            else:
                self._show_error(("Couldn't go live: " if going_live else "Couldn't end: ") + why)
            self.refused = refused
            if refused:
                self.check_preflight()
            done()

        e.call("live.set", {"live": going_live, "force": force}, ok, failed)
