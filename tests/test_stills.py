"""Scene thumbnails (booth#62) against the stand-in stills: one request at a time, a 503 as
"try later", a gentle refresh, asking again while just-imported sources start, the badge for a
scene whose sources aren't all live, the full-token rule, and both places they show."""

from __future__ import annotations

import base64
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from castwright_booth.connection import Connection
from castwright_booth.engine import CallError, Engine
from castwright_booth.panels import ScenesPanel
from castwright_booth.panels import stills as stills_mod
from castwright_booth.panels.base import color
from castwright_booth.panels.scenes import THUMB
from castwright_booth.panels.stills import (
    NEEDS_FULL_TOKEN,
    TOO_OLD,
    StillQueue,
    ThumbnailFeed,
    badge_text,
    not_live_text,
    read_still,
    thumb_pixmap,
)
from conftest import FakeSocket
from fake_stills import FakeStills, jpeg
from test_editor_panel import ed, settle  # noqa: F401  (the fixture)
from test_obs_import import apply, preview_bench

#: The pacing as shipped, before the tests speed it up.
REAL_PACE = {k: getattr(stills_mod, k) for k in ("REFRESH_MS", "BUSY_MS", "SETTLE_MS")}
SCENES = ["cam", "brb", "chat", "game"]
HELLO = {
    "catalog": {
        "scenes": [{"id": s, "name": s.title()} for s in SCENES],
        "units": [
            {"id": "webcam", "name": "Webcam", "role": "source"},
            {"id": "pixy", "name": "Pixy", "role": "source"},
        ],
    },
    "program": {"scene": "cam", "scenes": SCENES},
}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The pacing, sped up so the tests run in well under a second each."""
    monkeypatch.setattr(stills_mod, "BUSY_MS", 120)
    monkeypatch.setattr(stills_mod, "SETTLE_MS", 60)
    monkeypatch.setattr(stills_mod, "REFRESH_MS", 400)
    monkeypatch.setattr(stills_mod, "EDITED_MS", 80)


class StillSocket(FakeSocket):
    """A socket whose engine answers ``scene.still`` (and nothing else)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.stills = FakeStills(self, {s: ["webcam", "pixy"] for s in SCENES})
        self.no_stills = False

    def sendTextMessage(self, text: str) -> int:
        n = super().sendTextMessage(text)
        m = json.loads(text)
        if m["method"] == "scene.still":
            if self.no_stills:
                self._send({"id": m["id"], "error": {"code": 404, "message": "no method"}})
                return n

            def answered(result, error):
                if error is None:
                    self._send({"id": m["id"], "result": result})
                else:
                    self._send({"id": m["id"], "error": error})

            self.stills.answer(m["params"], answered)
        return n

    def _send(self, m) -> None:
        self.textMessageReceived.emit(json.dumps(m))


class Rig:
    def __init__(self, qtbot, owner) -> None:
        self.qtbot = qtbot
        self.sockets: list[StillSocket] = []

        def factory(parent):
            self.sockets.append(StillSocket(parent))
            return self.sockets[-1]

        self.engine = Engine(
            Connection("http://127.0.0.1:4499", "t"),
            socket_factory=factory,
            reachable=lambda _u, d: d(False),
            parent=owner,
        )
        self.engine.start()
        self.sock.connected.emit()

    @property
    def sock(self) -> StillSocket:
        return self.sockets[-1]

    @property
    def stills(self) -> FakeStills:
        return self.sock.stills

    def hello(self, hello=None) -> None:
        self.sock._send({"event": "hello", "data": json.loads(json.dumps(hello or HELLO))})

    def feed(self, scenes=SCENES, width=160) -> ThumbnailFeed:
        f = ThumbnailFeed(width, self.engine)
        f.set_engine(self.engine)
        f.set_scenes(list(scenes))
        return f

    def wait_all(self, feed: ThumbnailFeed, scenes=SCENES, timeout=3000) -> None:
        self.qtbot.waitUntil(lambda: all(s in feed.stills for s in scenes), timeout=timeout)


@pytest.fixture
def rig(qtbot, owner):
    return Rig(qtbot, owner)


# ---- reading ----


def test_a_still_reads_with_its_sources(qapp):
    r = {
        "scene": "cam",
        "image": base64.b64encode(jpeg(32, 18, "#ff0000")).decode(),
        "sources": [{"id": "webcam", "shown": "live"}, {"id": "pixy", "shown": "placeholder"}],
    }
    s = read_still(r)
    assert s is not None
    assert (s.scene, s.image.width(), s.image.height()) == ("cam", 32, 18)
    assert s.not_live == [("pixy", "placeholder")]
    assert badge_text(s) == "1 not live"
    assert not_live_text(s, {"pixy": "Pixy"}) == "Not live: Pixy (placeholder)"
    assert read_still({"image": "not base64!"}) is None
    assert read_still({"image": base64.b64encode(b"nope").decode()}) is None
    assert read_still(None) is None
    live = read_still({**r, "sources": [{"id": "webcam", "shown": "live"}]})
    assert live.all_live and badge_text(live) == "" and not_live_text(live) == ""


