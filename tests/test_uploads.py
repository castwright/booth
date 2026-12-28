"""The Uploads panel (castwright/castwright#858) against a fake engine: the list from
``uploads.list``, the ``upload`` event (whole jobs and progress), Retry/Cancel, Upload an
earlier stream…, and the dock hiding for an engine that can't upload or has nowhere to."""

import copy

import pytest
from PySide6.QtCore import QUrl

from castwright_booth.engine import CallError
from castwright_booth.panels import UploadsPanel, make_panel
from castwright_booth.panels import uploads as uploads_mod
from castwright_booth.panels.uploads import (
    EVERY,
    QueueDialog,
    detail_text,
    left_text,
    local_time,
    pill_text,
    progress_text,
    stream_text,
    uploaded_url,
    where_text,
)
from castwright_booth.window import PANELS, UPLOADS_HIDDEN, MainWindow
from test_panels import HELLO, Rig

STREAM = 1_766_890_000_000
YT = {
    "id": "yt",
    "site": "youtube",
    "enabled": True,
    "privacy": "private",
    "title": "{title} ({date})",
    "description": "{chapters}",
    "tags": ["dj set"],
    "audio_only": False,
}
SC = dict(YT, id="sc", site="soundcloud", description="{tracklist}", audio_only=True)
MC = dict(YT, id="mc", site="mixcloud", privacy="unlisted", enabled=False, audio_only=True)


def job(id_, dest=YT, **over):
    j = {
        "id": id_,
        "destination": copy.deepcopy(dest),
        "stream": STREAM,
        "from_ms": STREAM,
        "to_ms": STREAM + 2 * 3600 * 1000,
        "info": {"title": "Repair night"},
        "state": "queued",
        "created_ms": STREAM + 2 * 3600 * 1000,
        "updated_ms": STREAM + 2 * 3600 * 1000,
        "attempts": 0,
        "meta": {"title": "Repair night (2025-12-28)", "description": "", "tags": []},
        "progress": {"sent": 0, "total": 0},
        "resumable": False,
    }
    j.update(over)
    return j


def dest_view(d):
    return {k: d[k] for k in ("id", "site", "enabled", "privacy", "audio_only")}


class FakeUploadEngine:
    """Answers the upload methods the way castwright/castwright#869 does, synchronously. With
    ``jobs=None`` it's an engine from before them: "no method". With ``no_uploader`` it's one
    built without uploads: 404 "no uploads". Other methods are recorded and left unanswered."""

    def __init__(self, jobs=(), destinations=(YT, SC, MC), recaps=None, no_uploader=False) -> None:
        self.jobs = None if jobs is None else [copy.deepcopy(j) for j in jobs]
        self.destinations = list(destinations)
        self.recaps = recaps
        self.no_uploader = no_uploader
        self.calls: list[tuple[str, dict]] = []
        self.next_id = 100

    def call(self, method, params=None, ok=None, err=None) -> None:
        params = copy.deepcopy(params or {})
        self.calls.append((method, params))
        if method == "recaps.list":
            if self.recaps is None:
                err(CallError("no recaps: this engine keeps none", 404))
            else:
                ok({"recaps": copy.deepcopy(self.recaps)})
            return
        if not method.startswith("uploads."):
            return
        if self.jobs is None:
            err(CallError(f"no method `{method}`", -32601))
            return
        if self.no_uploader:
            err(CallError("no uploads: this engine can't upload recordings", 404))
            return
        if method == "uploads.list":
            ok(
                {
                    "jobs": copy.deepcopy(self.jobs),
                    "running": None,
                    "live": False,
                    "destinations": [dest_view(d) for d in self.destinations],
                    "problems": [],
                }
            )
            return
        if method == "uploads.queue":
            dests = [d for d in self.destinations if d["enabled"]]
            if params.get("destination"):
                dests = [d for d in self.destinations if d["id"] == params["destination"]]
            queued, skipped = [], []
            stream = params.get("stream", STREAM)
            for d in dests:
                if any(
                    j["stream"] == stream and j["destination"]["id"] == d["id"] for j in self.jobs
                ):
                    skipped.append(
                        {"destination": d["id"], "why": "this stream already has an upload there"}
                    )
                    continue
                self.next_id += 1
                self.jobs.insert(0, job(self.next_id, d, stream=stream, from_ms=stream))
                queued.append(self.next_id)
            ok({"queued": queued, "skipped": skipped})
            return
        j = next((j for j in self.jobs if j["id"] == params["id"]), None)
        if j is None:
            err(CallError(f"no upload {params['id']}", 404))
            return
        if method == "uploads.retry":
            if j["state"] == "done":
                err(CallError(f"upload {j['id']} is done", 409))
                return
            if j["state"] in ("queued", "failed", "cancelled"):
                j.update(state="queued", attempts=0, error=None, waiting=None)
        elif method == "uploads.cancel":
            if j["state"] in ("done", "cancelled"):
                err(CallError(f"upload {j['id']} has ended: it's {j['state']}", 409))
                return
            if j["state"] in ("queued", "failed"):
                j.update(state="cancelled", waiting=None)
        ok({"job": copy.deepcopy(j)})

    def methods(self, prefix=""):
        return [m for m, _ in self.calls if m.startswith(prefix)]


