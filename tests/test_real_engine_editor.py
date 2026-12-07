"""The scene editor against a real engine: a scene built by hand, through the panel, matches
what the engine saved to its config, item for item.

Skipped unless ``CASTWRIGHT_TEST_ENGINE`` names a ``castwright-engine`` binary, like
``test_real_engine.py``. The engine gets colour cards only, so it runs the same on macOS,
where it shows no program, as on the bench. On macOS the engine has no editor at all, so
these skip there; they run on the bench.
"""

from __future__ import annotations

import tomllib
import urllib.error

import pytest
from PySide6.QtCore import QEvent, QPoint

from castwright_booth.editor import SceneEditor
from castwright_booth.editor import geometry as g
from test_editor_panel import drag, mouse
from test_real_engine import BINARY, RealEngine, connected  # noqa: F401  (BINARY: skip mark)
from test_real_engine import pytestmark as _real

pytestmark = _real


@pytest.fixture
def engine(tmp_path):
    e = RealEngine(tmp_path)
    e.start()
    yield e
    e.stop()


@pytest.fixture
def ed(qtbot, owner, engine, monkeypatch):
    # The canvas's picture comes from /preview; not needed to check the config.
    monkeypatch.setattr("castwright_booth.editor.still.PreviewStill.want", lambda *a: None)
    try:
        engine.http("GET", "/edit/config")
    except urllib.error.HTTPError as err:
        # On macOS the engine runs no program, and so has no editor.
        pytest.skip(f"this engine has no editor here: {err.read().decode()[:200]}")
    e, _ = connected(qtbot, owner, engine.conn)
    panel = SceneEditor()
    qtbot.addWidget(panel)
    panel.resize(1100, 650)
    panel.show()
    qtbot.waitExposed(panel)
    panel.set_engine(e)
    qtbot.waitUntil(lambda: panel.cfg is not None, timeout=10_000)
    return panel


def saved(engine) -> dict:
    return tomllib.loads((engine.tmp / "config.toml").read_text())


def scene_in(doc: dict, sid: str) -> dict:
    scenes = doc.get("scene") or doc.get("scenes")
    return next(s for s in scenes if s["id"] == sid)


def edits_done(qtbot, ed, seq: int, timeout: int = 10_000) -> int:
    """Waits until the panel has read the config after edit ``seq``."""
    qtbot.waitUntil(lambda: ed.cfg["seq"] >= seq and not ed._reading, timeout=timeout)
    return ed.cfg["seq"]


def test_a_scene_built_by_hand_is_what_the_engine_saved(qtbot, ed, engine):
    seq = ed.cfg["seq"]
    ed.add_scene("Handmade")
    seq = edits_done(qtbot, ed, seq + 1)
    qtbot.waitUntil(lambda: ed.scene_id == "handmade", timeout=5000)

    ed.add_existing("source:blue")
    seq = edits_done(qtbot, ed, seq + 1)
    assert ed.sel == 0
    # Exact numbers.
    for key, v in (("w", 960), ("h", 540), ("x", 100), ("y", 50)):
        ed.rect_fields[key].setValue(v)
        seq = edits_done(qtbot, ed, seq + 1)
    ed.crop_fields["left"].setValue(16)
    seq = edits_done(qtbot, ed, seq + 1)

    ed.add_existing("source:red")
    seq = edits_done(qtbot, ed, seq + 1)
    assert ed.sel == 1
    ed.rect_fields["w"].setValue(400)
    seq = edits_done(qtbot, ed, seq + 1)
    ed.rect_fields["h"].setValue(200)
    seq = edits_done(qtbot, ed, seq + 1)

    # Drag the red card so its right edge comes near the canvas's: it snaps there.
    r = ed.canvas.rect_of(1)
    start = ed.canvas.view_point(r.x + r.w / 2, r.y + r.h / 2)
    end = QPoint(ed.canvas.view_point(1920 - r.w / 2 - 4, 0).x(), start.y())
    drag(ed, start, end)
    seq = edits_done(qtbot, ed, seq + 1)
    assert ed.cfg["scenes"][-1]["items"][1]["transform"]["x"] == 1920 - 400

    # Rename, lock, hide, send to the bottom, duplicate and remove.
    ed.rename_layer(1, "Title")
    seq = edits_done(qtbot, ed, seq + 1)
    ed.toggle_lock(1)
    seq = edits_done(qtbot, ed, seq + 1)
    ed.toggle_visible(1)
    seq = edits_done(qtbot, ed, seq + 1)
    ed.step("bottom")
    seq = edits_done(qtbot, ed, seq + 1)
    assert ed.sel == 0
    ed.duplicate_selected()
    seq = edits_done(qtbot, ed, seq + 1)
    assert len(ed.scene()["items"]) == 3
    ed.remove_selected()
    seq = edits_done(qtbot, ed, seq + 1)

    # A locked box doesn't move.
    title = ed.canvas.rect_of(0)
    p = ed.canvas.view_point(title.x + title.w / 2, title.y + title.h / 2)
    mouse(ed, QEvent.Type.MouseButtonPress, p)
    mouse(ed, QEvent.Type.MouseButtonRelease, p)
    drag(ed, p, QPoint(p.x() - 80, p.y()))
    qtbot.wait(300)
    assert ed.cfg["seq"] == seq

    # Undo the removal and redo it: the engine's history, read back.
    ed.history("edit.undo")
    seq = edits_done(qtbot, ed, seq + 1)
    assert len(ed.scene()["items"]) == 3
    ed.history("edit.redo")
    seq = edits_done(qtbot, ed, seq + 1)
    assert len(ed.scene()["items"]) == 2

    items = ed.scene()["items"]
    assert items == [
        {
            "name": "Title",
            "source": "red",
            "transform": {"x": 1520, "y": items[0]["transform"]["y"], "width": 400, "height": 200},
            "visible": False,
            "locked": True,
        },
        {
            "source": "blue",
            "transform": {"x": 100, "y": 50, "width": 960, "height": 540},
            "crop": {"left": 16, "top": 0, "right": 0, "bottom": 0},
        },
    ]
    # What the panel shows is what the engine saved, item for item, and what it serves.
    assert scene_in(saved(engine), "handmade")["items"] == items
    assert scene_in(engine.http("GET", "/edit/config"), "handmade")["items"] == items


def test_scenes_are_made_copied_renamed_and_deleted_in_the_saved_config(qtbot, ed, engine):
    seq = ed.cfg["seq"]
    ed.scene_pick.activated.emit(ed.scene_pick.findData("red"))
    ed.duplicate_scene()
    seq = edits_done(qtbot, ed, seq + 1)
    qtbot.waitUntil(lambda: ed.scene_id == "red-copy", timeout=5000)
    ed.rename_scene("Red two")
    seq = edits_done(qtbot, ed, seq + 1)
    doc = saved(engine)
    assert scene_in(doc, "red-copy")["name"] == "Red two"
    assert scene_in(doc, "red-copy")["items"] == scene_in(doc, "red")["items"]
    ed.delete_scene()
    seq = edits_done(qtbot, ed, seq + 1)
    assert [s["id"] for s in saved(engine)["scene"]] == ["blue", "red"]
    assert g.MIN_SIZE  # the editor's module loaded against a real config
