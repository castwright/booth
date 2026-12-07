"""The scene editor's geometry: placing, resizing, snapping and cropping, in canvas pixels."""

from __future__ import annotations

import pytest

from castwright_booth.editor import geometry as g
from castwright_booth.editor.geometry import Rect

CANVAS = {"width": 1920, "height": 1080, "fps": 30}


def cfg(**extra):
    return {"canvas": CANVAS, "sources": [], "scenes": [], "sizes": {}, **extra}


# ---- where things are ----


def test_an_item_with_a_transform_sits_in_its_box():
    item = {"source": "cam", "transform": {"x": 10, "y": 20, "width": 300, "height": 200}}
    assert g.item_rect(item, cfg()) == Rect(10, 20, 300, 200)


def test_without_a_transform_an_item_is_its_cropped_turned_size_at_the_top_left():
    c = cfg(sizes={"cam": [1280, 720]})
    item = {"source": "cam", "crop": {"left": 80, "top": 20}, "rotation": 90}
    # 1200 x 700 after the crop, then turned on its side.
    assert g.item_rect(item, c) == Rect(0, 0, 700, 1200)


def test_an_item_of_unknown_size_fills_the_canvas():
    assert g.item_rect({"source": "nope"}, cfg()) == Rect(0, 0, 1920, 1080)


def test_source_size_prefers_the_measured_frame_then_the_settings_then_the_canvas():
    c = cfg(
        sizes={"a": [640, 360]},
        sources=[{"id": "a", "width": 1, "height": 1}, {"id": "b", "width": 800, "height": 120}],
    )
    assert g.source_size({"source": "a"}, c) == (640, 360)
    assert g.source_size({"source": "b"}, c) == (800, 120)
    assert g.source_size({"source": "c"}, c) is None
    assert g.source_size({"scene": "other"}, c) == (1920, 1080)


def test_a_contained_picture_is_pinned_at_its_anchor():
    box = Rect(0, 0, 400, 400)
    assert g.picture_rect(box, {"fit": "contain"}, 2.0) == Rect(0, 100, 400, 200)
    assert g.picture_rect(box, {"fit": "contain", "anchor": "bottom-right"}, 2.0) == Rect(
        0, 200, 400, 200
    )
    assert g.picture_rect(box, {"fit": "contain", "anchor": "left"}, 0.5) == Rect(0, 0, 200, 400)
    assert g.picture_rect(box, {"fit": "stretch"}, 2.0) == box


# ---- move and resize ----


def test_an_edge_handle_moves_one_edge_and_keeps_the_other():
    r = Rect(100, 100, 200, 100)
    assert g.resize_rect(r, "e", 50, 999) == Rect(100, 100, 250, 100)
    assert g.resize_rect(r, "w", 50, 0) == Rect(150, 100, 150, 100)
    assert g.resize_rect(r, "n", 0, -20) == Rect(100, 80, 200, 120)


def test_a_box_never_shrinks_below_the_minimum_or_flips():
    r = Rect(100, 100, 200, 100)
    assert g.resize_rect(r, "w", 500, 0) == Rect(300 - g.MIN_SIZE, 100, g.MIN_SIZE, 100)


def test_a_corner_keeps_the_shape_following_the_bigger_pull():
    r = Rect(0, 0, 160, 90)
    # Width grew by half, height by a ninth: width wins.
    assert g.resize_rect(r, "se", 80, 10, keep_aspect=True) == Rect(0, 0, 240, 135)
    # The top-left corner keeps the bottom-right one where it is.
    assert g.resize_rect(r, "nw", -80, 0, keep_aspect=True) == Rect(-80, -45, 240, 135)
    # Without keep_aspect it's free.
    assert g.resize_rect(r, "se", 80, 10) == Rect(0, 0, 240, 100)


def test_resizing_from_the_centre_grows_both_sides():
    r = Rect(100, 100, 100, 100)
    assert g.resize_rect(r, "e", 10, 0, from_center=True) == Rect(90, 100, 120, 100)


# ---- snapping ----


def test_a_moved_box_snaps_its_edges_or_centre_to_the_nearest_line():
    lines = g.snap_lines(CANVAS, [Rect(1000, 500, 100, 100)])
    # Left edge 5 px from the canvas's left; middle 3 px from the canvas's middle.
    rect, guides = g.snap_move(Rect(5, 487, 300, 100), lines, 8)
    assert rect == Rect(0, 490, 300, 100)
    assert guides == g.Guides(0, 540)
    # Right edge 4 px short of the other box's left edge.
    rect, guides = g.snap_move(Rect(696, 200, 300, 100), lines, 8)
    assert rect.x == 700 and guides.x == 1000 and guides.y is None