def test_the_engine_error_keeps_its_code(rig):
    got = []
    rig.engine.call("scene.still", {"scene": "nope"}, err=got.append)
    rig.qtbot.waitUntil(lambda: bool(got))
    assert isinstance(got[0], CallError)
    assert (got[0], got[0].code) == ("no scene `nope`", 404)


def test_the_badge_is_drawn_in_the_themes_warning_colours(qapp):
    img = jpeg(160, 90, "#3366cc")
    r = {"scene": "cam", "image": base64.b64encode(img).decode()}
    live = read_still({**r, "sources": [{"id": "a", "shown": "live"}]})
    starting = read_still({**r, "sources": [{"id": "a", "shown": "blank"}]})
    a = thumb_pixmap(live, 160, 90).toImage()
    b = thumb_pixmap(starting, 160, 90).toImage()
    # The middle is the still either way; the bottom-left corner has the badge on one.
    assert a.pixelColor(80, 45) == b.pixelColor(80, 45)
    corner = b.pixelColor(8, 80)
    assert corner != a.pixelColor(8, 80)
    soft = color("warning-soft")
    assert abs(corner.red() - soft.red()) < 40 and abs(corner.green() - soft.green()) < 40
    # No still yet: an empty frame in the theme's background, the tile keeps its size.
    empty = thumb_pixmap(None, 160, 90).toImage()
    assert (empty.width(), empty.height()) == (160, 90)
    assert empty.pixelColor(80, 45) == QColor(color("bg").rgb())


# ---- pacing ----


def test_stills_are_asked_for_one_at_a_time(rig):
    f = rig.feed()
    rig.wait_all(f)
    assert rig.stills.most == 1
    assert sorted(rig.stills.asked_for()) == sorted(SCENES)


def test_views_share_the_engines_queue(rig):
    a = rig.feed(width=160)
    b = rig.feed(width=240)
    assert a.queue is b.queue is StillQueue.of(rig.engine)
    rig.wait_all(a)
    rig.wait_all(b)
    assert rig.stills.most == 1
    assert len(rig.stills.asked) == 2 * len(SCENES)
    assert {w for _s, w, _t in rig.stills.asked} == {160, 240}


def test_a_503_waits_and_tries_again(rig):
    rig.stills.busy = 2
    f = rig.feed()
    rig.qtbot.waitUntil(lambda: f.queue.paused)
    rig.wait_all(f)
    asked = rig.stills.asked
    # The first scene was refused twice, then drawn; nothing else was asked meanwhile.
    assert [s for s, _w, _t in asked[:3]] == ["cam", "cam", "cam"]
    gaps = [asked[i + 1][2] - asked[i][2] for i in range(2)]
    assert all(g >= 0.1 for g in gaps), gaps
    assert sorted(rig.stills.asked_for()[2:]) == sorted(SCENES)


def test_the_feed_refreshes_gently_and_not_while_hidden(rig):
    f = rig.feed()
    rig.wait_all(f)
    start = len(rig.stills.asked)
    rig.qtbot.wait(900)
    rounds = (len(rig.stills.asked) - start) / len(SCENES)
    # Every REFRESH_MS (400 here), so about two rounds: never every frame.
    assert 1 <= rounds <= 3, rounds
    f.hide()
    rig.qtbot.wait(50)
    hidden = len(rig.stills.asked)
    rig.qtbot.wait(900)
    assert len(rig.stills.asked) == hidden
    f.show()
    rig.qtbot.waitUntil(lambda: len(rig.stills.asked) >= hidden + len(SCENES))


def test_a_burst_of_edits_asks_once_after_they_settle(rig, monkeypatch):
    monkeypatch.setattr(stills_mod, "REFRESH_MS", 60_000)
    f = rig.feed()
    rig.wait_all(f)
    start = len(rig.stills.asked)
    for _ in range(10):
        rig.sock._send({"event": "scene.edited", "data": {"state": {"seq": 1}}})
        rig.qtbot.wait(10)
    assert len(rig.stills.asked) == start
    rig.qtbot.waitUntil(lambda: len(rig.stills.asked) >= start + len(SCENES))
    rig.qtbot.wait(300)
    assert len(rig.stills.asked) == start + len(SCENES)


