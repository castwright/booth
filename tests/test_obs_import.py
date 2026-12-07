"""Import from OBS… (desk#58) against the stand-in engine: pick, preview, replace or merge,
Undo, notes that lead to their source, and the walk through the window captures."""

from __future__ import annotations

import json

import pytest
from PySide6.QtCore import Qt

from castwright_desk.editor.obs_import import ObsImportDialog, read_notes, where
from fake_obs_import import FIXTURES, OBS_DIR
from test_editor_panel import ed, settle  # noqa: F401  (the fixture)

BENCH = f"{OBS_DIR}/BENCH.json"


def open_dialog(ed, qtbot) -> ObsImportDialog:  # noqa: F811
    d = ed.show_obs_import()
    assert d is not None
    qtbot.waitUntil(lambda: not d.folder.text().startswith("Looking"))
    return d


def preview_bench(ed, qtbot) -> ObsImportDialog:  # noqa: F811
    d = open_dialog(ed, qtbot)
    d.collections.setCurrentRow(0)
    assert d.collections.currentItem().data(Qt.ItemDataRole.UserRole) == BENCH
    d.preview_btn.click()
    qtbot.waitUntil(lambda: d.pages.currentWidget() is d.preview_page)
    return d


def apply(ed, qtbot, d: ObsImportDialog, mode: str) -> None:  # noqa: F811
    (d.replace_radio if mode == "replace" else d.merge_radio).setChecked(True)
    d.apply_btn.click()
    qtbot.waitUntil(lambda: d.pages.currentWidget() is d.done_page)
    settle(qtbot, ed)


def rows(w) -> list[str]:
    return [w.item(i).text() for i in range(w.count())]


def tree_rows(d: ObsImportDialog) -> dict[str, list[str]]:
    out = {}
    for i in range(d.tree.topLevelItemCount()):
        top = d.tree.topLevelItem(i)
        out[top.text(0)] = [top.child(j).text(0) for j in range(top.childCount())]
    return out


# ---- notes ----


def test_notes_as_objects_or_as_the_clis_strings():
    scenes = [{"id": "live", "name": "Live"}]
    sources = [{"id": "chat-window", "name": "Chat window"}, {"id": "mic", "name": "Mic"}]
    objs = read_notes(
        [
            {"text": "a", "source": "mic", "action": "check"},
            {"text": "b", "scene": "live"},
            {"nope": 1},
            7,
        ],
        scenes,
        sources,
    )
    assert [(n.text, n.source, n.scene, n.needs_action) for n in objs] == [
        ("a", "mic", None, True),
        ("b", None, "live", False),
    ]
    strs = read_notes(
        [
            "`Chat window`: window capture — pick the window once when the engine first starts it",
            "`Mic`: OBS used the default device; name the PipeWire node in `node`",
            "`Alerts`: OBS's custom CSS isn't injected; the page shows as it is served",
            "scene `Live`: item `Mic` was left out (its source didn't import)",
            "global audio device `desktop-1` isn't imported",
        ],
        scenes,
        sources,
    )
    assert [(n.source, n.scene, n.action) for n in strs] == [
        ("chat-window", None, "pick-window"),
        ("mic", None, "check"),
        (None, None, None),
        ("mic", "live", None),
        (None, None, None),
    ]


def test_where_a_note_leads():
    cfg = {
        "scenes": [
            {"id": "a", "items": [{"source": "x"}]},
            {"id": "b", "items": [{"source": "y"}, {"source": "x"}]},
        ]
    }
    assert where(cfg, None, "x") == ("a", 0)
    assert where(cfg, "b", "x") == ("b", 1)
    assert where(cfg, "b", None) == ("b", None)
    assert where(cfg, "gone", "y") == ("b", 0)
    assert where(cfg, None, "nowhere") == ("", None)
    assert where(None, "a", "x") == ("", None)


# ---- picking ----


def test_it_lists_obs_folder_on_the_engines_machine(ed, qtbot):  # noqa: F811
    d = open_dialog(ed, qtbot)
    assert OBS_DIR in d.folder.text()
    assert [r.split("   ")[0] for r in rows(d.collections)] == ["BENCH", "Untitled"]
    assert d.collections.item(0).toolTip() == BENCH
    assert d.preview_btn.isEnabled()
    # One dialog at a time: asking again brings it forward.
    assert ed.show_obs_import() is d