def event(rig, **data):
    rig.send({"event": "upload", "data": data})


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


@pytest.fixture
def fake():
    return FakeUploadEngine(
        jobs=[
            job(3, SC, state="uploading", progress={"sent": 0, "total": 100 * 1024**2}),
            job(2, YT, state="failed", error="not signed in to YouTube"),
            job(
                1,
                YT,
                state="done",
                stream=STREAM - 86_400_000,
                from_ms=STREAM - 86_400_000,
                uploaded={"id": "abc123", "url": "https://youtu.be/abc123"},
            ),
        ]
    )


def start(rig, fake, hello=None):
    rig.engine.call = fake.call
    rig.engine.now = lambda: 1000.0
    return rig.start(UploadsPanel(), hello)


@pytest.fixture
def panel(rig, fake):
    return start(rig, fake)


# ---- the words ----


def test_the_words_read_right():
    assert where_text(job(1)) == "YouTube · yt · private"
    assert where_text(job(1, MC)) == "Mixcloud · mc · unlisted"
    assert stream_text(job(1)) == f"Stream of {local_time(STREAM)}"
    assert pill_text(job(1)) == "Queued"
    assert pill_text(job(1, state="uploading", progress={"sent": 42, "total": 100})) == (
        "Uploading 42 %"
    )
    assert pill_text(job(1, waiting="live")) == "Paused while live"
    assert pill_text(job(1, waiting="retry")) == "Trying again"
    assert pill_text(job(1, waiting="quota")) == "Waiting"
    assert pill_text(job(1, state="cancelled")) == "Cancelled"
    assert left_text(20) == "under a minute left"
    assert left_text(240) == "about 4 min left"
    assert left_text(3900) == "about 1 h 5 min left"
    up = job(1, state="uploading", progress={"sent": 1024**3, "total": 2 * 1024**3})
    assert progress_text(up) == "1.00 GB of 2.00 GB"
    assert progress_text(dict(up, rate=4 * 1024**2)) == (
        "1.00 GB of 2.00 GB · 4.0 MB/s · about 4 min left"
    )


