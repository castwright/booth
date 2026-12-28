"""Uploads (castwright/castwright#858): the engine uploads each stream's local recording after
it ends, video to YouTube and audio to SoundCloud and Mixcloud, one row per job.

Each row has the stream (its date and the title it goes up with), the destination (the site,
the ``[[upload]]`` id and its privacy), and where the job stands: queued, waiting (for the
recording to stop, for YouTube's quota, or to try again), paused while live, preparing the
file, uploading with a percentage, speed and time left, done with **Open** for the uploaded
item, failed with the engine's reason, or cancelled. The engine's note, when it has one, shows
under the row: it's how you find out a recording went up whole because its timing was missing.
**Retry** puts a failed or cancelled job back in line; **Cancel** stops one that hasn't ended,
or sets a failed one aside. **Upload an earlier stream…** queues an
ended stream again by hand, to every enabled destination or one picked.

The list comes from ``uploads.list`` on connect; each ``upload`` event carries a whole job on
a change of state, or its progress at most once a second. The engine never uploads while live.
An engine that can't upload, or one with no ``[[upload]]`` destinations and no jobs, gets no
Uploads dock at all: the window hides it (:func:`has_uploads`).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .base import PanelWidget, muted_label, restyle
from .format import data_size
from .health import Pill

SITES = {"youtube": "YouTube", "soundcloud": "SoundCloud", "mixcloud": "Mixcloud"}
PRIVACY = {"public": "public", "unlisted": "unlisted", "private": "private"}
#: The engine's tries for a passing failure (`MAX_ATTEMPTS`).
MAX_ATTEMPTS = 5

#: Look → the pill's (text, fill) theme colours. Others are muted text in a bordered pill.
LOOK_COLORS = {
    "done": ("ok", "ok-soft"),
    "uploading": ("accent", "accent-soft"),
    "preparing": ("accent", "accent-soft"),
    "waiting": ("warning", "warning-soft"),
    "paused": ("warning", "warning-soft"),
    "failed": ("danger", "danger-soft"),
}
#: The states Cancel goes with, and the ones Retry does. A failed job can be cancelled too
#: (castwright/castwright#884), so it stops being offered for a retry by hand.
CANCELLABLE = ("queued", "preparing", "uploading", "failed")
RETRYABLE = ("failed", "cancelled")

NO_ENGINE = "Not connected."
LOADING = "Asking the engine for its uploads…"
NONE_YET = "Nothing uploaded yet. Each stream's recording goes up after it ends."
EVERY = "Every enabled destination"

#: How a link is opened; tests swap it.
open_url: Callable[[QUrl], Any] = QDesktopServices.openUrl


def has_uploads(state: dict[str, Any]) -> bool | None:
    """Whether the engine has uploads to show: it can upload, and has a destination or a job.
    None until it's answered."""
    up = state.get("uploads")
    if up is None:
        return None
    return bool(up.get("available") and (up.get("destinations") or up.get("jobs")))


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def local_time(ms: int, fmt: str = "%a %d %b, %H:%M") -> str:
    """An engine timestamp (ms since the epoch) as this machine's local time."""
    return dt.datetime.fromtimestamp(ms / 1000).strftime(fmt)


def site_name(site: Any) -> str:
    return SITES.get(str(site), str(site or "?"))


def title_text(job: dict[str, Any]) -> str:
    """The title it goes up with, else the stream's own, else ``Stream``."""
    meta = job.get("meta") or {}
    info = job.get("info") or {}
    return str(meta.get("title") or info.get("title") or "Stream")


def stream_text(job: dict[str, Any]) -> str:
    """``Stream of Sun 27 Dec, 21:04``: when the stream started, here."""
    at = _int(job.get("from_ms")) or _int(job.get("stream"))
    return f"Stream of {local_time(at)}" if at else "Stream"


def where_text(job: dict[str, Any]) -> str:
    """``YouTube · yt · private``."""
    d = job.get("destination") or {}
    bits = [site_name(d.get("site")), str(d.get("id") or "?")]
    privacy = d.get("privacy")
    if privacy:
        bits.append(PRIVACY.get(privacy, str(privacy)))
    return " · ".join(bits)


def _progress(job: dict[str, Any]) -> tuple[int, int]:
    p = job.get("progress") or {}
    return _int(p.get("sent")) or 0, _int(p.get("total")) or 0


