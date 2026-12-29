"""The End stream sequence, while it runs: the block under the top bar
(castwright/castwright#878).

Holding to end on an engine with ``[end_stream]`` configured calls ``end-stream.start``
instead of just stopping (:mod:`.topbar`). This block then lists the steps with a mark for
each one's state and any message the engine put on it (a failure in red, without stopping
anything), counts the current step's wait down here each second from the engine's
``until_ms``, and has **Skip step** and **Cancel**. Cancel stops where it is and nothing
further runs, so while the outputs are still up it leaves you live, and says so.

A ``raid = "ask"`` step waits for a channel: the block asks for a login, with **Raid**
(``end-stream.raid``) and **Skip raid** (``end-stream.raid-skip``), and the time left before
the engine skips the raid itself. Once Twitch has the raid it counts down before sending it
(``raid-go``, castwright/castwright#898); Skip then leaves the raid going, and Cancel calls it
off.

Once the run is over (done, cancelled or failed) the outcome shows for :data:`FINAL_S`
seconds, then the block hides. It follows the ``end_stream`` state (``hello`` or
``end-stream.get``, then every ``end_stream`` event), so a reconnect mid-sequence brings it
back by itself. Nothing shows against an engine without End stream.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .ads import clock
from .engine import Engine
from .panels.base import restyle

#: How long the outcome stays up once the run is over.
FINAL_S = 8

SKIP_TIP = "End this step now and go on to the next"

#: A mark per step state.
MARKS = {
    "pending": "○",
    "running": "▶",
    "done": "✓",
    "skipped": "↷",
    "failed": "✗",
    "cancelled": "■",
}


def _num(v: Any) -> int | None:
    return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def step_label(step: dict[str, Any], scene_name: Callable[[str], str] = str) -> str:
    """What a step does, in words: ``Switch to Credits until the credits finish (up to 60 s)``."""
    kind = step.get("kind")
    if kind == "scene":
        text = f"Switch to {scene_name(str(step.get('scene') or ''))}"
        if (h := _num(step.get("hold_s"))) is not None:
            text += f", hold {h} s"
        elif step.get("until") == "credits-rest":
            text += " until the credits finish"
            if (m := _num(step.get("max_s"))) is not None:
                text += f" (up to {m} s)"
    elif kind == "hold":
        text = f"Hold {_num(step.get('hold_s')) or 0} s"
    elif kind == "raid":
        target = step.get("target")
        raid = step.get("raid")
        if isinstance(target, str) and target:
            text = f"Raid {target}"
        elif raid == "ask" or not isinstance(raid, str):
            text = "Raid (pick a channel)"
        else:
            text = f"Raid {raid}"
    elif kind == "stop-outputs":
        text = "Stop the outputs"
    elif kind == "stop-recording":
        text = "Stop the recording"
    else:
        text = str(kind or "Step")
    if step.get("required") is True:
        text += " (required)"
    return text


def step_line(step: dict[str, Any], scene_name: Callable[[str], str] = str) -> str:
    """A step's row: its mark, what it does, and the engine's message on it."""
    mark = MARKS.get(str(step.get("state")), "○")
    line = f"{mark} {step_label(step, scene_name)}"
    msg = step.get("message")
    if isinstance(msg, str) and msg:
        line += f": {msg}"
    return line


def remaining_s(run: dict[str, Any], now_ms: float) -> int | None:
    """Seconds left in the current wait, rounded up; None when it isn't waiting on a clock."""
    until = _num(run.get("until_ms"))
    if until is None:
        return None
    return max(0, -(-(until - int(now_ms)) // 1000))


def status_line(run: dict[str, Any], label: str, now_ms: float) -> str:
    """Where the running sequence is: ``Hold 20 s: 0:12 left``."""
    if run.get("cancelling"):
        return f"{label}: cancelling once this finishes…"
    waiting = run.get("waiting")
    left = remaining_s(run, now_ms)
    if waiting == "action":
        return f"{label}…"
    if waiting == "hold" and left is not None:
        return f"{label}: {clock(left)} left"
    if waiting == "credits-rest" and left is not None:
        return f"{label}: waiting for the credits, up to {clock(left)} more"
    if waiting == "raid-target":
        when = f"{clock(left)} left, then" if left is not None else "else"
        return f"Pick a channel to raid: {when} the raid is skipped"
    if waiting == "raid-go" and left is not None:
        return f"{label}: waiting for the raid to go, up to {clock(left)} more"
    return label


def final_line(run: dict[str, Any], live: bool) -> str:
    """The outcome, once the run is over."""
    state = run.get("state")
    steps = [s for s in run.get("steps") or [] if isinstance(s, dict)]
    failed = any(s.get("state") == "failed" for s in steps)
    still = ": you're still live" if live else ""
    if state == "done":
        return "Stream ended, with problems" if failed else "Stream ended"
    if state == "cancelled":
        return f"End stream cancelled{still}"
    if state == "failed":
        return f"End stream stopped: a required step failed{still}"
    return ""


class EndStreamBanner(QWidget):
    """The running End stream sequence, its steps and controls. Hidden when none runs."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("end-stream")
        # A plain QWidget paints no style-sheet background without this.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.engine: Engine | None = None
        #: The wall clock, in seconds: tests swap it.
        self.now: Callable[[], float] = time.time
        #: The call in flight (``skip``, ``cancel``, ``raid``, ``raid-skip``), if any.
        self.busy: str | None = None
        #: What the last refused call said.
        self.error = ""
        #: Runs (by ``started_ms``) this booth saw running, so their outcome is worth showing.
        self._seen_running: set[Any] = set()
        #: The run whose outcome shows, and until when (this booth's clock, seconds).
        self._final: tuple[Any, float] | None = None
        #: The raid ask the field was cleared for: (``started_ms``, step).
        self._ask: tuple[Any, Any] | None = None

        self.heading = QLabel()
        self.heading.setObjectName("end-stream-heading")
        self.heading.setStyleSheet("font-weight: bold;")
        self.skip = QPushButton("Skip step")
        self.skip.setObjectName("end-stream-skip")
        self.skip.setToolTip(SKIP_TIP)
        self.skip.clicked.connect(self.press_skip)
        self.cancel = QPushButton("Cancel")
        self.cancel.setObjectName("end-stream-cancel")
        self.cancel.clicked.connect(self.press_cancel)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.heading, 1)
        head.addWidget(self.skip)
        head.addWidget(self.cancel)

        self.status = QLabel()
        self.status.setObjectName("end-stream-status")
        self.status.setWordWrap(True)

        self.raid_box = QWidget()
        self.raid_login = QLineEdit()
        self.raid_login.setObjectName("end-stream-raid-login")
        self.raid_login.setPlaceholderText("Twitch channel login")
        self.raid_login.setAccessibleName("Channel to raid")
        self.raid_login.textChanged.connect(lambda _t: self.render())
        self.raid_login.returnPressed.connect(self.press_raid)
        self.raid_go = QPushButton("Raid")
        self.raid_go.setObjectName("end-stream-raid")
        self.raid_go.clicked.connect(self.press_raid)
        self.raid_skip = QPushButton("Skip raid")
        self.raid_skip.setObjectName("end-stream-raid-skip")
        self.raid_skip.clicked.connect(self.press_raid_skip)
        raid = QHBoxLayout(self.raid_box)
        raid.setContentsMargins(0, 0, 0, 0)
        raid.addWidget(self.raid_login, 1)
        raid.addWidget(self.raid_go)
        raid.addWidget(self.raid_skip)

        self.rows: list[QLabel] = []
        self.rows_box = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_box)
        self.rows_layout.setContentsMargins(8, 0, 0, 0)
        self.rows_layout.setSpacing(0)

        self.result = QLabel()
        self.result.setObjectName("end-stream-result")
        self.result.setWordWrap(True)
        restyle(self.result, "danger")

        col = QVBoxLayout(self)
        col.setContentsMargins(12, 6, 12, 6)
        col.setSpacing(2)
        col.addLayout(head)
        col.addWidget(self.status)
        col.addWidget(self.raid_box)
        col.addWidget(self.rows_box)
        col.addWidget(self.result)

        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self.render)
        self.render()

    # ---- wiring ----

    def set_engine(self, engine: Engine | None) -> None:
        self.engine = engine
        self.busy = None
        self.error = ""
        self.render()

    def on_change(self, change: str) -> None:
        if change in ("all", "phase", "end_stream", "live", "program"):
            self.render()

    def run(self) -> dict[str, Any] | None:
        e = self.engine
        if e is None or not e.is_open:
            return None
        return e.end_stream_run()

    def _live(self) -> bool:
        e = self.engine
        return bool(e and (e.state["live"] or {}).get("live"))

    # ---- the controls ----

    def _act(self, action: str, params: dict[str, Any] | None, words: str) -> None:
        e = self.engine
        run = self.run()
        if e is None or self.busy or run is None or run.get("state") != "running":
            return
        self.busy = action
        self.error = ""
        self.render()

        def done(_r: Any) -> None:
            self.busy = None
            self.render()

        def failed(why: str) -> None:
            self.busy = None
            self.error = f"Couldn't {words}: {why}"
            self.render()

        e.end_stream(action, params, ok=done, err=failed)

    def press_skip(self) -> None:
        self._act("skip", None, "skip the step")

    def press_cancel(self) -> None:
        self._act("cancel", None, "cancel")

    def press_raid(self) -> None:
        target = self.raid_login.text().strip()
        if target:
            self._act("raid", {"target": target}, "raid")

    def press_raid_skip(self) -> None:
        self._act("raid-skip", None, "skip the raid")

    # ---- drawing ----

    def _scene_name(self, scene: str) -> str:
        return self.engine.scene_name(scene) if self.engine else scene

    def _rows(self, steps: list[dict[str, Any]], current: Any) -> None:
        while len(self.rows) < len(steps):
            row = QLabel()
            row.setObjectName("end-stream-step")
            row.setWordWrap(True)
            self.rows_layout.addWidget(row)
            self.rows.append(row)
        while len(self.rows) > len(steps):
            self.rows.pop().deleteLater()
        for i, (row, step) in enumerate(zip(self.rows, steps, strict=True)):
            row.setText(step_line(step, self._scene_name))
            state = step.get("state")
            role = {"failed": "danger", "skipped": "muted", "cancelled": "muted"}.get(
                str(state), "muted" if state == "pending" else None
            )
            restyle(row, role)
            row.setStyleSheet("font-weight: bold;" if i == current else "")

    def _showing_final(self, run: dict[str, Any], now: float) -> bool:
        key = run.get("started_ms")
        if self._final is None or self._final[0] != key:
            ended = _num(run.get("ended_ms"))
            recent = key in self._seen_running or (
                ended is not None and abs(now * 1000 - ended) < FINAL_S * 1000
            )
            self._final = (key, now + FINAL_S if recent else 0.0)
        return now < self._final[1]

    def render(self) -> None:
        run = self.run()
        now = self.now()
        running = run is not None and run.get("state") == "running"
        if run is None or (not running and not self._showing_final(run, now)):
            self.error = ""
            self.busy = None
            self.tick.stop()
            self.hide()
            return
        steps = [s for s in run.get("steps") or [] if isinstance(s, dict)]
        current = _num(run.get("step")) if running else None
        cur = steps[current] if current is not None and 0 <= current < len(steps) else None
        live = self._live()

        if running:
            self._seen_running.add(run.get("started_ms"))
            n = f": step {current + 1} of {len(steps)}" if cur is not None else ""
            self.heading.setText(f"Ending the stream{n}")
            label = step_label(cur, self._scene_name) if cur else "Working"
            self.status.setText(status_line(run, label, now * 1000))
            self.status.show()
            cancelling = run.get("cancelling") is True
            self.skip.show()
            self.skip.setEnabled(
                not self.busy and not cancelling and run.get("waiting") not in (None, "action")
            )
            self.skip.setText("Skipping…" if self.busy == "skip" else "Skip step")
            raiding = run.get("waiting") == "raid-go"
            self.skip.setToolTip(
                "Go on without waiting: Twitch still sends the raid" if raiding else SKIP_TIP
            )
            self.cancel.show()
            self.cancel.setEnabled(not self.busy and not cancelling)
            if self.busy == "cancel":
                self.cancel.setText("Cancelling…")
            else:
                self.cancel.setText("Cancel (stay live)" if live else "Cancel")
            self.cancel.setToolTip(
                "Stop here: nothing further runs"
                + (", the raid is called off" if raiding else "")
                + (", and the stream stays live" if live else "")
            )
            asking = run.get("waiting") == "raid-target" and not cancelling
            if asking:
                ask = (run.get("started_ms"), current)
                if ask != self._ask:
                    self._ask = ask
                    self.raid_login.blockSignals(True)
                    self.raid_login.clear()
                    self.raid_login.blockSignals(False)
                has = bool(self.raid_login.text().strip())
                self.raid_go.setEnabled(has and not self.busy)
                self.raid_go.setText("Raiding…" if self.busy == "raid" else "Raid")
                self.raid_skip.setEnabled(not self.busy)
                self.raid_login.setEnabled(not self.busy)
            self.raid_box.setVisible(asking)
            restyle(self, "ads")
        else:
            self.heading.setText(final_line(run, live))
            self.status.hide()
            self.skip.hide()
            self.cancel.hide()
            self.raid_box.hide()
            bad = run.get("state") == "failed" or any(s.get("state") == "failed" for s in steps)
            restyle(self, "lost" if bad else "ads")

        self._rows(steps, current)
        self.result.setText(self.error)
        self.result.setVisible(bool(self.error))
        self.setAccessibleName(self.heading.text())
        self.setAccessibleDescription(self.status.text() if running else "")
        if not self.tick.isActive():
            self.tick.start()
        self.show()
