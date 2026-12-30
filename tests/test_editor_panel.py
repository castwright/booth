"""The scene editor panel against a stand-in engine: what each gesture sends, and undo/redo."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from castwright_booth.connection import Connection
from castwright_booth.editor import SceneEditor
from castwright_booth.editor import geometry as g
from castwright_booth.editor.panel import COL_EYE, COL_LOCK, COL_NAME
from castwright_booth.engine import Engine
from fake_editor_engine import EditorSocket

Mods = Qt.KeyboardModifier


@pytest.fixture
def ed(qtbot, owner, monkeypatch):
    # No /preview stream in these tests: there's no HTTP server behind the stand-in.
    monkeypatch.setattr("castwright_booth.editor.still.PreviewStill.want", lambda *a: None)
    made: list[EditorSocket] = []

    def factory(parent):
        s = EditorSocket(parent)
        made.append(s)
        return s

    e = Engine(Connection("http://127.0.0.1:9", "t"), socket_factory=factory, parent=owner)
    e.start()
    sock = made[0]
    sock.engine = e
    sock.connected.emit()
    e.on_message({"event": "hello", "data": {"program": {"scene": "main"}}})
    panel = SceneEditor()
    qtbot.addWidget(panel)
    panel.resize(1100, 650)
    panel.show()
    qtbot.waitExposed(panel)
    panel.set_engine(e)
    qtbot.waitUntil(lambda: panel.cfg is not None and not panel._reading)
    panel.sock = sock
    return panel


def settle(qtbot, panel, edits: int | None = None):
    """Waits for the answers, and the read after them, to land."""
    if edits is not None:
        qtbot.waitUntil(lambda: len(panel.sock.edits()) >= edits)
    qtbot.waitUntil(
        lambda: (
            panel.sock.pending == 0
            and not panel._reading
            and panel.canvas.nudged is None
            and panel.cfg is not None
            and panel.cfg["seq"] == panel.sock.seq
        )
    )


def layer_names(panel):
    return [
        panel.layers.topLevelItem(r).text(COL_NAME) for r in range(panel.layers.topLevelItemCount())
    ]


def at(panel, x, y) -> QPoint:
    return panel.canvas.view_point(x, y)


def mouse(panel, kind, pos: QPoint, mods=Mods.NoModifier, buttons=Qt.MouseButton.LeftButton):
    vp = panel.canvas.viewport()
    button = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
    if kind == QEvent.Type.MouseButtonRelease:
        buttons = Qt.MouseButton.NoButton
    ev = QMouseEvent(kind, QPointF(pos), QPointF(vp.mapToGlobal(pos)), button, buttons, mods)
    QApplication.sendEvent(vp, ev)


def drag(panel, start: QPoint, end: QPoint, mods=Mods.NoModifier, press_mods=None):
    """A drag in view pixels, in a few steps. Returns the canvas distance it covered."""
    mouse(
        panel, QEvent.Type.MouseButtonPress, start, press_mods if press_mods is not None else mods
    )
    for k in (1, 2, 3, 4):
        p = start + (end - start) * (k / 4)
        mouse(panel, QEvent.Type.MouseMove, p, mods)
    mouse(panel, QEvent.Type.MouseButtonRelease, end, mods)
    a, b = panel.canvas.mapToScene(start), panel.canvas.mapToScene(end)
    return b.x() - a.x(), b.y() - a.y()


def last_edit(panel):
    return panel.sock.edits()[-1]


# ---- reading ----


def test_it_reads_the_config_and_shows_the_scene_on_program(ed):
    assert ed.scene_id == "main"
    assert ed.scene_pick.currentText() == "● Main (on program)"
    assert ed.scene_pick.count() == 2
    # Top of the stack first.
    assert layer_names(ed) == ["Mic", "Logo", "Camera"]
    # The mic is sound only: no box on the canvas.
    assert sorted(ed.canvas._boxes) == [0, 1]
    assert not ed.undo_btn.isEnabled()


def test_box_labels_sit_on_a_backing(ed):
    from PySide6.QtWidgets import QGraphicsSimpleTextItem

    assert sorted(ed.canvas._labels) == sorted(ed.canvas._boxes)
    for back in ed.canvas._labels.values():
        (label,) = back.childItems()
        assert isinstance(label, QGraphicsSimpleTextItem)
        assert label.text() in {"Camera", "Logo"}
        # The backing covers the text and is close to opaque.
        assert back.rect().contains(label.mapRectToParent(label.boundingRect()))
        assert back.brush().color().alpha() >= 180
        # The text stands out from its backing.
        text, bg = label.brush().color(), back.brush().color()
        assert abs(text.lightness() - bg.lightness()) > 100


def test_the_selected_box_label_is_on_top_and_clicks_go_through_labels(ed):
    labels = ed.canvas._labels
    # Camera (index 0) is under Logo; selected, its label rises above Logo's.
    assert labels[0].zValue() < labels[1].zValue()
    ed.select(0)
    labels = ed.canvas._labels
    assert labels[0].zValue() > labels[1].zValue()
    top_box = max(b.zValue() for b in ed.canvas._boxes.values())
    assert all(lb.zValue() > top_box for lb in labels.values())
    # A click on a label lands on the box beneath it.
    centre = labels[1].mapToScene(labels[1].rect().center())
    assert ed.canvas.hit(ed.canvas.mapFromScene(centre)) == ("box", 1)


def test_selecting_a_sound_only_item_says_so(ed):
    ed.select(2)
    assert "sound only" in ed.info.text()
    assert ed.form.isHidden()


# ---- the canvas ----


def test_a_drag_moves_a_box_snaps_it_and_sends_one_edit(ed, qtbot):
    y = at(ed, 1700, 90).y()
    # Logo spans x 1600..1800; dragging it 117 px right brings its right edge to 1917.
    start = at(ed, 1700, 90)
    end = QPoint(at(ed, 1817, 90).x(), y)
    drag(ed, start, end)
    settle(qtbot, ed, 1)
    assert ed.sock.edits() == [
        {
            "op": "set-item",
            "scene": "main",
            "index": 1,
            "transform": {"x": 1720, "y": 40, "width": 200, "height": 100},
        }
    ]
    assert ed.sel == 1
    assert ed.canvas.guides == g.NO_GUIDES  # gone after the drop
    assert ed.sock.cfg["scenes"][0]["items"][1]["transform"]["x"] == 1720


def test_ctrl_turns_snapping_off(ed, qtbot):
    start = at(ed, 1700, 90)
    end = QPoint(at(ed, 1817, 90).x(), start.y())
    dx, _ = drag(ed, start, end, mods=Mods.ControlModifier, press_mods=Mods.NoModifier)
    settle(qtbot, ed, 1)
    assert last_edit(ed)["transform"]["x"] == g.tidy(1600 + dx)


def test_guides_show_while_a_snap_holds(ed):
    start = at(ed, 1700, 90)
    mouse(ed, QEvent.Type.MouseButtonPress, start)
    mouse(ed, QEvent.Type.MouseMove, QPoint(at(ed, 1817, 90).x(), start.y()))
    assert ed.canvas.guides.x == 1920
    mouse(ed, QEvent.Type.MouseButtonRelease, QPoint(at(ed, 1817, 90).x(), start.y()))


def test_a_corner_resize_keeps_the_shape(ed, qtbot):
    ed.select(0)
    start = at(ed, 960, 540)  # the camera's bottom-right handle
    assert ed.canvas.hit(start) == ("handle", "se")
    end = QPoint(at(ed, 1300, 540).x(), start.y())
    dx, _ = drag(ed, start, end)
    settle(qtbot, ed, 1)
    w = 960 + dx
    assert last_edit(ed)["transform"] == {
        "x": 0,
        "y": 0,
        "width": g.tidy(w),
        "height": g.tidy(w * 540 / 960),
    }


def test_shift_resizes_a_corner_freely(ed, qtbot):
    ed.select(0)
    start = at(ed, 960, 540)
    end = QPoint(at(ed, 1300, 540).x(), start.y())
    drag(ed, start, end, mods=Mods.ShiftModifier)
    settle(qtbot, ed, 1)
    assert last_edit(ed)["transform"]["height"] == 540


def test_alt_drag_on_a_handle_crops(ed, qtbot):
    ed.select(0)
    start = at(ed, 0, 270)  # the camera's left handle
    end = QPoint(at(ed, 100, 270).x(), start.y())
    dx, _ = drag(ed, start, end, mods=Mods.AltModifier)
    settle(qtbot, ed, 1)
    e = last_edit(ed)
    # 1280 source pixels across 960 canvas pixels.
    want = int(g.js_round(dx * 1280 / 960))
    assert e["crop"] == {"left": want, "top": 0, "right": 0, "bottom": 0}
    moved = want * 960 / 1280
    assert e["transform"] == {
        "x": g.tidy(moved),
        "y": 0,
        "width": g.tidy(960 - moved),
        "height": 540,
    }


def test_a_locked_item_is_selected_but_not_moved(ed, qtbot):
    ed.sock.cfg["scenes"][0]["items"][1]["locked"] = True
    ed.refresh()
    qtbot.waitUntil(lambda: ed.cfg["scenes"][0]["items"][1].get("locked") is True)
    start = at(ed, 1700, 90)
    drag(ed, start, QPoint(at(ed, 1500, 90).x(), start.y()))
    qtbot.wait(50)
    assert ed.sel == 1
    assert ed.sock.edits() == []
    assert ed.canvas._handles == []


def test_a_click_on_the_empty_canvas_clears_the_selection(ed):
    ed.select(1)
    mouse(ed, QEvent.Type.MouseButtonPress, at(ed, 1200, 900))
    mouse(ed, QEvent.Type.MouseButtonRelease, at(ed, 1200, 900))
    assert ed.sel is None


def test_arrow_keys_nudge_and_send_one_edit_when_they_rest(ed, qtbot):
    ed.select(1)
    ed.canvas.setFocus()
    for _ in range(3):
        QTest.keyClick(ed.canvas, Qt.Key.Key_Right)
    QTest.keyClick(ed.canvas, Qt.Key.Key_Down, Mods.ShiftModifier)
    assert ed.sock.edits() == []
    settle(qtbot, ed, 1)
    assert ed.sock.edits() == [
        {
            "op": "set-item",
            "scene": "main",
            "index": 1,
            "transform": {"x": 1603, "y": 50, "width": 200, "height": 100},
        }
    ]


def test_delete_removes_the_selection(ed, qtbot):
    ed.select(1)
    ed.canvas.setFocus()
    QTest.keyClick(ed.canvas, Qt.Key.Key_Delete)
    settle(qtbot, ed, 1)
    assert last_edit(ed) == {"op": "remove-item", "scene": "main", "index": 1}
    assert layer_names(ed) == ["Mic", "Camera"]
    assert ed.sel is None


# ---- layers ----


def test_layers_hide_lock_rename_and_reorder(ed, qtbot):
    logo = ed.layer_row(1)
    ed._layer_clicked(logo, COL_EYE)
    settle(qtbot, ed, 1)
    assert last_edit(ed) == {"op": "set-item", "scene": "main", "index": 1, "visible": False}
    ed._layer_clicked(ed.layer_row(1), COL_LOCK)
    settle(qtbot, ed, 2)
    assert last_edit(ed)["locked"] is True

    ed.rename_layer(1, "  Title ")
    settle(qtbot, ed, 3)
    assert last_edit(ed)["name"] == "Title"
    assert layer_names(ed)[1] == "Title"
    # Back to the source's own name clears the label.
    ed.rename_layer(1, "Logo")
    settle(qtbot, ed, 4)
    assert last_edit(ed) == {"op": "set-item", "scene": "main", "index": 1, "name": None}
    assert "name" not in ed.sock.cfg["scenes"][0]["items"][1]

    # Dragging the top layer (the mic) to the bottom of the list.
    ed.select(2)
    ed.layers.moved.emit(0, 2)
    settle(qtbot, ed, 5)
    assert last_edit(ed) == {"op": "move-item", "scene": "main", "from": 2, "to": 0}
    assert layer_names(ed) == ["Logo", "Camera", "Mic"]
    assert ed.sel == 0  # the selection followed the mic


def test_renaming_in_the_list_sends_the_name(ed, qtbot):
    row = ed.layer_row(0)
    row.setText(COL_NAME, "Cam A")
    settle(qtbot, ed, 1)
    assert last_edit(ed)["name"] == "Cam A"


def test_raise_lower_top_and_bottom(ed, qtbot):
    ed.select(0)
    ed.step_btns["top"].click()
    settle(qtbot, ed, 1)
    assert last_edit(ed) == {"op": "move-item", "scene": "main", "from": 0, "to": 2}
    assert ed.sel == 2
    ed.step_btns["down"].click()
    settle(qtbot, ed, 2)
    assert last_edit(ed) == {"op": "move-item", "scene": "main", "from": 2, "to": 1}
    assert ed.sel == 1


# ---- the transform panel ----


def test_exact_numbers(ed, qtbot):
    ed.select(1)
    assert ed.rect_fields["x"].value() == 1600
    ed.rect_fields["x"].setValue(100.25)
    settle(qtbot, ed, 1)
    assert last_edit(ed)["transform"] == {"x": 100.25, "y": 40, "width": 200, "height": 100}
    ed.rect_fields["w"].setValue(0)
    settle(qtbot, ed, 2)
    assert last_edit(ed)["transform"]["width"] == 1  # never nothing


def test_crop_rotation_fit_and_opacity(ed, qtbot):
    ed.select(0)
    ed.crop_fields["top"].setValue(20)
    settle(qtbot, ed, 1)
    assert last_edit(ed)["crop"] == {"left": 0, "top": 20, "right": 0, "bottom": 0}
    ed.rotation.activated.emit(ed.rotation.findData(90))
    settle(qtbot, ed, 2)
    assert last_edit(ed)["rotation"] == 90
    ed.fit.activated.emit(ed.fit.findData("contain"))
    settle(qtbot, ed, 3)
    assert last_edit(ed)["transform"]["fit"] == "contain"
    assert ed.anchor.isEnabled()
    ed.anchor.activated.emit(ed.anchor.findData("top-left"))
    settle(qtbot, ed, 4)
    assert last_edit(ed)["transform"]["anchor"] == "top-left"
    ed.opacity.setValue(50)
    settle(qtbot, ed, 5)
    assert last_edit(ed)["alpha"] == 0.5


def test_a_crop_that_leaves_nothing_is_refused_here(ed, qtbot):
    ed.select(0)
    ed.crop_fields["left"].setValue(700)
    ed.crop_fields["right"].setValue(600)
    qtbot.wait(50)
    assert [e["crop"]["left"] for e in ed.sock.edits()] == [700]
    assert "leaves nothing" in ed.message.text()


def test_fit_fill_and_source_size(ed, qtbot):
    ed.select(1)
    ed.fill_canvas()
    settle(qtbot, ed, 1)
    assert last_edit(ed)["transform"] == {"x": 0, "y": 0, "width": 1920, "height": 1080}
    ed.select(0)
    ed.source_size()
    settle(qtbot, ed, 2)
    assert last_edit(ed)["transform"] == {"x": 0, "y": 0, "width": 1280, "height": 720}
    ed.fit_canvas()
    settle(qtbot, ed, 3)
    assert last_edit(ed)["transform"] == {"x": 0, "y": 0, "width": 1920, "height": 1080}


# ---- items ----


def test_add_an_existing_source_or_a_nested_scene(ed, qtbot):
    ed.add_existing("source:cam")
    settle(qtbot, ed, 1)
    # At its own size, centred.
    assert last_edit(ed) == {
        "op": "add-item",
        "scene": "main",
        "index": 3,
        "item": {"source": "cam", "transform": {"x": 320, "y": 180, "width": 1280, "height": 720}},
    }
    assert ed.sel == 3
    ed.add_existing("source:mic")
    settle(qtbot, ed, 2)
    assert last_edit(ed)["item"] == {"source": "mic"}  # no box for sound
    ed.add_existing("scene:brb")
    settle(qtbot, ed, 3)
    assert last_edit(ed)["item"]["scene"] == "brb"


def test_create_a_source_as_one_change(ed, qtbot):
    ed.create_source("text", "Title", {"text": "Hello", "width": 800, "height": 120, "size": 64})
    settle(qtbot, ed, 1)
    op = last_edit(ed)
    assert op["op"] == "batch"
    assert op["ops"][0]["source"] == {
        "id": "title",
        "name": "Title",
        "kind": "text",
        "text": "Hello",
        "width": 800,
        "height": 120,
        "size": 64,
    }
    assert op["ops"][1]["item"]["transform"] == {"x": 560, "y": 480, "width": 800, "height": 120}
    # One undo takes both back.
    ed.history("edit.undo")
    settle(qtbot, ed)
    assert [s["id"] for s in ed.cfg["sources"]] == ["cam", "logo", "mic"]


def test_overlay_in_the_add_dialog_opens_the_picker_and_adds_a_browser_source(
    ed, qtbot, monkeypatch
):
    from castwright_booth.editor.panel import AddDialog, OverlayDialog

    d = AddDialog(ed.cfg, ed.scene(), ed)
    d.overlay_btn.click()
    assert d.choice == ("overlay", None)

    url = "http://127.0.0.1:9/overlays/leaderboard?token=t0&limit=3"
    picked = []

    def exec_(self):
        picked.append(self)
        self.choice = ("Gifters", {"url": url, "width": 600, "height": 400})
        return OverlayDialog.DialogCode.Accepted

    monkeypatch.setattr(AddDialog, "exec", lambda self: (self._overlay(), 1)[1])
    monkeypatch.setattr(OverlayDialog, "exec", exec_)
    monkeypatch.setattr(OverlayDialog, "__init__", lambda self, *a, **k: QDialog.__init__(self))
    ed.show_add()
    assert picked
    settle(qtbot, ed, 1)
    op = last_edit(ed)
    assert op["ops"][0]["source"] == {
        "id": "gifters",
        "name": "Gifters",
        "kind": "browser",
        "url": url,
        "width": 600,
        "height": 400,
    }
    assert op["ops"][1]["item"]["source"] == "gifters"


def open_add(ed, qtbot):
    from castwright_booth.editor.panel import AddDialog

    d = AddDialog(ed.cfg, ed.scene(), ed, load_devices=ed.load_audio_devices)
    d.kind.setCurrentIndex(d.kind.findData("pipewire-audio"))
    return d


def test_add_an_audio_source_from_the_engines_devices(ed, qtbot):
    d = open_add(ed, qtbot)
    pick = d.inputs["node"]
    qtbot.waitUntil(lambda: pick.findData("alsa_input.dji") >= 0)
    labels = [pick.itemText(i) for i in range(pick.count()) if pick.itemData(i)]
    assert labels == [
        "System audio: whatever is playing (now LG TV)",
        "Input: DJI Mic (default)",
        "Input: ClearClick",
        "Output: LG TV (default)",
    ]
    assert d.values() == {"node": "@DEFAULT_MONITOR@"}  # System audio by default
    assert pick.lineEdit().cursorPosition() == 0  # read from the start
    pick.setCurrentIndex(pick.findData("alsa_input.dji"))
    d._create()
    assert d.choice == ("new", ("pipewire-audio", "DJI Mic", {"node": "alsa_input.dji"}))
    ed.create_source(*d.choice[1])
    settle(qtbot, ed, 1)
    op = last_edit(ed)
    assert op["ops"][0]["source"] == {
        "id": "dji-mic",
        "name": "DJI Mic",
        "kind": "pipewire-audio",
        "node": "alsa_input.dji",
    }
    assert op["ops"][1]["item"] == {"source": "dji-mic"}  # sound only: no box


def test_the_picker_says_which_devices_already_have_a_source(ed, qtbot):
    ed.cfg["sources"][2]["node"] = "alsa_input.dji"  # the stand-in's mic
    d = open_add(ed, qtbot)
    pick = d.inputs["node"]
    qtbot.waitUntil(lambda: pick.findData("alsa_input.dji") >= 0)
    assert pick.itemText(pick.findData("alsa_input.dji")) == (
        "Input: DJI Mic (default) · already the source Mic"
    )
    assert "already" not in pick.itemText(pick.findData("alsa_input.tuner"))


def test_system_audio_and_a_typed_node_work_without_the_device_list(ed, qtbot):
    ed.sock.no_devices = True
    d = open_add(ed, qtbot)
    pick = d.inputs["node"]
    qtbot.wait(100)
    assert pick.itemData(0) == "@DEFAULT_MONITOR@"
    d._create()
    assert d.choice == ("new", ("pipewire-audio", "System audio", {"node": "@DEFAULT_MONITOR@"}))
    pick.setEditText("alsa_input.unplugged")
    d._create()
    assert d.choice[1][2] == {"node": "alsa_input.unplugged"}
    assert d.choice[1][1] == "alsa_input.unplugged"


def test_duplicate_and_remove_buttons(ed, qtbot):
    ed.select(1)
    ed.dup_btn.click()
    settle(qtbot, ed, 1)
    assert last_edit(ed)["op"] == "add-item"
    assert last_edit(ed)["item"]["transform"]["x"] == 1632
    assert ed.sel == 2
    ed.remove_btn.click()
    settle(qtbot, ed, 2)
    assert last_edit(ed) == {"op": "remove-item", "scene": "main", "index": 2}


# ---- scenes ----


def test_new_duplicate_rename_and_delete_scenes(ed, qtbot, monkeypatch):
    monkeypatch.setattr(ed, "ask_text", lambda *a: "Intro")
    ed.new_btn.click()
    settle(qtbot, ed, 1)
    assert last_edit(ed)["scene"] == {"id": "intro", "name": "Intro", "items": []}
    qtbot.waitUntil(lambda: ed.scene_id == "intro")
    ed.dup_scene_btn.click()
    settle(qtbot, ed, 2)
    assert last_edit(ed) == {
        "op": "duplicate-scene",
        "id": "intro",
        "new_id": "intro-copy",
        "name": "Intro copy",
    }
    qtbot.waitUntil(lambda: ed.scene_id == "intro-copy")
    monkeypatch.setattr(ed, "ask_text", lambda *a: "Outro")
    ed.rename_btn.click()
    settle(qtbot, ed, 3)
    assert last_edit(ed) == {"op": "rename-scene", "id": "intro-copy", "name": "Outro"}
    assert "Outro" in [ed.scene_pick.itemText(i) for i in range(ed.scene_pick.count())]
    ed.delete_btn.click()
    settle(qtbot, ed, 4)
    assert last_edit(ed) == {"op": "remove-scene", "id": "intro-copy"}
    # Back to the scene on program.
    qtbot.waitUntil(lambda: ed.scene_id == "main")


def test_picking_another_scene_shows_its_items(ed):
    ed.select(1)
    ed.scene_pick.activated.emit(ed.scene_pick.findData("brb"))
    assert ed.scene_id == "brb"
    assert ed.sel is None
    assert layer_names(ed) == ["This scene is empty."]


# ---- undo and redo ----


def test_undo_and_redo_are_the_engines(ed, qtbot):
    ed.select(1)
    ed.rect_fields["y"].setValue(300)
    settle(qtbot, ed, 1)
    assert ed.undo_btn.isEnabled() and not ed.redo_btn.isEnabled()
    ed.undo_btn.click()
    settle(qtbot, ed)
    assert ed.cfg["scenes"][0]["items"][1]["transform"]["y"] == 40
    assert ed.rect_fields["y"].value() == 40
    assert ed.redo_btn.isEnabled()
    ed.redo_btn.click()
    settle(qtbot, ed)
    assert ed.rect_fields["y"].value() == 300
    assert ed.sock.methods().count("edit.undo") == 1
    assert ed.sock.methods().count("edit.redo") == 1


def test_ctrl_z_undoes_from_the_canvas(ed, qtbot):
    ed.select(1)
    ed.rect_fields["y"].setValue(300)
    settle(qtbot, ed, 1)
    ed.canvas.setFocus()
    QTest.keyClick(ed.canvas, Qt.Key.Key_Z, Mods.ControlModifier)
    settle(qtbot, ed)
    assert "edit.undo" in ed.sock.methods()
    QTest.keyClick(ed.canvas, Qt.Key.Key_Z, Mods.ControlModifier | Mods.ShiftModifier)
    settle(qtbot, ed)
    assert "edit.redo" in ed.sock.methods()
    assert ed.cfg["scenes"][0]["items"][1]["transform"]["y"] == 300


def test_ctrl_z_in_a_number_field_is_the_fields_own(ed, qtbot):
    ed.select(1)
    ed.rect_fields["y"].setValue(300)
    settle(qtbot, ed, 1)
    ed.rect_fields["x"].setFocus()
    QTest.keyClick(ed.rect_fields["x"], Qt.Key.Key_Z, Mods.ControlModifier)
    qtbot.wait(20)
    assert "edit.undo" not in ed.sock.methods()


def test_another_clients_edit_shows_up(ed, qtbot):
    ed.sock.cfg["scenes"][0]["name"] = "Main show"
    ed.sock.seq += 1
    ed.engine.on_message({"event": "scene.edited", "data": {}})
    settle(qtbot, ed)
    assert ed.scene_pick.currentText() == "● Main show (on program)"


def test_a_refused_edit_is_said_and_the_canvas_goes_back(ed, qtbot):
    ed.sock.refuse = "on air"
    ed.select(1)
    ed.rect_fields["x"].setValue(10)
    qtbot.waitUntil(lambda: "refused" in ed.message.text())
    assert "on air" in ed.message.text()
    qtbot.waitUntil(lambda: ed.rect_fields["x"].value() == 1600)
    assert ed.canvas.rect_of(1).x == 1600


# ---- filters ----


def test_filters_add_switch_off_and_set(ed, qtbot, monkeypatch):
    ed.select(0)
    qtbot.waitUntil(lambda: ed.filter_kinds is not None)
    ed.add_filter("color-correction")
    settle(qtbot, ed, 1)
    assert last_edit(ed)["filters"] == [
        {"type": "color-correction", "brightness": 0, "contrast": 1}
    ]
    # A mask needs its file first.
    monkeypatch.setattr(ed, "ask_text", lambda *a: "/masks/round.png")
    ed.add_filter("image-mask")
    settle(qtbot, ed, 2)
    assert last_edit(ed)["filters"][1] == {"type": "image-mask", "path": "/masks/round.png"}

    from PySide6.QtWidgets import QCheckBox, QLineEdit

    on = ed.filters_box.findChild(QCheckBox, "filter-on-0-on")
    on.setChecked(False)
    settle(qtbot, ed, 3)
    assert last_edit(ed)["filters_off"] == [
        {"type": "color-correction", "brightness": 0, "contrast": 1}
    ]

    field = ed.filters_box.findChild(QLineEdit, "filter-off-0-brightness")
    field.setText("9")
    field.editingFinished.emit()
    settle(qtbot, ed, 4)
    assert last_edit(ed)["filters_off"][0]["brightness"] == 1  # clamped to its range


def test_without_an_engine_it_says_so(qtbot):
    panel = SceneEditor()
    qtbot.addWidget(panel)
    assert layer_names(panel) == ["Not connected"]
    assert not panel.undo_btn.isEnabled()


@pytest.mark.parametrize("index", [0, 1, 2])
def test_losing_the_engine_with_a_layer_selected_says_not_connected(ed, qtbot, index):
    # The desk died with SIGSEGV when the engine restarted under it (booth#132): emptying
    # the layer list moved the selection onto the next row, that "picked" it, and the pick
    # emptied the list again from inside the first clear, freeing rows twice.
    ed.select(index)
    assert ed.layers.selectedItems()
    picked = []
    ed.layers.picked.connect(lambda row: picked.append(row))
    ed.sock.disconnected.emit()
    assert not ed.is_open
    assert layer_names(ed) == ["Not connected"]
    assert picked == []
    assert ed.sel == index  # still picked for when the engine comes back


def test_layers_and_transform_go_under_the_canvas_when_the_editor_is_tall_and_narrow(ed, qtbot):
    # The left column of the default layout on the bench's small display (booth#24).
    ed.resize(787, 675)
    qtbot.waitUntil(lambda: ed.split.orientation() == Qt.Orientation.Vertical)
    qtbot.wait(20)
    assert ed.canvas.width() > 700
    # Side by side under it.
    assert ed.layers.mapTo(ed, ed.layers.rect().topLeft()).y() > ed.canvas.height()
    assert ed.props_scroll.mapTo(ed, ed.props_scroll.rect().topLeft()).x() > ed.layers.width()
    assert ed.props_scroll.height() > 150
    # A wide editor (the big screen) has them beside the canvas again.
    ed.resize(1600, 700)
    qtbot.waitUntil(lambda: ed.split.orientation() == Qt.Orientation.Horizontal)
    qtbot.wait(20)
    assert ed.canvas.width() > 900
    # One over the other, beside it.
    assert ed.layers.mapTo(ed, ed.layers.rect().topLeft()).x() > ed.canvas.width()
    assert ed.props_scroll.mapTo(ed, ed.props_scroll.rect().topLeft()).y() > ed.layers.height()


# ---- camera controls (castwright#439) ----


def test_a_camera_item_shows_its_controls_and_others_dont(ed, qtbot):
    from test_camera_controls import FakePixy

    ed.sock.cfg["sources"][0].update({"id": "pixy", "kind": "v4l2", "device": "/dev/video0"})
    ed.sock.cfg["scenes"][0]["items"][0]["source"] = "pixy"
    ed.sock.cfg["sizes"] = {"pixy": [1280, 720]}
    pixy = FakePixy()
    ed.camera.set_backend(pixy.get, pixy.post)
    ed.refresh()
    qtbot.waitUntil(lambda: not ed._reading)
    ed.select(0)
    assert not ed.camera.isHidden()
    assert ed.camera.source == "pixy"
    ed.select(1)
    assert ed.camera.isHidden(), "a colour source has no camera"
    ed.select(None)
    assert ed.camera.isHidden()


def test_a_mevo_stream_is_a_camera_and_a_plain_stream_isnt(ed, qtbot):
    from castwright_booth.editor.model import camera_source

    cfg = {
        "sources": [
            {"id": "mevo", "kind": "srt", "uri": "srt://192.168.7.33:4201", "camera": "mevo"},
            {"id": "relay", "kind": "srt", "uri": "srt://192.168.7.33:4201"},
        ]
    }
    assert camera_source({"source": "mevo"}, cfg) == "mevo"
    assert camera_source({"source": "relay"}, cfg) is None


# ---- the picture behind the boxes (booth#187) ----


def pick_scene(panel, sid):
    panel.scene_pick.activated.emit(panel.scene_pick.findData(sid))
    assert panel.scene_id == sid


def test_a_scene_off_program_shows_its_own_still_behind_the_boxes(qtbot, ed):
    stills = ed.sock.stills
    assert ed.on_program() and not stills.asked_for(), "on program: the program stream, no stills"
    pick_scene(ed, "brb")
    qtbot.waitUntil(lambda: ed.canvas.still_shown)
    assert stills.asked_for() and set(stills.asked_for()) == {"brb"}
    assert all(w <= 640 for _s, w, _t in stills.asked), "the engine draws 640 at most"
    # It keeps coming, about once a second, one at a time.
    qtbot.waitUntil(lambda: len(stills.asked_for("brb")) >= 3, timeout=5000)
    gaps = [b[2] - a[2] for a, b in zip(stills.asked, stills.asked[1:], strict=False)]
    assert min(gaps) > 0.8, gaps
    assert stills.most == 1
    assert not ed.preview_note.isVisible(), "every source live: nothing to say"

    # Back to the scene on program: the stills stop.
    pick_scene(ed, "main")
    n = len(stills.asked)
    qtbot.wait(1500)
    assert len(stills.asked) <= n + 1, "at most the one already asked for"


def test_hidden_the_editor_stops_asking(qtbot, ed):
    stills = ed.sock.stills
    pick_scene(ed, "brb")
    qtbot.waitUntil(lambda: len(stills.asked_for("brb")) >= 1)
    ed.hide()
    assert not ed.canvas.still_shown
    n = len(stills.asked)
    qtbot.wait(1500)
    assert len(stills.asked) <= n + 1


def test_the_preview_says_which_sources_arent_live(qtbot, ed):
    # Another scene on program, so "main" (the camera and the logo) is the one off program.
    ed.sock.stills.down = {"cam"}
    ed.engine.state["program"] = {"scene": "brb"}
    ed.render()
    assert not ed.on_program()
    qtbot.waitUntil(lambda: ed.preview_note.isVisible())
    assert ed.preview_note.text() == "Preview (off program). Not live: Camera (placeholder)"
    assert ed.canvas.still_shown
    ed.sock.stills.down = set()
    qtbot.waitUntil(lambda: not ed.preview_note.isVisible(), timeout=5000)


def test_without_the_full_token_it_says_why_there_is_no_preview(qtbot, ed):
    ed.sock.stills.refuse = {"code": 403, "message": "the overlay token can't draw stills"}
    pick_scene(ed, "brb")
    qtbot.waitUntil(lambda: ed.preview_note.isVisible())
    assert "full API token" in ed.preview_note.text()
    assert not ed.canvas.still_shown