def percent(job: dict[str, Any]) -> int | None:
    sent, total = _progress(job)
    return min(100, sent * 100 // total) if total else None


def look(job: dict[str, Any]) -> str:
    """The row's look: the job's state, with a queued job split by what it waits for."""
    state = str(job.get("state") or "queued")
    if state != "queued":
        return state
    waiting = job.get("waiting")
    if waiting == "live":
        return "paused"
    return "waiting" if waiting in ("recording", "quota", "retry") else "queued"


def pill_text(job: dict[str, Any]) -> str:
    """The pill's words: ``Uploading 42 %``, ``Paused while live``, ``Trying again``…"""
    state = str(job.get("state") or "queued")
    waiting = job.get("waiting")
    if state == "uploading":
        pct = percent(job)
        return f"Uploading {pct} %" if pct is not None else "Uploading"
    if state == "queued":
        if waiting == "live":
            return "Paused while live"
        if waiting == "retry":
            return "Trying again"
        if waiting in ("recording", "quota"):
            return "Waiting"
        return "Queued"
    return {
        "preparing": "Preparing",
        "done": "Done",
        "failed": "Failed",
        "cancelled": "Cancelled",
    }.get(state, state.capitalize())


def left_text(secs: float) -> str:
    """``about 4 min left``, ``about 1 h 5 min left``, ``under a minute left``."""
    mins = round(secs / 60)
    if mins < 1:
        return "under a minute left"
    if mins < 60:
        return f"about {mins} min left"
    return f"about {mins // 60} h {mins % 60} min left"


def progress_text(job: dict[str, Any]) -> str:
    """``120.0 MB of 1.20 GB · 3.1 MB/s · about 6 min left``, leaving out what isn't known."""
    sent, total = _progress(job)
    if not total:
        return ""
    bits = [f"{data_size(sent)} of {data_size(total)}"]
    rate = job.get("rate")
    if job.get("state") == "uploading" and isinstance(rate, (int, float)) and rate > 0:
        bits.append(f"{data_size(rate)}/s")
        bits.append(left_text(max(0, total - sent) / rate))
    return " · ".join(bits)


def detail_text(job: dict[str, Any]) -> str:
    """One line on why it's where it is: what it waits for, or what went wrong."""
    state = job.get("state")
    waiting = job.get("waiting")
    err = job.get("error") if isinstance(job.get("error"), str) else ""
    later = _int(job.get("not_before_ms"))
    at = f" at {local_time(later, '%H:%M')}" if later else ""
    site = site_name((job.get("destination") or {}).get("site"))
    if state == "failed":
        return err or "It failed."
    if state == "preparing":
        return "Making the file to upload from the recording…"
    if state != "queued":
        return ""
    if waiting == "live":
        sent, _ = _progress(job)
        if not sent:
            return "Waits until you're off air."
        if job.get("resumable"):
            return f"Carries on where {site} got to once you're off air."
        return f"Starts again once you're off air: {site} can't pick up where it left off."
    if waiting == "recording":
        return "Waits for the recording to stop: its files aren't whole yet."
    if waiting == "quota":
        return f"YouTube's daily quota is spent. Tries again{at}."
    if waiting == "retry":
        tries = _int(job.get("attempts")) or 0
        why = f"{err}. " if err else ""
        return f"{why}Try {tries + 1} of {MAX_ATTEMPTS}{at}."
    return ""


def note_text(job: dict[str, Any]) -> str:
    """The engine's note on the job (castwright/castwright#884), e.g. that the recording had
    no timing, so it went up whole instead of trimmed to the stream."""
    note = job.get("note")
    if not isinstance(note, str) or not note.strip():
        return ""
    note = note.strip()
    return note[0].upper() + note[1:] + ("" if note.endswith(".") else ".")


def uploaded_url(job: dict[str, Any]) -> str | None:
    """Where the uploaded item is: the engine's link, or YouTube's from the video id."""
    up = job.get("uploaded")
    if job.get("state") != "done" or not isinstance(up, dict):
        return None
    url = up.get("url")
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        return url
    site = (job.get("destination") or {}).get("site")
    vid = up.get("id")
    if site == "youtube" and isinstance(vid, str) and vid:
        return f"https://www.youtube.com/watch?v={vid}"
    return None


def destination_text(d: dict[str, Any]) -> str:
    """``yt (YouTube, private)``, ``off`` added for a disabled one."""
    bits = [site_name(d.get("site"))]
    if d.get("privacy"):
        bits.append(str(d["privacy"]))
    if d.get("enabled") is False:
        bits.append("off")
    return f"{d.get('id')} ({', '.join(bits)})"


def recap_text(r: dict[str, Any]) -> str:
    """A stream to pick: ``Sun 27 Dec, 21:04 · 2:01 · 14 chapters``."""
    at = _int(r.get("started_ms")) or _int(r.get("session")) or 0
    bits = [local_time(at)]
    secs = _int(r.get("duration_secs"))
    if secs:
        bits.append(f"{secs // 3600}:{secs // 60 % 60:02d}")
    chapters = r.get("chapters")
    n = len(chapters) if isinstance(chapters, list) else _int(chapters)
    if n:
        bits.append(f"{n} chapter{'' if n == 1 else 's'}")
    return " · ".join(bits)


class UploadPill(Pill):
    colors = LOOK_COLORS
    blank = "Queued"

    def show_job(self, job: dict[str, Any]) -> None:
        state, text = look(job), pill_text(job)
        if (state, text) != (self.state, self.text):
            self.state, self.text = state, text
            self.setAccessibleName(f"Upload state: {text}")
            self.updateGeometry()
            self.update()


class UploadRow(QWidget):
    """One upload job: the stream, where it goes, where it stands, and its buttons."""

    def __init__(self, panel: UploadsPanel, job_id: int) -> None:
        super().__init__()
        self.panel = panel
        self.job_id = job_id
        self.setObjectName(f"upload-{job_id}")
        self.job: dict[str, Any] = {}
        #: A call this row sent and hasn't heard back from.
        self.busy = False

        self.title = QLabel()
        self.title.setWordWrap(True)
        f = QFont(self.title.font())
        f.setBold(True)
        self.title.setFont(f)
        self.pill = UploadPill()
        self.open = QPushButton("Open")
        self.open.setObjectName(f"upload-{job_id}-open")
        self.open.setToolTip("Open the uploaded item in the browser")
        self.open.clicked.connect(self.open_uploaded)
        self.retry = QPushButton("Retry")
        self.retry.setObjectName(f"upload-{job_id}-retry")
        self.retry.setToolTip("Put this upload back in line")
        self.retry.clicked.connect(lambda: self._send("retry"))
        self.cancel = QPushButton("Cancel")
        self.cancel.setObjectName(f"upload-{job_id}-cancel")
        self.cancel.setToolTip("Stop this upload, or set a failed one aside")
        self.cancel.clicked.connect(lambda: self._send("cancel"))
        self.stream = muted_label()
        self.stream.setObjectName(f"upload-{job_id}-stream")
        self.where = muted_label()
        self.where.setObjectName(f"upload-{job_id}-where")
        self.bar = QProgressBar()
        self.bar.setObjectName(f"upload-{job_id}-bar")
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setMaximumHeight(6)
        self.numbers = QLabel()
        self.numbers.setObjectName(f"upload-{job_id}-numbers")
        self.detail = QLabel()
        self.detail.setObjectName(f"upload-{job_id}-detail")
        self.detail.setWordWrap(True)
        self.note = QLabel()
        self.note.setObjectName(f"upload-{job_id}-note")
        self.note.setWordWrap(True)
        self.note.setProperty("cwRole", "warning")
        self.note.hide()
        self.problem = QLabel()
        self.problem.setObjectName(f"upload-{job_id}-problem")
        self.problem.setWordWrap(True)
        self.problem.setProperty("cwRole", "danger")
        self.problem.hide()

        head = QGridLayout()
        head.setHorizontalSpacing(8)
        head.addWidget(self.title, 0, 0)
        head.addWidget(self.pill, 0, 1)
        head.addWidget(self.open, 0, 2)
        head.addWidget(self.retry, 0, 3)
        head.addWidget(self.cancel, 0, 4)
        head.setColumnStretch(0, 1)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 6, 0, 6)
        col.setSpacing(3)
        col.addLayout(head)
        col.addWidget(self.stream)
        col.addWidget(self.where)
        col.addWidget(self.bar)
        col.addWidget(self.numbers)
        col.addWidget(self.detail)
        col.addWidget(self.note)
        col.addWidget(self.problem)

    @property
    def state(self) -> str:
        return str(self.job.get("state") or "queued")

    def show_job(self, job: dict[str, Any]) -> None:
        self.job = job
        self.title.setText(title_text(job))
        self.stream.setText(stream_text(job))
        self.where.setText(where_text(job))
        self.pill.show_job(job)
        pct = percent(job)
        sent, _ = _progress(job)
        bar = self.state == "uploading" or (self.state == "queued" and sent > 0)
        self.bar.setVisible(bar and pct is not None)
        self.bar.setValue(pct or 0)
        numbers = progress_text(job) if bar else ""
        self.numbers.setText(numbers)
        self.numbers.setVisible(bool(numbers))
        detail = detail_text(job)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        restyle(self.detail, "danger" if self.state == "failed" else "muted")
        note = note_text(job)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self._render_controls()

    def _render_controls(self) -> None:
        connected = self.panel.connected
        self.open.setVisible(uploaded_url(self.job) is not None)
        self.retry.setVisible(self.state in RETRYABLE)
        self.cancel.setVisible(self.state in CANCELLABLE)
        self.retry.setEnabled(connected and not self.busy)
        self.cancel.setEnabled(connected and not self.busy)

    def _said(self, why: str | None) -> None:
        self.busy = False
        self.problem.setText(why or "")
        self.problem.setVisible(bool(why))
        self._render_controls()

    def _send(self, what: str) -> None:
        e = self.panel.engine
        if e is None or self.busy:
            return
        self.busy = True
        self.problem.hide()
        self._render_controls()
        call = e.retry_upload if what == "retry" else e.cancel_upload
        call(
            self.job_id,
            ok=lambda _r: self._said(None),
            err=lambda why: self._said(f"Couldn't {what} it: {why}"),
        )

    def open_uploaded(self) -> None:
        url = uploaded_url(self.job)
        if url:
            open_url(QUrl(url))


