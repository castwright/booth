"""Stats: how the stream is doing, the way OBS's Stats dock shows it.

- The engine: time on air and recording, CPU, memory, free disk space while recording, the
  program's frame rate, average render time, and frames missed because rendering fell behind.
- Each output (every RTMP destination, and the recording): its state, upload bitrate, data
  sent, and frames dropped on the way out (a slow network), as a count and a share.
- Each encoder: which element it is, hardware or software, and frames skipped because it
  fell behind.
- GPU memory as a gauge: all memory in use, the engine's own share darker inside it, turning
  to the warning colour past 85 %.

Losses read green with none, amber with some, red at :data:`~.format.BAD_PERCENT` or more.
**Reset** zeroes the session counters on the engine (castwright/castwright#266), for every
booth. Against an engine without ``stats.get`` the dock shows what ``status`` has.
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from .base import PanelWidget, color, current_theme
from .format import (
    clock,
    data_size,
    disk_level,
    js_round,
    kbps,
    loss_level,
    lost,
    output_level,
)

TICK_MS = 1000
HOT = 0.85
ROWS = (
    "On air",
    "Recording",
    "CPU",
    "Memory",
    "Disk free",
    "FPS",
    "Render time",
    "Missed frames",
)
#: The outputs table's columns: header, and the key in a row's texts.
OUTPUT_COLUMNS = (
    ("Output", "name"),
    ("Status", "state"),
    ("Dropped", "dropped"),
    ("Data", "data"),
    ("Bitrate", "kbps"),
)
ENCODER_COLUMNS = (("Encoder", "name"), ("Type", "type"), ("Skipped", "skipped"))
STATE_WORDS = {
    "live": "Live",
    "starting": "Connecting",
    "stalled": "Stalled",
    "offline": "Reconnecting",
    "stopped": "Off",
}


def paint(label: QLabel, level: str | None) -> None:
    """Colours ``label`` as ``level`` (``ok``, ``warning``, ``danger``) says; None is the
    plain text colour. The level stays on the label as ``cwLevel``."""
    if label.property("cwLevel") == (level or ""):
        return
    label.setProperty("cwLevel", level or "")
    label.setStyleSheet(f"color: {color(level).name()};" if level else "")


class Gauge(QWidget):
    """GPU memory: used, the engine's own part of it, and a caption."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.used = 0.0
        self.own = 0.0
        self.text = ""
        self.setFixedHeight(22)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def hot(self) -> bool:
        return self.used > HOT

    def set_values(self, used: float, own: float, text: str) -> None:
        if (used, own, text) != (self.used, self.own, self.text):
            self.used, self.own, self.text = used, own, text
            self.setAccessibleName(text)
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
        fill = QColor(color("warning-border" if self.hot else "accent"))
        own = QColor(fill)
        fill.setAlphaF(fill.alphaF() * 0.35)
        p.fillRect(QRectF(r.left(), r.top(), r.width() * min(1.0, self.used), r.height()), fill)
        p.fillRect(QRectF(r.left(), r.top(), r.width() * min(1.0, self.own), r.height()), own)
        p.setClipping(False)
        p.setPen(color("fg"))
        p.drawText(
            r.adjusted(8, 0, -8, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text,
        )


class Table(QWidget):
    """A small grid with a header row, one row per id, rebuilt only when the ids change."""

    def __init__(self, columns: tuple[tuple[str, str], ...], name: str) -> None:
        super().__init__()
        self.setObjectName(name)
        self.columns = columns
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(4)
        for c, (title, key) in enumerate(columns):
            head = QLabel(title)
            head.setProperty("cwRole", "muted")
            if key != "name":
                head.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.grid.addWidget(head, 0, c)
        self.grid.setColumnStretch(0, 1)
        #: id → column key → label.
        self.rows: dict[str, dict[str, QLabel]] = {}

    def show_rows(self, rows: list[tuple[str, dict[str, str], dict[str, str | None]]]) -> None:
        """``rows``: (id, texts by column key, colour levels by column key)."""
        ids = [r[0] for r in rows]
        if ids != list(self.rows):
            for labels in self.rows.values():
                for label in labels.values():
                    self.grid.removeWidget(label)
                    label.deleteLater()
            self.rows = {}
            for i, row_id in enumerate(ids, start=1):
                labels = {}
                for c, (_, key) in enumerate(self.columns):
                    label = QLabel()
                    label.setObjectName(f"{self.objectName()}-{row_id}-{key}")
                    if key != "name":
                        label.setAlignment(
                            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                        )
                    self.grid.addWidget(label, i, c)
                    labels[key] = label
                self.rows[row_id] = labels
        for row_id, texts, levels in rows:
            for key, label in self.rows[row_id].items():
                label.setText(texts.get(key, "—"))
                paint(label, levels.get(key))
        self.setVisible(bool(rows))


def heading(text: str) -> QLabel:
    label = QLabel(text)
    f = QFont(label.font())
    f.setBold(True)
    label.setFont(f)
    return label


class StatsPanel(PanelWidget):
    redraw_on = ("status", "live", "stats")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-stats-body")
        body = QWidget()
        col = self.column(body)
        self.form = QFormLayout()
        self.form.setHorizontalSpacing(16)
        self.form.setVerticalSpacing(6)
        self.values: dict[str, QLabel] = {}
        for key in ROWS:
            name = QLabel(key)
            name.setProperty("cwRole", "muted")
            value = QLabel("—")
            f = QFont(value.font())
            f.setBold(True)
            value.setFont(f)
            value.setObjectName(f"stat-{key.lower().replace(' ', '-')}")
            self.values[key] = value
            self.form.addRow(name, value)
        col.addLayout(self.form)
        col.addSpacing(6)
        self.gauge = Gauge()
        col.addWidget(self.gauge)
        col.addSpacing(6)
        self.outputs_title = heading("Outputs")
        self.outputs = Table(OUTPUT_COLUMNS, "stats-output")
        col.addWidget(self.outputs_title)
        col.addWidget(self.outputs)
        col.addSpacing(6)
        self.encoders_title = heading("Encoding")
        self.encoders = Table(ENCODER_COLUMNS, "stats-encoder")
        col.addWidget(self.encoders_title)
        col.addWidget(self.encoders)
        col.addStretch(1)
        foot = QHBoxLayout()
        self.since = QLabel()
        self.since.setProperty("cwRole", "muted")
        self.reset = QPushButton("Reset")
        self.reset.setToolTip("Zero the dropped, skipped and missed frame counts and data sent")
        self.reset.clicked.connect(self._reset)
        foot.addWidget(self.since, 1)
        foot.addWidget(self.reset)
        col.addLayout(foot)
        outer = self.column(self, margins=0, spacing=0)
        outer.addWidget(self.scrolled(body))
        self._tick = QTimer(self)
        self._tick.timeout.connect(lambda: self.render("tick"))
        self._tick.start(TICK_MS)
        self.render("all")

    def _reset(self) -> None:
        if self.engine is not None:
            self.engine.reset_stats(err=lambda why: self.since.setText(f"Couldn't reset: {why}"))

    # ---- what to show ----

    def rows(self, now: float | None = None) -> dict[str, str]:
        now = time.time() if now is None else now
        status = self.state.get("status") or {}
        live = self.state.get("live") or {}
        st = status.get("stats") or {}
        stats = self.state.get("stats") or {}
        engine = stats.get("engine") or {}
        render = stats.get("render") or {}
        pgm = (status.get("units") or {}).get("program") or {}
        since, rec = live.get("since_unix"), live.get("recording_since_unix")
        cpu = engine.get("cpu_percent", st.get("cpu_percent"))
        mem = engine.get("memory_mib", st.get("memory_mib"))
        disk = engine.get("disk_free_mib")
        fps = engine.get("fps") or pgm.get("fps")
        ms = render.get("render_ms")
        return {
            "On air": clock(now - since) if live.get("live") and since else "off air",
            "Recording": self._recording(now) if rec else "not recording",
            "CPU": f"{js_round(cpu)} %" if cpu is not None else "—",
            "Memory": f"{js_round(mem):,} MB" if mem is not None else "—",
            "Disk free": data_size(disk * 1024 * 1024) if disk is not None else "",
            "FPS": f"{fps:.0f} fps" if fps else "—",
            "Render time": f"{ms:.1f} ms" if ms is not None else "—",
            "Missed frames": lost(render.get("frames_missed"), render.get("missed_percent")),
        }

    def _recording(self, now: float) -> str:
        """The recording's time, paused stretches left out (castwright/castwright#783)."""
        live = self.state.get("live") or {}
        e = self.engine
        elapsed = e.recording_elapsed(now) if e is not None else None
        if elapsed is None:
            elapsed = now - live.get("recording_since_unix")
        text = clock(elapsed)
        return f"{text} (paused)" if live.get("recording_paused") is True else text

    def levels(self) -> dict[str, str | None]:
        stats = self.state.get("stats") or {}
        render = stats.get("render") or {}
        return {
            "Missed frames": loss_level(render.get("frames_missed"), render.get("missed_percent")),
            "Disk free": disk_level((stats.get("engine") or {}).get("disk_free_mib")),
        }

    def output_rows(self) -> list[tuple[str, dict[str, str], dict[str, str | None]]]:
        stats = self.state.get("stats")
        if isinstance(stats, dict) and isinstance(stats.get("outputs"), list):
            outputs: list[dict[str, Any]] = [o for o in stats["outputs"] if isinstance(o, dict)]
        else:
            # An engine without stats: what `status` says about each output.
            units = (self.state.get("status") or {}).get("units") or {}
            outputs = [
                {
                    "id": u["id"],
                    "name": u.get("name", u["id"]),
                    "kind": "recording" if u.get("role") == "recording" else "stream",
                    "state": (units.get(u["id"]) or {}).get("state", "stopped"),
                    "kbps": (units.get(u["id"]) or {}).get("kbps"),
                }
                for u in self.state.get("catalog", {}).get("units", [])
                if u.get("role") in ("output", "recording")
            ]
        rows = []
        for o in outputs:
            state = o.get("state") or "stopped"
            stream = o.get("kind") != "recording"
            running = state != "stopped"
            dropped = o.get("frames_dropped")
            texts = {
                "name": o.get("name") or o.get("id", ""),
                "state": STATE_WORDS.get(state, state.capitalize()),
                "dropped": lost(dropped, o.get("dropped_percent")) if stream else "",
                "data": data_size(o.get("bytes")),
                "kbps": kbps(o.get("kbps")) if running else "—",
            }
            levels = {
                "state": output_level(state),
                "dropped": loss_level(dropped, o.get("dropped_percent")) if stream else None,
            }
            rows.append((str(o.get("id")), texts, levels))
        return rows

    def encoder_rows(self) -> list[tuple[str, dict[str, str], dict[str, str | None]]]:
        rows = []
        for e in (self.state.get("stats") or {}).get("encoders") or []:
            if not isinstance(e, dict):
                continue
            hw = e.get("hardware")
            element = e.get("encoder") or "—"
            kind = "hardware" if hw else "software" if hw is not None else ""
            skipped = e.get("frames_skipped")
            texts = {
                "name": f"{e.get('name') or e.get('id')} ({element})",
                "type": kind,
                "skipped": lost(skipped, e.get("skipped_percent")),
            }
            levels = {"skipped": loss_level(skipped, e.get("skipped_percent"))}
            rows.append((str(e.get("id")), texts, levels))
        return rows

    # ---- drawing ----

    def render(self, change: str = "all") -> None:
        levels = self.levels()
        for key, text in self.rows().items():
            self.values[key].setText(text)
            paint(self.values[key], levels.get(key))
        # Free space only means something while recording.
        self.form.setRowVisible(self.values["Disk free"], bool(self.values["Disk free"].text()))
        st = (self.state.get("status") or {}).get("stats") or {}
        total, used = st.get("vram_total_mib"), st.get("vram_used_mib")
        if total and used is not None:
            self.gauge.set_values(
                used / total,
                (st.get("vram_own_mib") or 0) / total,
                f"GPU memory {used / 1024:.1f} / {total / 1024:.1f} GB",
            )
            self.gauge.show()
        else:
            self.gauge.hide()
        if change == "tick":
            return  # the clocks are all that move between engine updates
        outputs = self.output_rows()
        self.outputs.show_rows(outputs)
        self.outputs_title.setVisible(bool(outputs))
        encoders = self.encoder_rows()
        self.encoders.show_rows(encoders)
        self.encoders_title.setVisible(bool(encoders))
        stats = self.state.get("stats")
        has = isinstance(stats, dict)
        self.reset.setVisible(has)
        self.reset.setEnabled(has and self.engine is not None and self.engine.is_open)
        since = stats.get("since_ms") if has else None
        self.since.setText(f"Counting for {clock(since / 1000)}" if since is not None else "")
