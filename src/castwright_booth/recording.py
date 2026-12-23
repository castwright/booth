"""Pausing the recording from the top bar (castwright/castwright#783).

**Pause recording** calls ``record.pause`` and **Resume recording** ``record.resume``. The
paused stretch is left out of the file, and streaming doesn't notice. The control only works
while something is recording — started by going live, a deck key or another client — and
beside it the recording's time reads ``REC 0:12:34``, or ``Paused 0:12:34`` frozen while
paused. Paused time doesn't count, the same as the engine's ``GetRecordStatus``. From engine
0.1.123 the time is the engine's own ``recording_ms`` (castwright/castwright#801), reset from
each ``/live`` and ``record`` event and ticked on locally between them; older engines are timed
by the booth.

A pause from anywhere else (a Stream Deck, the obs-websocket, another booth) comes as a
``record`` event and shows here the same way. A press from this booth isn't echoed: the reply
and the event that follows it say the same thing, and the booth only follows the state.

An engine without pausing hides the control: its ``/live`` has no ``recording_paused``, or it
answers ``record.pause`` with "no method".
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from .engine import Engine

TICK_MS = 1000
DANGER = "#f85149"
WARNING = "#d29922"


def clock(secs: float) -> str:
    """``h:mm:ss``."""
    s = max(0, int(secs))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


class RecordPause(QWidget):
    """The recording's time and **Pause recording** / **Resume recording**, with what a
    refused press said under the bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("record-pause-controls")
        self.engine: Engine | None = None
        #: The call out, if any: "pause" or "resume".
        self.busy: str | None = None

        self.time = QLabel()
        self.time.setObjectName("record-time")
        self.time.setAccessibleName("Recording time")
        self.button = QPushButton("Pause recording")
        self.button.setObjectName("record-pause")
        self.button.clicked.connect(self.toggle)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.time)
        row.addWidget(self.button)

        #: Why the last press didn't take; the top bar shows it under the bar.
        self.result = QLabel()
        self.result.setObjectName("record-pause-result")
        self.result.setWordWrap(True)
        self.result.setStyleSheet(f"color: {DANGER};")
        self.result.hide()

        self._tick = QTimer(self)
        self._tick.setInterval(TICK_MS)
        self._tick.timeout.connect(self.render)
        self.render()

    def set_engine(self, engine: Engine | None) -> None:
        self.engine = engine
        self.busy = None
        self._say("")
        self.render()

    def on_change(self, change: str) -> None:
        if change in ("all", "phase", "live"):
            self.render()

    # ---- what it shows ----

    def supported(self) -> bool:
        e = self.engine
        return e is not None and e.record_pause_supported

    def render(self) -> None:
        e = self.engine
        if e is None or not self.supported():
            self.setVisible(False)
            self.result.hide()
            self._tick.stop()
            return
        self.setVisible(True)
        up = e.is_open
        recording = up and e.recording
        paused = recording and e.recording_paused
        elapsed = e.recording_elapsed() if recording else None

        if recording and elapsed is not None:
            self.time.setText(f"{'Paused' if paused else 'REC'} {clock(elapsed)}")
            self.time.setStyleSheet(f"color: {WARNING if paused else DANGER}; font-weight: bold;")
            self.time.show()
        else:
            self.time.hide()
        # Only a running recording's clock moves.
        if recording and not paused:
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

        self.button.setProperty("paused", paused)
        self.button.setEnabled(recording and self.busy is None)
        if self.busy == "pause":
            self.button.setText("Pausing…")
        elif self.busy == "resume":
            self.button.setText("Resuming…")
        else:
            self.button.setText("Resume recording" if paused else "Pause recording")
        if not up:
            self.button.setToolTip("Not connected")
        elif not recording:
            self.button.setToolTip("Nothing is recording")
        elif paused:
            self.button.setToolTip("Carry on recording; the paused stretch is left out")
        else:
            self.button.setToolTip("Pause the recording; streaming carries on")

    # ---- pressing it ----

    def toggle(self) -> None:
        """Pauses a running recording or resumes a paused one. Does nothing mid-press or
        with nothing recording."""
        e = self.engine
        if e is None or self.busy is not None or not self.supported():
            return
        if not (e.is_open and e.recording):
            return
        pausing = not e.recording_paused
        self.busy = "pause" if pausing else "resume"
        self._say("")
        self.render()

        def done(_r: Any) -> None:
            self.busy = None
            self.render()

        def failed(why: str) -> None:
            self.busy = None
            if self.supported():
                self._say(f"Couldn't {'pause' if pausing else 'resume'} the recording: {why}")
            self.render()

        e.pause_recording(pausing, ok=done, err=failed)

    def _say(self, text: str) -> None:
        self.result.setText(text)
        self.result.setVisible(bool(text))