class QueueDialog(QDialog):
    """Upload an earlier stream…: which stream, and where to. ``recaps`` are the streams the
    engine has a recap for (newest first); with none, the stream's id is typed in, and left
    empty it's the newest ended stream."""

    def __init__(
        self,
        destinations: list[dict[str, Any]],
        recaps: list[dict[str, Any]] | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Upload an earlier stream")
        self.setObjectName("upload-queue-dialog")
        col = QVBoxLayout(self)
        streams = [r for r in recaps or [] if not r.get("live") and _int(r.get("session"))]

        col.addWidget(QLabel("Stream"))
        self.stream_pick: QComboBox | None = None
        self.stream_field: QLineEdit | None = None
        if streams:
            self.stream_pick = QComboBox()
            self.stream_pick.setObjectName("upload-queue-stream")
            for r in streams:
                self.stream_pick.addItem(recap_text(r), r["session"])
            col.addWidget(self.stream_pick)
        else:
            self.stream_field = QLineEdit()
            self.stream_field.setObjectName("upload-queue-stream-id")
            self.stream_field.setPlaceholderText("The newest ended stream")
            self.stream_field.setAccessibleName("Stream id")
            col.addWidget(self.stream_field)
            col.addWidget(
                muted_label(
                    "The engine has no saved recaps to pick from. Type the stream's id (its "
                    "session, in ms) or leave it empty for the newest ended stream."
                )
            )

        col.addWidget(QLabel("Destination"))
        self.destination_pick = QComboBox()
        self.destination_pick.setObjectName("upload-queue-destination")
        self.destination_pick.addItem(EVERY, None)
        for d in destinations:
            self.destination_pick.addItem(destination_text(d), d["id"])
        col.addWidget(self.destination_pick)
        col.addWidget(
            muted_label(
                "A destination that's off in the config still uploads when picked here: "
                "handy for a first private test."
            )
        )

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = buttons.addButton("Queue upload", QDialogButtonBox.ButtonRole.AcceptRole)
        self.go.setObjectName("upload-queue-go")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)
        if self.stream_field is not None:
            self.stream_field.textChanged.connect(self._check)
        self._check()

    def stream(self) -> int | None:
        if self.stream_pick is not None:
            return self.stream_pick.currentData()
        text = self.stream_field.text().strip() if self.stream_field is not None else ""
        return int(text) if text.isdigit() else None

    def destination(self) -> str | None:
        return self.destination_pick.currentData()

    def _check(self) -> None:
        text = self.stream_field.text().strip() if self.stream_field is not None else ""
        self.go.setEnabled(not text or text.isdigit())