def test_waiting_says_what_for():
    assert detail_text(job(1, waiting="live")) == "Waits until you're off air."
    paused = job(1, waiting="live", progress={"sent": 5, "total": 10}, resumable=True)
    assert detail_text(paused) == "Carries on where YouTube got to once you're off air."
    sc = job(1, SC, waiting="live", progress={"sent": 5, "total": 10})
    assert "SoundCloud can't pick up where it left off" in detail_text(sc)
    assert "recording to stop" in detail_text(job(1, waiting="recording"))
    later = STREAM + 3_600_000
    quota = job(1, waiting="quota", not_before_ms=later)
    assert (
        detail_text(quota)
        == f"YouTube's daily quota is spent. Tries again at {local_time(later, '%H:%M')}."
    )
    retry = job(1, waiting="retry", attempts=2, error="HTTP 503", not_before_ms=later)
    assert detail_text(retry) == f"HTTP 503. Try 3 of 5 at {local_time(later, '%H:%M')}."
    assert detail_text(job(1, state="failed", error="refused")) == "refused"


def test_the_link_to_the_uploaded_item():
    assert uploaded_url(job(1, state="done", uploaded={"id": "x", "url": "https://sc/x"})) == (
        "https://sc/x"
    )
    # YouTube's link is made from the video id when the engine gives none.
    assert uploaded_url(job(1, state="done", uploaded={"id": "abc"})) == (
        "https://www.youtube.com/watch?v=abc"
    )
    assert uploaded_url(job(1, SC, state="done", uploaded={"id": "123"})) is None
    assert uploaded_url(job(1, state="failed", uploaded={"id": "abc"})) is None


# ---- the list ----


def test_the_list_comes_from_uploads_list(panel, fake):
    assert fake.methods("uploads.") == ["uploads.list"]
    assert list(panel.rows) == [3, 2, 1]
    up = panel.rows[3]
    assert up.title.text() == "Repair night (2025-12-28)"
    assert up.where.text() == "SoundCloud · sc · private"
    assert up.pill.text == "Uploading 0 %"
    assert up.cancel.isVisibleTo(panel)
    assert not up.retry.isVisibleTo(panel)
    assert not panel.status.isVisibleTo(panel)
    assert panel.queue_button.isEnabled()


def test_done_failed_and_cancelled_rows(rig, panel):
    done, failed = panel.rows[1], panel.rows[2]
    assert done.pill.text == "Done"
    assert done.open.isVisibleTo(panel)
    assert not done.retry.isVisibleTo(panel)
    assert not done.cancel.isVisibleTo(panel)
    assert failed.pill.text == "Failed"
    assert failed.detail.text() == "not signed in to YouTube"
    assert failed.detail.property("cwRole") == "danger"
    assert failed.retry.isVisibleTo(panel)
    assert failed.cancel.isVisibleTo(panel)
    assert not failed.open.isVisibleTo(panel)
    event(rig, job=job(2, YT, state="cancelled"))
    assert failed.pill.text == "Cancelled"
    assert failed.retry.isVisibleTo(panel)
    assert not failed.detail.isVisibleTo(panel)


def test_open_takes_you_to_the_uploaded_item(panel, monkeypatch):
    opened = []
    monkeypatch.setattr(uploads_mod, "open_url", opened.append)
    panel.rows[1].open.click()
    assert opened == [QUrl("https://youtu.be/abc123")]


def test_progress_events_move_the_bar_and_read_the_speed(rig, panel):
    row = panel.rows[3]
    total = 100 * 1024**2
    event(rig, id=3, progress={"sent": 10 * 1024**2, "total": total})
    assert row.pill.text == "Uploading 10 %"
    assert row.bar.value() == 10
    assert row.bar.isVisibleTo(panel)
    # One reading isn't a speed yet.
    assert row.numbers.text() == "10.0 MB of 100.0 MB"
    rig.engine.now = lambda: 1002.0
    event(rig, id=3, progress={"sent": 30 * 1024**2, "total": total})
    assert row.pill.text == "Uploading 30 %"
    assert row.numbers.text() == "30.0 MB of 100.0 MB · 10.0 MB/s · under a minute left"
    # A progress for a job the list doesn't have is let go.
    event(rig, id=99, progress={"sent": 1, "total": 2})
    assert list(panel.rows) == [3, 2, 1]


