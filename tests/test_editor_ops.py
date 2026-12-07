"""The edit ops the scene editor builds, and the filter patches."""

from __future__ import annotations

from castwright_booth.editor import filters as fl
from castwright_booth.editor import ops
from castwright_booth.editor.still import take_frames


def scene(n=3):
    return {"id": "s", "name": "S", "items": [{"source": f"i{k}"} for k in range(n)]}


def test_the_layer_list_is_top_first_and_the_config_bottom_first():
    assert ops.layer_to_index(0, 3) == 2
    assert ops.layer_to_index(2, 3) == 0
    # Dragging the top layer to the bottom of the list moves item 2 to index 0.
    assert ops.reorder_layers(scene(), 0, 2) == {
        "op": "move-item",
        "scene": "s",
        "from": 2,
        "to": 0,
    }
    assert ops.reorder_layers(scene(), 1, 1) is None


def test_a_selection_follows_its_item_through_a_move():
    assert ops.index_after_move(2, 2, 0) == 0
    assert ops.index_after_move(0, 2, 0) == 1
    assert ops.index_after_move(1, 0, 2) == 0
    assert ops.index_after_move(3, 0, 2) == 3


def test_stepping_stops_at_the_ends():
    s = scene()
    assert ops.step_item(s, 0, "up") == ops.move_item("s", 0, 1)
    assert ops.step_item(s, 0, "top") == ops.move_item("s", 0, 2)
    assert ops.step_item(s, 0, "down") is None
    assert ops.step_item(s, 2, "top") is None


def test_a_duplicate_lands_just_above_nudged_and_unlocked():
    s = {
        "id": "s",
        "items": [
            {
                "source": "a",
                "name": "Title",
                "locked": True,
                "transform": {"x": 10, "y": 10, "width": 5, "height": 5},
            }
        ],
    }
    op = ops.duplicate_item(s, 0)
    assert op == {
        "op": "add-item",
        "scene": "s",
        "index": 1,
        "item": {
            "source": "a",
            "name": "Title copy",
            "transform": {"x": 42, "y": 42, "width": 5, "height": 5},
        },
    }
    assert s["items"][0]["locked"] is True  # the original is untouched


def test_fresh_ids_come_from_names():
    assert ops.slug("Café Cam #2!") == "cafe-cam-2"
    assert ops.slug("!!!") == "item"
    assert ops.fresh_id("Main", ["main", "main-2"]) == "main-3"


def test_scene_ops():
    scenes = [{"id": "main", "name": "Main", "items": []}]
    assert ops.add_scene(scenes, "Main") == {
        "op": "add-scene",
        "index": 1,
        "scene": {"id": "main-2", "name": "Main", "items": []},
    }
    assert ops.duplicate_scene(scenes, "main") == {
        "op": "duplicate-scene",
        "id": "main",
        "new_id": "main-copy",
        "name": "Main copy",
    }


def test_a_new_source_leaves_out_empty_text_and_goes_in_as_one_change():
    src = ops.new_source("text", "Title", {"text": " ", "width": "640", "size": 0}, ["title"])
    assert src == {"id": "title-2", "name": "Title", "kind": "text", "width": 640, "height": 120}
    op = ops.add_new_source(scene(1), [{"id": "x"}], src, {"x": 0, "y": 0, "width": 1, "height": 1})
    assert op["op"] == "batch"
    assert op["ops"][0] == {"op": "add-source", "index": 1, "source": src}
    assert op["ops"][1]["index"] == 1
    assert op["ops"][1]["item"] == {
        "source": "title-2",
        "transform": {"x": 0, "y": 0, "width": 1, "height": 1},
    }


def test_a_patch_clears_fields_set_to_none():
    assert ops.patch_item({"source": "a", "name": "N", "visible": False}, {"name": None}) == {
        "source": "a",
        "visible": False,
    }


# ---- filters ----

CC = {
    "type": "color-correction",
    "params": [
        {"name": "brightness", "kind": "number", "default": 0, "min": -1, "max": 1},
        {"name": "lut", "kind": "path"},
    ],
}


def test_a_new_filter_takes_the_defaults_and_knows_what_file_it_needs():
    assert fl.new_filter(CC) == {"type": "color-correction", "brightness": 0}
    assert fl.needs_path(CC)["name"] == "lut"


def test_switching_a_filter_off_keeps_it_with_its_settings():
    item = {"filters": [{"type": "a"}, {"type": "b", "x": 1}]}
    es = fl.entries(item)
    off = fl.toggle_filter(item, es[1])
    assert off == {"filters": [{"type": "a"}], "filters_off": [{"type": "b", "x": 1}]}
    item2 = {**item, **off}
    back = fl.toggle_filter(item2, fl.entries(item2)[1])
    assert back == {"filters": [{"type": "a"}, {"type": "b", "x": 1}], "filters_off": []}


def test_filters_reorder_remove_and_set():
    item = {"filters": [{"type": "a"}, {"type": "b"}]}
    a, b = fl.entries(item)
    assert fl.move_filter(item, a, 1) == {"filters": [{"type": "b"}, {"type": "a"}]}
    assert fl.move_filter(item, a, -1) is None
    assert fl.remove_filter(item, a) == {"filters": [{"type": "b"}]}
    p = CC["params"][0]
    assert fl.set_param(item, b, p, "5") == {
        "filters": [{"type": "a"}, {"type": "b", "brightness": 1}]
    }
    assert fl.set_param(item, b, p, "nope") is None
    one = {"filters": [{"type": "b", "brightness": 0.5}]}
    assert fl.set_param(one, fl.entries(one)[0], p, "") == {"filters": [{"type": "b"}]}
    assert fl.kind_label("image-mask") == "Image mask"


# ---- the preview still ----


def test_whole_mjpeg_parts_are_taken_and_the_rest_kept():
    part = b"--cwframe\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\n\r\nJPEG\r\n"
    frames, rest = take_frames(part + part[:30])
    assert frames == [b"JPEG"]
    assert rest == b"\r\n" + part[:30]
    frames, rest = take_frames(rest + part[30:])
    assert frames == [b"JPEG"]


def test_audio_device_labels_and_names():
    system = {"kind": "system", "node": "@DEFAULT_MONITOR@", "name": "System audio"}
    assert ops.device_label(system) == "System audio: whatever is playing"
    assert ops.device_label({**system, "following": "LG TV"}).endswith("(now LG TV)")
    assert ops.device_label({"kind": "input", "node": "m", "name": "Mic", "default": True}) == (
        "Input: Mic (default)"
    )
    assert ops.device_label({"kind": "output", "node": "o.monitor", "name": "TV"}) == "Output: TV"
    devices = [{"node": "m", "name": "Mic"}]
    assert ops.device_name("m", devices) == "Mic"
    assert ops.device_name(ops.SYSTEM_AUDIO, []) == "System audio"
    assert ops.device_name("typed.node", devices) == "typed.node"


def test_a_new_audio_source_keeps_its_node():
    src = ops.new_source("pipewire-audio", "Mic", {"node": " alsa_input.x "}, [])
    assert src == {"id": "mic", "name": "Mic", "kind": "pipewire-audio", "node": "alsa_input.x"}
