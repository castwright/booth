"""A camera's controls in the editor (castwright/castwright#439), against a stand-in PIXY:
what each gesture sends, what's saved, and how inactive controls follow their modes."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton, QSlider, QSpinBox

from castwright_booth.editor.camera import CameraControls

# What GET /sources/pixy/controls answers, trimmed to one of each kind.
PIXY: list[dict[str, Any]] = [
    {
        "id": "brightness", "name": "Brightness", "group": "User Controls",
        "type": "int", "min": 0, "max": 255, "step": 1, "default": 128, "value": 128,
    },
    {
        "id": "white_balance_automatic", "name": "White balance automatic",
        "group": "User Controls", "type": "bool", "default": 1, "value": 1,
    },
    {
        "id": "white_balance_temperature", "name": "White balance temperature",
        "group": "User Controls", "type": "int", "min": 2300, "max": 7500, "step": 1,
        "default": 5000, "value": 5000, "inactive": True,
    },
    {
        "id": "auto_exposure", "name": "Auto exposure", "group": "Camera Controls",
        "type": "menu", "default": 3, "value": 3,
        "options": [
            {"value": 1, "label": "Manual Mode"},
            {"value": 3, "label": "Aperture Priority Mode"},
        ],
    },
    {
        "id": "pan_tilt_reset", "name": "Pan tilt reset", "group": "Camera Controls",
        "type": "button",
    },
]  # fmt: skip


class FakePixy:
    """Answers like the engine: modes free their values, an inactive value is skipped."""

    def __init__(self) -> None:
        self.controls = copy.deepcopy(PIXY)
        self.posts: list[tuple[dict[str, int], bool]] = []
        self.saved: dict[str, int] = {}
        self.fail: str | None = None

    def by(self, cid: str) -> dict[str, Any]:
        return next(c for c in self.controls if c["id"] == cid)

    def get(self, source, ok, err) -> None:
        assert source == "pixy"
        if self.fail:
            err(self.fail)
        else:
            ok({"source": "pixy", "controls": copy.deepcopy(self.controls), "saved": {}})

    def post(self, source, values, save, ok, err) -> None:
        self.posts.append((dict(values), save))
        if self.fail:
            err(self.fail)
            return
        skipped = []
        modes = {k: v for k, v in values.items() if self.by(k)["type"] in ("bool", "menu")}
        rest = {k: v for k, v in values.items() if k not in modes}
        for k, v in modes.items():
            self.by(k)["value"] = v
        self.by("white_balance_temperature")["inactive"] = (
            self.by("white_balance_automatic")["value"] == 1
        )
        for k, v in rest.items():
            c = self.by(k)
            if c.get("inactive"):
                skipped.append({"id": k, "reason": "inactive: another control overrides it"})
            elif c["type"] != "button":
                c["value"] = v
        if save:
            self.saved.update({k: v for k, v in values.items() if self.by(k)["type"] != "button"})
        ok({"source": "pixy", "controls": copy.deepcopy(self.controls), "skipped": skipped})


@pytest.fixture
def cam(qtbot):
    pixy = FakePixy()
    w = CameraControls()
    qtbot.addWidget(w)
    w.set_backend(pixy.get, pixy.post)
    w.show_source("pixy")
    w.resize(500, 400)
    w.pixy = pixy  # type: ignore[attr-defined]
    return w


def find(w, cls, name):
    return w.findChild(cls, name)


def test_it_draws_each_kind_with_its_value(cam):
    assert cam.isVisible() or not cam.isHidden()
    assert find(cam, QSlider, "camera-brightness").value() == 128
    assert find(cam, QSpinBox, "camera-brightness-value").value() == 128
    assert find(cam, QCheckBox, "camera-white_balance_automatic").isChecked()
    menu = find(cam, QComboBox, "camera-auto_exposure")
    assert menu.currentText() == "Aperture Priority Mode"
    assert find(cam, QPushButton, "camera-pan_tilt_reset") is not None


def test_an_inactive_control_is_greyed_and_says_why(cam):
    temp = find(cam, QSlider, "camera-white_balance_temperature")
    assert not temp.isEnabled()
    assert "automatic mode" in temp.toolTip()


def test_switching_the_mode_off_frees_its_value(cam):
    find(cam, QCheckBox, "camera-white_balance_automatic").setChecked(False)
    assert cam.pixy.posts[-1] == ({"white_balance_automatic": 0}, True)
    assert find(cam, QSlider, "camera-white_balance_temperature").isEnabled()


def test_a_drag_follows_live_and_the_release_saves(cam, qtbot):
    s = find(cam, QSlider, "camera-brightness")
    s.setSliderDown(True)
    s.setValue(150)
    s.setValue(160)
    qtbot.waitUntil(lambda: len(cam.pixy.posts) >= 1, timeout=1000)
    assert all(not save for _, save in cam.pixy.posts), "a drag doesn't save"
    assert cam.pixy.saved == {}
    s.setSliderDown(False)
    assert cam.pixy.posts[-1] == ({"brightness": 160}, True)
    assert cam.pixy.saved == {"brightness": 160}


def test_typing_a_number_saves_it(cam, qtbot):
    box = find(cam, QSpinBox, "camera-brightness-value")
    box.setFocus()
    box.selectAll()
    QTest.keyClicks(box, "90")
    QTest.keyClick(box, Qt.Key.Key_Return)
    assert cam.pixy.posts[-1] == ({"brightness": 90}, True)
    assert find(cam, QSlider, "camera-brightness").value() == 90


def test_a_menu_saves_its_choice(cam):
    menu = find(cam, QComboBox, "camera-auto_exposure")
    menu.activated.emit(menu.findData(1))
    assert cam.pixy.posts[-1] == ({"auto_exposure": 1}, True)


def test_a_button_acts_and_is_never_saved(cam, qtbot):
    btn = find(cam, QPushButton, "camera-pan_tilt_reset")
    QTest.mouseClick(btn, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
    assert cam.pixy.posts[-1] == ({"pan_tilt_reset": 1}, False)
    assert cam.pixy.saved == {}


def test_a_skipped_value_says_why(cam):
    # The temperature while white balance is automatic: the engine skips it.
    cam._send({"white_balance_temperature": 4000}, True)
    assert "White balance temperature" in cam.note.text()
    assert "its automatic mode is on" in cam.note.text()
    assert not cam.note.isHidden()


def test_reset_sends_every_default_but_buttons_in_one_edit(cam):
    cam.reset()
    values, save = cam.pixy.posts[-1]
    assert save
    assert values == {
        "brightness": 128,
        "white_balance_automatic": 1,
        "white_balance_temperature": 5000,
        "auto_exposure": 3,
    }
    # The temperature is skipped (automatic white balance is back on): no nagging after a reset.
    assert cam.note.isHidden()


def test_another_desks_change_moves_the_sliders(cam):
    controls = copy.deepcopy(PIXY)
    controls[0]["value"] = 42
    cam.take_event({"source": "pixy", "controls": controls})
    assert find(cam, QSlider, "camera-brightness").value() == 42
    cam.take_event({"source": "other", "controls": [{**controls[0], "value": 7}]})
    assert find(cam, QSlider, "camera-brightness").value() == 42


def test_a_camera_that_cant_be_read_says_so(qtbot):
    pixy = FakePixy()
    pixy.fail = "v4l2-ctl: Cannot open device /dev/video0"
    w = CameraControls()
    qtbot.addWidget(w)
    w.set_backend(pixy.get, pixy.post)
    w.show_source("pixy")
    assert "Couldn't read the camera" in w.note.text()
    assert w.findChild(QSlider) is None


def test_no_source_hides_it(cam):
    cam.show_source(None)
    assert cam.isHidden()


# ---- a Mevo (castwright#444) ----

MEVO: list[dict[str, Any]] = [
    {
        "id": "ev_correction", "name": "Exposure compensation", "group": "Picture",
        "type": "int", "min": -30, "max": 30, "step": 1, "default": 0, "value": -6,
        "decimals": 1, "unit": "EV",
    },
    {
        "id": "zoom", "name": "Zoom", "group": "Framing", "type": "int", "min": 100,
        "max": 300, "step": 1, "default": 100, "value": 150, "unit": "%",
    },
    {
        "id": "battery", "name": "Battery", "group": "Status", "type": "int", "min": 0,
        "max": 100, "step": 1, "value": 81, "read_only": True, "unit": "%",
    },
]  # fmt: skip


def mevo_widget(qtbot, controls):
    sent: list[tuple[dict[str, int], bool]] = []

    def get(source, ok, err):
        ok({"source": "mevo", "controls": copy.deepcopy(controls)})

    def post(source, values, save, ok, err):
        sent.append((dict(values), save))
        ok({"source": "mevo", "controls": copy.deepcopy(controls)})

    w = CameraControls()
    qtbot.addWidget(w)
    w.set_backend(get, post)
    w.show_source("mevo")
    return w, sent


def test_tenths_show_as_decimals_with_their_unit(qtbot):
    w, sent = mevo_widget(qtbot, MEVO)
    ev = find(w, QSpinBox, "camera-ev_correction-value")
    assert ev.text() == "-0.6 EV"
    assert find(w, QSpinBox, "camera-zoom-value").text() == "150 %"
    ev.setFocus()
    ev.selectAll()
    QTest.keyClicks(ev, "1.2")
    QTest.keyClick(ev, Qt.Key.Key_Return)
    assert sent[-1] == ({"ev_correction": 12}, True), "typed 1.2 EV is kept as 12 tenths"


def test_status_is_read_only_and_reset_leaves_it_alone(qtbot):
    w, sent = mevo_widget(qtbot, MEVO)
    assert not find(w, QSlider, "camera-battery").isEnabled()
    w.reset()
    assert sent[-1] == ({"ev_correction": 0, "zoom": 100}, True)


def test_a_held_mevo_shows_its_status_and_says_why(qtbot):
    w, _ = mevo_widget(qtbot, [MEVO[2]])
    assert w.reset_btn.isHidden()
    assert "another app holds its controls" in w.note.text()