def test_a_new_job_goes_on_top_and_done_offers_the_link(rig, panel):
    event(rig, job=job(4, MC))
    assert list(panel.rows) == [4, 3, 2, 1]
    assert panel.rows[4].pill.text == "Queued"
    event(
        rig,
        job=job(3, SC, state="done", uploaded={"id": "1", "url": "https://soundcloud.com/x/y"}),
    )
    row = panel.rows[3]
    assert row.pill.text == "Done"
    assert row.open.isVisibleTo(panel)
    assert not row.bar.isVisibleTo(panel)
    assert not row.cancel.isVisibleTo(panel)


def test_going_live_pauses_it(rig, panel):
    event(
        rig,
        job=job(
            3,
            SC,
            state="queued",
            waiting="live",
            progress={"sent": 50 * 1024**2, "total": 100 * 1024**2},
        ),
    )
    row = panel.rows[3]
    assert row.pill.text == "Paused while live"
    assert row.bar.isVisibleTo(panel)
    assert row.bar.value() == 50
    assert "once you're off air" in row.detail.text()
    assert row.cancel.isVisibleTo(panel)


# ---- retry, cancel ----


def test_retry_puts_a_failed_job_back(panel, fake):
    row = panel.rows[2]
    row.retry.click()
    assert fake.calls[-1] == ("uploads.retry", {"id": 2})
    assert row.pill.text == "Queued"
    assert not row.retry.isVisibleTo(panel)
    assert row.cancel.isVisibleTo(panel)
    assert not row.problem.isVisibleTo(panel)


def test_cancel_a_queued_job(rig, panel, fake):
    event(rig, job=job(4, MC))
    fake.jobs.insert(0, job(4, MC))
    row = panel.rows[4]
    row.cancel.click()
    assert fake.calls[-1] == ("uploads.cancel", {"id": 4})
    assert row.pill.text == "Cancelled"
    assert row.retry.isVisibleTo(panel)


def test_cancel_a_running_job_waits_for_the_event(rig, panel, fake):
    row = panel.rows[3]
    row.cancel.click()
    assert fake.calls[-1] == ("uploads.cancel", {"id": 3})
    # The engine stops it, then says so.
    assert row.pill.text.startswith("Uploading")
    event(rig, job=job(3, SC, state="cancelled"))
    assert row.pill.text == "Cancelled"


def test_a_refused_call_says_why(rig, panel, fake):
    fake.jobs[0]["state"] = "done"
    panel.rows[3].cancel.click()
    row = panel.rows[3]
    assert row.problem.isVisibleTo(panel)
    assert row.problem.text() == "Couldn't cancel it: upload 3 has ended: it's done"
    assert row.cancel.isEnabled()


def test_the_buttons_wait_for_the_engine(rig, panel):
    replies = []
    rig.engine.call = lambda m, p=None, ok=None, err=None: replies.append((m, ok))
    row = panel.rows[2]
    row.retry.click()
    assert not row.retry.isEnabled()
    row.retry.click()
    assert len(replies) == 1
    replies[0][1]({"job": job(2, YT)})
    assert row.cancel.isEnabled()


# ---- Upload an earlier stream… ----


RECAPS = [
    {"session": STREAM + 10, "live": True, "started_ms": STREAM + 10, "duration_secs": 60},
    {"session": STREAM, "live": False, "started_ms": STREAM, "duration_secs": 7200, "chapters": 3},
    {"session": STREAM - 86_400_000, "live": False, "started_ms": STREAM - 86_400_000},
]


