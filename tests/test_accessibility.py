# ruff: noqa: F811  (the `ed` fixture comes from test_editor_panel and each test names it)
"""The booth without a mouse: every control has a name a screen reader can say, and the scene
editor's layers can be picked, shown, hidden, locked and renamed from the keyboard
(castwright/booth#105)."""

from __future__ import annotations

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSlider,
    QAbstractSpinBox,
    QComboBox,
    QLineEdit,
    QScrollBar,
    QWidget,
)

from castwright_booth.editor.panel import COL_EYE, COL_LOCK, COL_NAME
from castwright_booth.window import MainWindow
from test_editor_panel import ed, last_edit, settle  # noqa: F401 (ed is a fixture)

INTERACTIVE = (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSlider,
    QAbstractSpinBox,
    QComboBox,
    QLineEdit,
)


def unnamed(root: QWidget) -> list[str]:
    """Every shown interactive widget under ``root`` a screen reader has no name for."""
    out = []
    for w in root.findChildren(QWidget):
        if not isinstance(w, INTERACTIVE) or not w.isVisibleTo(root):
            continue
        # Screen readers announce scroll bars by their role; Qt gives them no name.
        if isinstance(w, QScrollBar):
            continue
        # A combo box's line edit and a spin box's are named through their owner.
        if isinstance(w, QLineEdit) and isinstance(w.parent(), (QComboBox, QAbstractSpinBox)):
            continue
        iface = QAccessible.queryAccessibleInterface(w)
        name = iface.text(QAccessible.Text.Name).strip() if iface else ""
        if not name:
            label = w.objectName() or type(w).__name__
            out.append(f"{label} ({type(w).__name__}) under {type(w.parent()).__name__}")
    return out


def test_the_main_window_names_every_control(qtbot, settings):
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    assert unnamed(window) == []


def mnemonic(text: str) -> str | None:
    """The letter after a lone ``&`` in a menu label (``&&`` is a literal ampersand)."""
    i = text.replace("&&", "").find("&")
    return text.replace("&&", "")[i + 1].lower() if i >= 0 else None


def test_no_two_menu_items_share_a_mnemonic(qtbot, settings):
    # Two the same and Alt+letter only cycles between them (booth#128).
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    menus = [window.menu, *(a.menu() for a in window.menu.actions() if a.menu())]
    for menu in menus:
        letters = [m for a in menu.actions() if (m := mnemonic(a.text()))]
        assert len(letters) == len(set(letters)), [a.text() for a in menu.actions()]


def test_the_scene_editor_names_every_control(ed):
    assert unnamed(ed) == []
    ed.select(1)
    assert unnamed(ed) == []


def test_layer_cells_say_what_they_do(ed):
    row = ed.layer_row(1)
    name = row.text(COL_NAME)
    text = Qt.ItemDataRole.AccessibleTextRole
    assert row.data(COL_EYE, text) == f"Hide {name}"
    assert row.data(COL_LOCK, text) == f"Lock {name}"
    headers = ed.layers.headerItem()
    assert [headers.text(c) for c in range(3)] == ["Shown", "Locked", "Name"]


def test_the_arrow_keys_pick_a_layer_and_open_its_properties(ed, qtbot):
    assert ed.sel is None
    ed.layers.setFocus()
    ed.layers.setCurrentItem(ed.layer_row(0))
    assert ed.sel == 0
    QTest.keyClick(ed.layers, Qt.Key.Key_Down)
    target = ed.layers.currentItem().data(COL_NAME, Qt.ItemDataRole.UserRole)
    assert ed.sel == target
    assert ed.canvas.accessibleDescription().startswith(f"{len(ed.scene()['items'])} items")
    assert "Selected:" in ed.canvas.accessibleDescription()


def test_a_screen_reader_selecting_a_row_picks_the_layer(ed):
    row = ed.layer_row(1)
    index = ed.layers.indexFromItem(row)
    ed.layers.selectionModel().select(
        index,
        QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
    )
    assert ed.sel == 1


def test_space_hides_and_l_locks_the_current_layer(ed, qtbot):
    ed.layers.setFocus()
    ed.layers.setCurrentItem(ed.layer_row(1))
    QTest.keyClick(ed.layers, Qt.Key.Key_Space)
    settle(qtbot, ed, 1)
    assert last_edit(ed) == {"op": "set-item", "scene": "main", "index": 1, "visible": False}
    ed.layers.setCurrentItem(ed.layer_row(1))
    QTest.keyClick(ed.layers, Qt.Key.Key_L)
    settle(qtbot, ed, 2)
    assert last_edit(ed)["locked"] is True


def test_f2_renames_the_current_layer(ed):
    ed.layers.setFocus()
    ed.layers.setCurrentItem(ed.layer_row(1))
    QTest.keyClick(ed.layers, Qt.Key.Key_F2)
    assert ed.layers.isPersistentEditorOpen(ed.layer_row(1), COL_NAME) or ed.layers.state() == (
        QAbstractItemView.State.EditingState
    )


def test_a_mouse_click_on_the_eye_still_only_toggles(ed, qtbot):
    # Clicking the eye hides without picking the layer, as before.
    assert ed.sel is None
    ed._layer_clicked(ed.layer_row(1), COL_EYE)
    settle(qtbot, ed, 1)
    assert ed.sel is None


def test_the_camera_controls_name_every_control(qtbot):
    from castwright_booth.editor.camera import CameraControls
    from test_camera_controls import MEVO, FakePixy, mevo_widget

    pixy = FakePixy()
    w = CameraControls()
    qtbot.addWidget(w)
    w.set_backend(pixy.get, pixy.post)
    w.show_source("pixy")
    w.show()
    assert unnamed(w) == []
    mevo, _sent = mevo_widget(qtbot, MEVO)
    mevo.show()
    assert unnamed(mevo) == []