def test_starting_sources_are_asked_again_until_live(rig, monkeypatch):
    monkeypatch.setattr(stills_mod, "REFRESH_MS", 60_000)
    rig.stills.start("brb", 2)
    f = rig.feed()
    rig.wait_all(f)
    assert [shown for _i, shown in f.stills["brb"].sources] == ["placeholder", "blank"]
    rig.qtbot.waitUntil(lambda: f.stills["brb"].all_live)
    assert rig.stills.asked_for("brb") == ["brb"] * 3
    assert rig.stills.asked_for("cam") == ["cam"]


def test_a_source_that_stays_down_is_asked_a_few_times_then_left(rig, monkeypatch):
    monkeypatch.setattr(stills_mod, "REFRESH_MS", 60_000)
    rig.stills.down = {"pixy"}
    f = rig.feed(["cam"])
    rig.qtbot.waitUntil(lambda: len(rig.stills.asked_for("cam")) == stills_mod.SETTLE_TRIES + 1)
    rig.qtbot.wait(400)
    assert len(rig.stills.asked_for("cam")) == stills_mod.SETTLE_TRIES + 1
    assert f.stills["cam"].not_live == [("pixy", "placeholder")]


def test_a_scene_that_went_is_dropped_and_the_rest_carry_on(rig):
    del rig.stills.scenes["chat"]
    f = rig.feed()
    rig.wait_all(f, ["cam", "brb", "game"])
    assert "chat" not in f.stills and f.available


# ---- the token and old engines ----


def test_the_overlay_token_gets_no_stills_and_the_queue_stops(rig):
    rig.stills.refuse = {"code": 403, "message": "the overlay token can't do that"}
    f = rig.feed()
    rig.qtbot.waitUntil(lambda: f.unavailable == NEEDS_FULL_TOKEN)
    assert len(rig.stills.asked) == 1
    f.refresh()
    rig.qtbot.wait(200)
    assert len(rig.stills.asked) == 1


def test_an_engine_without_stills_is_left_alone(rig):
    rig.sock.no_stills = True
    f = rig.feed()
    rig.qtbot.waitUntil(lambda: f.unavailable == TOO_OLD)
    rig.qtbot.wait(200)
    assert len(rig.sock.sent) == 1


# ---- the scene list ----


@pytest.fixture
def scenes(rig, qtbot, settings):
    panel = ScenesPanel(settings)
    qtbot.addWidget(panel)
    panel.resize(420, 400)
    panel.show()
    panel.set_engine(rig.engine)
    rig.hello()
    return panel


def test_the_scene_list_shows_a_thumbnail_for_every_scene(rig, scenes):
    rig.wait_all(scenes.feed)
    rig.qtbot.waitUntil(lambda: all(b.still is not None for b in scenes.buttons.values()))
    for sid, b in scenes.buttons.items():
        assert b.thumb.isVisibleTo(b), sid
        assert b.thumb.pixmap() is not None and not b.thumb.pixmap().isNull()
    # On program or not, every scene has its own.
    assert sorted(rig.stills.asked_for()) == sorted(SCENES)
    assert scenes.buttons["cam"].shown_name() == "PGM Cam"
    assert scenes.buttons["cam"].property("cwRole") == "danger"
    assert not scenes.thumbs_note.isVisible()


def test_every_scene_button_shows_its_name_under_its_thumbnail(rig, scenes):
    rig.wait_all(scenes.feed)
    rig.qtbot.waitUntil(lambda: all(b.still is not None for b in scenes.buttons.values()))
    rig.qtbot.wait(50)
    for sid, b in scenes.buttons.items():
        fm = b.name.fontMetrics()
        # Tall enough for the thumbnail and a whole line of text, and laid out at that height.
        assert b.sizeHint().height() >= THUMB.height() + fm.height(), sid
        assert b.height() == b.sizeHint().height(), sid
        assert sid.title() in b.shown_name()
        assert b.name.isVisibleTo(b)
        name = b.name.geometry()
        assert name.top() >= b.thumb.geometry().bottom(), sid
        assert name.bottom() < b.height(), sid
        assert name.height() >= fm.height(), sid
    # The program scene says so beside its name, and only it.
    assert scenes.buttons["cam"].shown_name() == "PGM Cam"
    assert scenes.buttons["cam"].tag.isVisibleTo(scenes.buttons["cam"])
    assert not scenes.buttons["brb"].tag.isVisibleTo(scenes.buttons["brb"])
    assert scenes.buttons["cam"].accessibleName() == "Cam, on program"