class UploadsPanel(PanelWidget):
    redraw_on = ("uploads",)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-uploads-body")
        self.status = muted_label()
        self.status.setObjectName("uploads-status")
        self.problems = QLabel()
        self.problems.setObjectName("uploads-problems")
        self.problems.setWordWrap(True)
        self.problems.setProperty("cwRole", "danger")
        self.queue_button = QPushButton("Upload an earlier stream…")
        self.queue_button.setObjectName("uploads-queue")
        self.queue_button.setToolTip("Queue an ended stream's recording for upload")
        self.queue_button.clicked.connect(self.ask_to_queue)
        self.note = QLabel()
        self.note.setObjectName("uploads-note")
        self.note.setWordWrap(True)
        self.note.hide()
        #: The open "Upload an earlier stream" dialog, if any.
        self.dialog: QueueDialog | None = None
        self._asking = False
        self.rows: dict[int, UploadRow] = {}
        self.list_host = QWidget()
        self.list = QVBoxLayout(self.list_host)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(4)

        top = QHBoxLayout()
        top.addWidget(self.queue_button)
        top.addStretch(1)
        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addLayout(top)
        col.addWidget(self.note)
        col.addWidget(self.status)
        col.addWidget(self.problems)
        col.addWidget(self.list_host)
        col.addStretch(1)
        outer = self.column(self)
        outer.addWidget(self.scrolled(inner), 1)
        self.render("all")

    @property
    def connected(self) -> bool:
        return self.engine is not None and bool(self.engine.is_open)

    def _uploads(self) -> dict[str, Any] | None:
        return self.state.get("uploads") if self.connected else None

    def render(self, change: str = "all") -> None:
        up = self._uploads()
        why = self.state.get("uploads_why")
        jobs = (up or {}).get("jobs") or []
        dests = (up or {}).get("destinations") or []
        if not self.connected:
            self.status.setText(NO_ENGINE)
        elif why:
            self.status.setText(f"Couldn't read the uploads: {why}")
        elif up is None:
            self.status.setText(LOADING)
        elif not up.get("available"):
            self.status.setText("This engine can't upload recordings.")
        elif not dests and not jobs:
            self.status.setText("No upload destinations: add an [[upload]] to the engine's config.")
        elif not jobs:
            self.status.setText(NONE_YET)
        else:
            self.status.setText("")
        self.status.setVisible(bool(self.status.text()))
        problems = (up or {}).get("problems") or []
        self.problems.setText("\n".join(f"Config: {p}" for p in problems))
        self.problems.setVisible(bool(problems))
        self.queue_button.setEnabled(
            self.connected and bool(up and up.get("available") and dests) and not self._asking
        )
        self._render_rows(jobs)

    def _render_rows(self, jobs: list[dict[str, Any]]) -> None:
        ids = [j["id"] for j in jobs]
        if ids != list(self.rows):
            old = self.rows
            self.rows = {i: old.pop(i, None) or UploadRow(self, i) for i in ids}
            for row in old.values():
                self.list.removeWidget(row)
                row.deleteLater()
            for row in self.rows.values():
                self.list.removeWidget(row)
                self.list.addWidget(row)
                # Now, not on the layout's queued show, so a new row's buttons read right.
                row.setVisible(True)
        for j in jobs:
            self.rows[j["id"]].show_job(j)
        self.list_host.setVisible(bool(self.rows))

    # ---- Upload an earlier stream… ----

    def ask_to_queue(self) -> None:
        e = self.engine
        if e is None or self._asking:
            return
        self._asking = True
        self.queue_button.setEnabled(False)
        e.list_recaps(
            ok=lambda r: self._pick(r.get("recaps") if isinstance(r, dict) else None),
            err=lambda _why: self._pick(None),
        )

    def _pick(self, recaps: Any) -> None:
        self._asking = False
        self.render("uploads")
        up = self._uploads() or {}
        recaps = [r for r in recaps if isinstance(r, dict)] if isinstance(recaps, list) else None
        d = QueueDialog(up.get("destinations") or [], recaps, self)
        d.accepted.connect(lambda: self._queue(d.stream(), d.destination()))
        d.finished.connect(lambda _r: d.deleteLater())
        self.dialog = d
        d.open()

    def _queue(self, stream: int | None, destination: str | None) -> None:
        e = self.engine
        self.dialog = None
        if e is None:
            return
        self._say("Queueing…", None)
        e.queue_upload(
            stream,
            destination,
            ok=self._queued,
            err=lambda why: self._say(f"Couldn't queue it: {why}", "danger"),
        )

    def _queued(self, r: Any) -> None:
        r = r if isinstance(r, dict) else {}
        n = len(r.get("queued") or [])
        lines = [f"Queued {n} upload{'' if n == 1 else 's'}." if n else "Nothing new queued."]
        for s in r.get("skipped") or []:
            if isinstance(s, dict):
                lines.append(f"{s.get('destination')}: {s.get('why')}")
        self._say("\n".join(lines), None if n else "warning")

    def _say(self, text: str, role: str | None) -> None:
        self.note.setText(text)
        restyle(self.note, role or "muted")
        self.note.setVisible(bool(text))