def test_queue_picks_a_stream_and_a_destination(rig, fake):
    fake.recaps = RECAPS
    panel = start(rig, fake)
    panel.queue_button.click()
    assert fake.calls[-1] == ("recaps.list", {})
    d = panel.dialog
    assert isinstance(d, QueueDialog)
    assert d.isVisible()
    # The live stream isn't one to upload.
    assert d.stream_pick.count() == 2
    assert d.stream_pick.itemText(0) == f"{local_time(STREAM)} · 2:00 · 3 chapters"
    assert [d.destination_pick.itemText(i) for i in range(d.destination_pick.count())] == [
        EVERY,
        "yt (YouTube, private)",
        "sc (SoundCloud, private)",
        "mc (Mixcloud, unlisted, off)",
    ]
    d.stream_pick.setCurrentIndex(1)
    d.destination_pick.setCurrentIndex(3)
    d.go.click()
    assert fake.calls[-1] == (
        "uploads.queue",
        {"stream": STREAM - 86_400_000, "destination": "mc"},
    )
    assert panel.note.text() == "Queued 1 upload."
    assert panel.dialog is None


def test_queue_every_destination_says_what_it_skipped(rig, fake):
    fake.recaps = RECAPS
    panel = start(rig, fake)
    panel.queue_button.click()
    panel.dialog.go.click()
    assert fake.calls[-1] == ("uploads.queue", {"stream": STREAM})
    assert panel.note.text() == (
        "Nothing new queued.\n"
        "yt: this stream already has an upload there\n"
        "sc: this stream already has an upload there"
    )
    assert panel.note.property("cwRole") == "warning"


def test_queue_without_recaps_takes_a_stream_id(rig, fake):
    panel = start(rig, fake)
    panel.queue_button.click()
    d = panel.dialog
    assert d.stream_pick is None
    d.stream_field.setText("12x")
    assert not d.go.isEnabled()
    d.stream_field.setText(str(STREAM))
    assert d.go.isEnabled()
    d.go.click()
    assert fake.calls[-1] == ("uploads.queue", {"stream": STREAM})


def test_queue_with_nothing_typed_takes_the_newest(rig, fake):
    panel = start(rig, fake)
    panel.queue_button.click()
    panel.dialog.go.click()
    assert fake.calls[-1] == ("uploads.queue", {})


def test_a_refused_queue_says_why(rig, fake):
    panel = start(rig, fake)
    rig.engine.call = lambda m, p=None, ok=None, err=None: (
        err(CallError("no ended stream to upload", 404))
        if m == "uploads.queue"
        else fake.call(m, p, ok, err)
    )
    panel.queue_button.click()
    panel.dialog.go.click()
    assert panel.note.text() == "Couldn't queue it: no ended stream to upload"
    assert panel.note.property("cwRole") == "danger"


# ---- an engine without uploads ----


def test_an_older_engine_has_none(rig):
    panel = start(rig, FakeUploadEngine(jobs=None))
    assert rig.engine.state["uploads"]["available"] is False
    assert rig.engine.state["uploads_why"] is None
    assert panel.rows == {}
    assert panel.status.text() == "This engine can't upload recordings."
    assert not panel.queue_button.isEnabled()


def test_the_real_socket_says_no_method(rig):
    """Over the real socket path: an older engine's "no method" error reads as no uploads."""
    panel = rig.start(UploadsPanel())
    rig.reply("uploads.list", error="no method `uploads.list`", code=-32601)
    assert rig.engine.state["uploads"]["available"] is False
    assert "can't upload" in panel.status.text()


def test_an_engine_without_destinations_says_so(rig):
    panel = start(rig, FakeUploadEngine(destinations=()))
    assert "add an [[upload]]" in panel.status.text()
    assert not panel.queue_button.isEnabled()


def test_a_failed_read_says_why_and_keeps_the_list(rig, panel):
    rig.engine.call = lambda m, p=None, ok=None, err=None: err(CallError("no answer", None))
    rig.engine.fetch_uploads()
    assert list(panel.rows) == [3, 2, 1]
    assert panel.status.text() == "Couldn't read the uploads: no answer"


def test_a_reconnect_asks_again(rig, panel, fake):
    fake.jobs = fake.jobs[1:]
    rig.restart()
    assert list(panel.rows) == [2, 1]
    assert fake.methods("uploads.") == ["uploads.list", "uploads.list"]