def test_no_obs_on_the_engines_machine_points_at_browse(ed, qtbot):  # noqa: F811
    ed.sock.obs.dir = None
    d = open_dialog(ed, qtbot)
    assert "isn't installed" in d.folder.text()
    assert d.collections.count() == 0
    assert not d.preview_btn.isEnabled()
    assert d.browse_btn.isEnabled()


def test_an_engine_without_the_import_says_so(ed, qtbot):  # noqa: F811
    ed.sock.obs.refuse = "no method `import.obs.collections`"
    d = ed.show_obs_import()
    qtbot.waitUntil(lambda: d.status.isVisible())
    assert "castwright#282" in d.status.text()


def test_browse_sends_the_file_whole(ed, qtbot, monkeypatch):  # noqa: F811
    d = open_dialog(ed, qtbot)
    path = str(FIXTURES / "obs-bench.json")
    monkeypatch.setattr(
        "castwright_desk.editor.obs_import.QFileDialog.getOpenFileName", lambda *a, **k: (path, "")
    )
    d.browse_btn.click()
    qtbot.waitUntil(lambda: d.pages.currentWidget() is d.preview_page)
    call = [c for c in ed.sock.calls if c["method"] == "import.obs.preview"][-1]
    assert call["params"] == {"collection": json.loads((FIXTURES / "obs-bench.json").read_text())}
    assert "BENCH" in d.preview_title.text()


@pytest.mark.parametrize(
    ("text", "said"), [("{not json", "Couldn't read"), ('{"a": 1}', "isn't an OBS scene")]
)
def test_browse_to_something_else_says_so(ed, qtbot, tmp_path, text, said):  # noqa: F811
    d = open_dialog(ed, qtbot)
    f = tmp_path / "other.json"
    f.write_text(text)
    d.read_file(str(f))
    assert said in d.status.text()
    assert d.pages.currentWidget() is d.pick_page
    assert not [c for c in ed.sock.calls if c["method"] == "import.obs.preview"]


# ---- preview ----