def test_nothing_snaps_beyond_the_threshold():
    lines = g.snap_lines(CANVAS, [])
    r = Rect(20, 20, 100, 100)
    assert g.snap_move(r, lines, 8) == (r, g.NO_GUIDES)


def test_a_resize_snaps_only_the_edges_it_moves():
    lines = g.snap_lines(CANVAS, [])
    rect, guides = g.snap_resize(Rect(100, 100, 1815, 200), "e", lines, 8)
    assert rect == Rect(100, 100, 1820, 200)
    assert guides == g.Guides(1920, None)
    # The left edge would snap to 0 too, but "e" doesn't move it.
    rect, _ = g.snap_resize(Rect(3, 100, 500, 200), "e", lines, 8)
    assert rect.x == 3


def test_a_snapped_corner_keeps_the_shape():
    lines = g.snap_lines(CANVAS, [])
    rect, guides = g.snap_resize(Rect(0, 0, 1914, 1000), "se", lines, 8, keep_aspect=True)
    assert rect.w == 1920
    assert rect.h == pytest.approx(1920 * 1000 / 1914)
    assert guides == g.Guides(1920, None)


# ---- crop ----


def test_crop_dragging_the_left_edge_trims_source_pixels_and_moves_the_box_edge():
    # 1280 wide shown 640 wide: one canvas pixel is two source pixels.
    item = {"source": "cam", "transform": {"x": 100, "y": 100, "width": 640, "height": 360}}
    crop, rect = g.crop_drag(item, Rect(100, 100, 640, 360), (1280, 720), "w", 64, 0)
    assert crop == {"left": 128, "top": 0, "right": 0, "bottom": 0}
    assert rect == Rect(164, 100, 576, 360)


def test_crop_dragging_out_gives_pixels_back_but_never_goes_negative():
    item = {"source": "cam", "crop": {"right": 100}}
    crop, rect = g.crop_drag(item, Rect(0, 0, 1180, 720), (1280, 720), "e", 300, 0)
    assert crop["right"] == 0
    assert rect == Rect(0, 0, 1280, 720)


def test_crop_always_leaves_a_pixel():
    item = {"source": "cam"}
    crop, _ = g.crop_drag(item, Rect(0, 0, 1280, 720), (1280, 720), "n", 0, 5000)
    assert crop["top"] == 719


def test_crop_follows_the_rotation():
    # Turned a quarter clockwise: the box's top edge shows the source's left edge.
    item = {"source": "cam", "rotation": 90}
    assert g.source_side("top", 90) == "left"
    assert g.source_side("right", 90) == "top"
    crop, rect = g.crop_drag(item, Rect(0, 0, 720, 1280), (1280, 720), "n", 0, 50)
    assert crop == {"left": 50, "top": 0, "right": 0, "bottom": 0}
    assert rect == Rect(0, 50, 720, 1230)


def test_a_contained_picture_crops_without_moving_its_box():
    item = {
        "source": "cam",
        "transform": {"x": 0, "y": 0, "width": 1280, "height": 1280, "fit": "contain"},
    }
    box = Rect(0, 0, 1280, 1280)
    crop, rect = g.crop_drag(item, box, (1280, 720), "w", 100, 0)
    assert crop["left"] == 100
    assert rect == box


# ---- tidy numbers ----


def test_numbers_are_kept_to_a_hundredth_and_whole_ones_stay_whole():
    assert g.tidy(0.125) == 0.13  # halves go up, as in the Tauri desk (not to even)
    assert g.tidy(2.0) == 2 and isinstance(g.tidy(2.0), int)
    assert g.transform_for(Rect(0.123, 1, 2.5, 3), {"fit": "contain", "anchor": "center"}) == {
        "x": 0.12,
        "y": 1,
        "width": 2.5,
        "height": 3,
        "fit": "contain",
    }


def test_fit_to_canvas_is_the_biggest_box_of_the_shape_centred():
    assert g.fit_to_canvas(CANVAS, 4 / 3) == Rect(240, 0, 1440, 1080)
    assert g.fit_to_canvas(CANVAS, None) == Rect(0, 0, 1920, 1080)


def test_nudges():
    assert g.nudge(Rect(10, 10, 5, 5), "left", 10) == Rect(0, 10, 5, 5)
    assert g.nudge(Rect(10, 10, 5, 5), "down", 1) == Rect(10, 11, 5, 5)
    assert g.nudge(Rect(10, 10, 5, 5), "sideways", 1) is None