# ---- the window ----


@pytest.fixture
def window(qtbot, settings, rig):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    return w


def connect(w, rig, fake):
    rig.engine.call = fake.call
    w.engine = rig.engine
    rig.engine.changed.connect(w._engine_changed)
    w.panels["uploads"].set_engine(rig.engine)
    rig.engine.start()
    rig.sockets[-1].connected.emit()
    rig.send({"event": "hello", "data": copy.deepcopy(HELLO)})


def test_the_window_has_an_uploads_dock(window):
    assert "uploads" in [p.id for p in PANELS]
    assert isinstance(window.panels["uploads"], UploadsPanel)
    assert window.docks["uploads"].windowTitle() == "Uploads"
    assert make_panel("uploads", window.settings) is not None
    assert window.docks["uploads"] in window.tabifiedDockWidgets(window.docks["destinations"])


@pytest.mark.parametrize(
    "fake",
    [
        FakeUploadEngine(jobs=None),
        FakeUploadEngine(no_uploader=True),
        FakeUploadEngine(destinations=()),
    ],
    ids=["older engine (no method)", "no uploader (404)", "no [[upload]] and no jobs"],
)
def test_no_uploads_hides_the_dock(window, rig, fake):
    dock = window.docks["uploads"]
    assert not dock.isHidden()
    connect(window, rig, fake)
    assert dock.isHidden()
    assert not dock.toggleViewAction().isVisible()
    assert window.settings.value(UPLOADS_HIDDEN, type=bool)


def test_jobs_without_destinations_keep_the_dock(window, rig):
    connect(window, rig, FakeUploadEngine(jobs=[job(1, state="done")], destinations=()))
    assert not window.docks["uploads"].isHidden()


def test_uploads_bring_back_the_dock_the_booth_hid(window, rig, fake):
    connect(window, rig, FakeUploadEngine(jobs=None))
    dock = window.docks["uploads"]
    assert dock.isHidden()
    rig.engine.call = fake.call
    rig.restart()
    assert not dock.isHidden()
    assert dock.toggleViewAction().isVisible()
    assert window.settings.value(UPLOADS_HIDDEN) is None
    assert list(window.panels["uploads"].rows) == [3, 2, 1]


def test_an_uploads_dock_the_user_closed_stays_closed(window, rig, fake):
    dock = window.docks["uploads"]
    dock.close()
    connect(window, rig, FakeUploadEngine(jobs=None))
    assert window.settings.value(UPLOADS_HIDDEN) is None
    rig.engine.call = fake.call
    rig.restart()
    assert dock.isHidden()
    assert dock.toggleViewAction().isVisible()


def test_a_failed_job_can_be_cancelled(rig, panel):
    failed = panel.rows[2]
    failed.cancel.click()
    assert failed.pill.text == "Cancelled"
    assert not failed.cancel.isVisibleTo(panel)
    assert failed.retry.isVisibleTo(panel)


def test_a_replaced_job_leaves_the_list(rig, panel):
    before = list(panel.rows)
    assert 2 in before
    event(rig, removed=2)
    assert list(panel.rows) == [i for i in before if i != 2]
    event(rig, removed=99)
    assert list(panel.rows) == [i for i in before if i != 2]


def test_the_engines_note_shows_under_the_row(rig, panel):
    row = panel.rows[1]
    assert not row.note.isVisibleTo(panel)
    note = "the recording has no sidecar timing, so it couldn't be trimmed to the stream"
    event(rig, job=job(1, YT, state="done", note=note))
    assert row.note.isVisibleTo(panel)
    assert row.note.text() == (
        "The recording has no sidecar timing, so it couldn't be trimmed to the stream."
    )
    assert row.note.property("cwRole") == "warning"
    event(rig, job=job(1, YT, state="done"))
    assert not row.note.isVisibleTo(panel)