def test_a_long_scene_name_is_elided_not_clipped(rig, qtbot, settings):
    long = "Gameplay with the full-screen capture and the chat box"
    hello = json.loads(json.dumps(HELLO))
    hello["catalog"]["scenes"][1]["name"] = long
    panel = ScenesPanel(settings)
    qtbot.addWidget(panel)
    panel.resize(420, 400)
    panel.show()
    panel.set_engine(rig.engine)
    rig.hello(hello)
    b = panel.buttons["brb"]
    qtbot.waitUntil(lambda: b.name.full == long)
    qtbot.wait(50)
    shown = b.shown_name()
    assert shown != long and shown.endswith("\N{HORIZONTAL ELLIPSIS}")
    assert long.startswith(shown[:-1])
    assert b.name.fontMetrics().horizontalAdvance(shown) <= b.name.width()
    assert b.toolTip() == f"Switch to {long}"
    # Wider, more of it shows.
    panel.resize(1200, 400)
    qtbot.waitUntil(lambda: len(b.shown_name()) > len(shown))


def test_the_scene_list_badges_a_scene_whose_sources_arent_live(rig, scenes):
    rig.stills.down = {"pixy"}
    rig.wait_all(scenes.feed)
    b = scenes.buttons["game"]
    rig.qtbot.waitUntil(lambda: b.still is not None)
    assert "Not live: Pixy (placeholder)" in b.toolTip()
    assert b.accessibleDescription() == "Not live: Pixy (placeholder)"


def test_the_scene_list_says_when_the_token_isnt_the_full_one(rig, scenes):
    rig.stills.refuse = {"code": 403, "message": "forbidden"}
    scenes.feed.refresh()
    rig.qtbot.waitUntil(lambda: scenes.thumbs_note.isVisible())
    assert "full API token" in scenes.thumbs_note.text()
    assert all(not b.thumb.isVisibleTo(b) for b in scenes.buttons.values())


def test_the_scene_list_stays_text_on_an_engine_without_stills(rig, qtbot, settings):
    rig.sock.no_stills = True
    panel = ScenesPanel(settings)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_engine(rig.engine)
    rig.hello()
    qtbot.waitUntil(lambda: panel.feed.unavailable == TOO_OLD)
    assert all(not b.thumb.isVisibleTo(b) for b in panel.buttons.values())
    assert not panel.thumbs_note.isVisible()


def test_a_hidden_scene_list_asks_for_nothing(rig, scenes):
    rig.wait_all(scenes.feed)
    scenes.hide()
    rig.qtbot.wait(50)
    n = len(rig.stills.asked)
    rig.qtbot.wait(900)
    assert len(rig.stills.asked) == n


# ---- the import dialog ----


def test_the_import_dialog_shows_each_imported_scene_as_it_starts(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    apply(ed, qtbot, d, "replace")
    want = d.thumb_scenes()
    assert want
    assert d.thumbs.isVisible()
    assert [d.thumbs.item(i).data(Qt.ItemDataRole.UserRole) for i in range(d.thumbs.count())] == (
        want
    )
    stills = ed.sock.stills
    qtbot.waitUntil(lambda: all(s in d.feed.stills for s in want), timeout=3000)
    # Just imported: the first still of a scene with sources shows them starting.
    with_sources = [s for s in want if stills.scenes.get(s)]
    assert with_sources
    first = with_sources[0]
    qtbot.waitUntil(lambda: d.feed.stills[first].all_live, timeout=3000)
    assert len(stills.asked_for(first)) >= 2
    assert {w for _s, w, _t in stills.asked} == {240}
    assert stills.most == 1
    tip = d.thumbs.item(want.index(first)).toolTip()
    assert "Every source is live." in tip
    d.close()
    qtbot.wait(50)
    n = len(stills.asked)
    qtbot.wait(400)
    assert len(stills.asked) == n


def test_undoing_the_import_takes_the_thumbnails_away(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    apply(ed, qtbot, d, "replace")
    assert d.thumbs.count() > 0
    d.undo_btn.click()
    settle(qtbot, ed)
    assert d.thumbs.count() == 0
    assert not d.thumbs.isVisible()


def test_the_real_pace_is_gentle():
    assert 10_000 <= REAL_PACE["REFRESH_MS"] <= 30_000
    assert REAL_PACE["BUSY_MS"] >= 1000 and REAL_PACE["SETTLE_MS"] >= 1000


def test_the_still_queue_never_sends_two_at_once_under_load(rig):
    feeds = [rig.feed(width=w) for w in (64, 96, 128)]
    rig.stills.busy = 1
    for f in feeds:
        rig.wait_all(f)
    assert rig.stills.most == 1