def test_preview_shows_scenes_sources_and_notes_needing_action_first(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    t = tree_rows(d)
    assert t["5 scenes"] == ["Starting", "Live", "Chat", "Overlay", "BRB"]
    assert "Rekordbox" in t["7 sources"] and "Game" not in t["7 sources"]
    notes = rows(d.preview_notes)
    assert [n[0] for n in notes] == ["⚠", "⚠", "⚠", "·", "·", "·"]
    assert "pick the window" in notes[0]
    assert any("custom CSS" in n for n in notes)
    assert any("game_capture" in n for n in notes)
    # Picking a note finds what it's about in the preview.
    d.preview_notes.setCurrentRow(0)
    assert d.tree.currentItem().text(0) == "Rekordbox"
    # Nothing changed yet.
    assert len(ed.cfg["scenes"]) == 2
    assert not ed.sock.edits()


def test_back_goes_to_the_list(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    d.back_btn.click()
    assert d.pages.currentWidget() is d.pick_page


def test_the_mode_says_what_happens_to_the_scenes_there(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    assert d.merge_radio.isChecked()
    assert "join the 2 scenes" in d.mode_note.text()
    assert d.apply_btn.text() == "Merge in"
    d.replace_radio.setChecked(True)
    assert "2 scenes there now and their sources go" in d.mode_note.text()
    assert d.apply_btn.text() == "Replace"


# ---- applying ----


def test_merge_adds_beside_and_numbers_taken_names(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    apply(ed, qtbot, d, "merge")
    call = [c for c in ed.sock.calls if c["method"] == "import.obs.apply"][-1]
    assert call["params"] == {"path": BENCH, "mode": "merge"}
    names = [s["name"] for s in ed.cfg["scenes"]]
    assert names == ["Main", "Be right back", "Starting", "Live", "Chat", "Overlay", "BRB"]
    assert "Camera (2)" in [s["name"] for s in ed.cfg["sources"]]
    assert "Merged in 5 scenes and 7 sources" in d.done_title.text()
    assert "Camera → Camera (2)" in d.done_title.text()
    # The editor's own scenes are still there, and the editor shows them all.
    assert ed.scene_pick.count() == 7


def test_replace_then_undo_puts_the_scenes_back(ed, qtbot):  # noqa: F811
    before = [s["id"] for s in ed.cfg["scenes"]]
    d = preview_bench(ed, qtbot)
    apply(ed, qtbot, d, "replace")
    assert [s["id"] for s in ed.cfg["scenes"]] == ["starting", "live", "chat", "overlay", "brb"]
    assert "Replaced the scenes with 5 scenes" in d.done_title.text()
    assert d.undo_btn.isEnabled()
    d.undo_btn.click()
    settle(qtbot, ed)
    assert [s["id"] for s in ed.cfg["scenes"]] == before
    assert "undone" in d.status.text()
    assert not d.undo_btn.isEnabled()


def test_undo_waits_for_no_change_since(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    apply(ed, qtbot, d, "merge")
    ed.rename_scene("Changed after")
    settle(qtbot, ed, 1)
    d._render()
    assert not d.undo_btn.isEnabled()
    assert "editor's Undo" in d.undo_btn.toolTip()
    d.undo()
    assert "edit.undo" not in ed.sock.methods()


def test_a_refused_import_is_said_and_stays_on_the_preview(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    ed.sock.obs.refuse = "the config couldn't be saved"
    d.apply_btn.click()
    qtbot.waitUntil(lambda: "Couldn't import it" in d.status.text())
    assert d.pages.currentWidget() is d.preview_page
    assert d.apply_btn.isEnabled()


def test_show_goes_to_the_source_in_the_editor(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    apply(ed, qtbot, d, "replace")
    mic = next(i for i, n in enumerate(d.notes) if n.source == "mic")
    d.done_notes.setCurrentRow(mic)
    assert d.show_btn.isEnabled()
    d.show_btn.click()
    qtbot.waitUntil(lambda: ed.scene_id == "starting" and ed.sel == 2)
    assert ed.item()["source"] == "mic"
    # A note about nothing in particular has no Show.
    general = next(i for i, n in enumerate(d.notes) if not (n.source or n.scene))
    d.done_notes.setCurrentRow(general)
    assert not d.show_btn.isEnabled()


def test_cli_style_string_notes_still_lead_to_their_source(ed, qtbot):  # noqa: F811
    ed.sock.obs.string_notes = True
    d = preview_bench(ed, qtbot)
    assert rows(d.preview_notes)[0].startswith("⚠")
    apply(ed, qtbot, d, "replace")
    chat = next(i for i, n in enumerate(d.notes) if n.source == "chat-window")
    d.done_notes.setCurrentRow(chat)
    d.show_btn.click()
    qtbot.waitUntil(lambda: ed.scene_id == "chat" and ed.sel == 0)


# ---- window captures ----


def test_the_walk_through_the_window_captures(ed, qtbot):  # noqa: F811
    d = preview_bench(ed, qtbot)
    apply(ed, qtbot, d, "replace")
    assert d.windows_btn.isVisibleTo(d)
    assert d.windows_btn.text() == "Pick 2 windows…"
    d.windows_btn.click()
    wp = ed.window_pass
    qtbot.waitUntil(lambda: wp.isVisible() and ed.scene_id == "live")
    assert ed.item()["source"] == "rekordbox"
    assert "Window 1 of 2: Rekordbox" in wp.text.text()
    assert not wp.prev_btn.isEnabled()
    wp.next_btn.click()
    qtbot.waitUntil(lambda: ed.scene_id == "chat")
    assert ed.item()["source"] == "chat-window"
    assert "Window 2 of 2: Chat window" in wp.text.text()
    assert not wp.next_btn.isEnabled()
    wp.prev_btn.click()
    qtbot.waitUntil(lambda: ed.scene_id == "live")
    wp.done_btn.click()
    assert not wp.isVisible()
    # The dialog closed as the walk began.
    qtbot.waitUntil(lambda: ed.obs_dialog is None)


def test_no_window_captures_no_walk(ed, qtbot):  # noqa: F811
    d = open_dialog(ed, qtbot)
    d.collections.setCurrentRow(1)
    d.preview_btn.click()
    qtbot.waitUntil(lambda: d.pages.currentWidget() is d.preview_page)
    assert rows(d.preview_notes) == ["Nothing to note: everything carries over."]
    apply(ed, qtbot, d, "merge")
    assert not d.windows_btn.isVisibleTo(d)


# ---- elsewhere ----


def test_another_clients_import_is_said(ed, qtbot):  # noqa: F811
    ed.engine.on_message({"event": "import.obs.applied", "data": {"mode": "replace", "scenes": 10}})
    assert "replaced the scenes with 10 scenes" in ed.message.text()


def test_not_connected_no_import(ed, qtbot):  # noqa: F811
    ed.set_engine(None)
    assert not ed.obs_btn.isEnabled()
    assert ed.show_obs_import() is None
