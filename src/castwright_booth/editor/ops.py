"""The engine's edit ops (``castwright_core::edit::Op``) as the editor builds them, plus the
bookkeeping around them: the layer list's top-first order against the config's bottom-first
indices, fresh ids, and copies of items and scenes.

Every op goes to ``edit.apply``. The engine keeps the undo history, so undo and redo are
``edit.undo`` and ``edit.redo``, shared with every other client. Mirrors the Tauri desk's
``editor/ops.ts``.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .model import Item, Scene, Source

Op = dict[str, Any]


def set_item(scene: str, index: int, patch: dict[str, Any]) -> Op:
    return {"op": "set-item", "scene": scene, "index": index, **patch}


def move_item(scene: str, frm: int, to: int) -> Op:
    return {"op": "move-item", "scene": scene, "from": frm, "to": to}


def remove_item(scene: str, index: int) -> Op:
    return {"op": "remove-item", "scene": scene, "index": index}


def add_item_on_top(scene: Scene, item: Item) -> Op:
    """A new item on top of the scene."""
    return {"op": "add-item", "scene": scene["id"], "index": len(scene["items"]), "item": item}


#: How far a duplicate lands from its original, so it doesn't hide exactly behind it.
DUPLICATE_OFFSET = 32


def duplicate_item(scene: Scene, index: int) -> Op:
    """A copy of item ``index``, just above it, nudged down and right when it has a box."""
    item = copy.deepcopy(scene["items"][index])
    t = item.get("transform")
    if t:
        item["transform"] = {**t, "x": t["x"] + DUPLICATE_OFFSET, "y": t["y"] + DUPLICATE_OFFSET}
    if item.get("name"):
        item["name"] = f"{item['name']} copy"
    item.pop("locked", None)
    return {"op": "add-item", "scene": scene["id"], "index": index + 1, "item": item}


# ---- layer order ----


def layer_to_index(layer: int, count: int) -> int:
    """The layer list shows the top item first; the config counts from the bottom."""
    return count - 1 - layer


index_to_layer = layer_to_index


def index_after_move(index: int, frm: int, to: int) -> int:
    """Where ``index`` ends up after moving ``frm`` to ``to`` (to follow a selection)."""
    if index == frm:
        return to
    if frm < index <= to:
        return index - 1
    if to <= index < frm:
        return index + 1
    return index


def reorder_layers(scene: Scene, from_layer: int, to_layer: int) -> Op | None:
    """The move-item for dragging layer ``from_layer`` onto ``to_layer`` in the top-first
    list, or None when it stays put."""
    n = len(scene["items"])
    frm = layer_to_index(from_layer, n)
    to = layer_to_index(max(0, min(n - 1, to_layer)), n)
    return None if frm == to else move_item(scene["id"], frm, to)


def step_item(scene: Scene, index: int, step: str) -> Op | None:
    """Raising or lowering item ``index``: "up" is towards the top of the stack."""
    last = len(scene["items"]) - 1
    to = {"up": index + 1, "down": index - 1, "top": last, "bottom": 0}[step]
    if to < 0 or to > last or to == index:
        return None
    return move_item(scene["id"], index, to)


# ---- ids and new things ----


def slug(name: str) -> str:
    """A config id from a display name: lower case, words joined by dashes."""
    s = unicodedata.normalize("NFKD", name.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "item"


def fresh_id(name: str, taken: Iterable[str]) -> str:
    """``slug(name)``, or with ``-2``, ``-3``… when that's taken."""
    used = set(taken)
    base = slug(name)
    if base not in used:
        return base
    n = 2
    while f"{base}-{n}" in used:
        n += 1
    return f"{base}-{n}"


def add_scene(scenes: list[Scene], name: str) -> Op:
    """A new, empty scene at the end of the list."""
    sid = fresh_id(name, (s["id"] for s in scenes))
    return {
        "op": "add-scene",
        "index": len(scenes),
        "scene": {"id": sid, "name": name, "items": []},
    }


def duplicate_scene(scenes: list[Scene], scene_id: str) -> Op:
    orig = next((s for s in scenes if s["id"] == scene_id), None)
    name = f"{(orig or {}).get('name') or scene_id} copy"
    new_id = fresh_id(name, (s["id"] for s in scenes))
    return {"op": "duplicate-scene", "id": scene_id, "new_id": new_id, "name": name}


def rename_scene(scene_id: str, name: str) -> Op:
    return {"op": "rename-scene", "id": scene_id, "name": name}


def remove_scene(scene_id: str) -> Op:
    return {"op": "remove-scene", "id": scene_id}


#: What the default output is playing, following it when it changes: the engine's name for
#: System audio.
SYSTEM_AUDIO = "@DEFAULT_MONITOR@"


def device_label(d: dict[str, Any]) -> str:
    """A line in the audio picker for one of ``audio.devices``'s entries."""
    name = str(d.get("name") or d.get("node") or "")
    kind = d.get("kind")
    if kind == "system":
        follows = d.get("following")
        return f"{name}: whatever is playing" + (f" (now {follows})" if follows else "")
    tail = " (default)" if d.get("default") else ""
    if kind == "output":
        return f"Output: {name}{tail}"
    return f"Input: {name}{tail}"


def device_name(node: str, devices: list[dict[str, Any]]) -> str:
    """A name for a new audio source on ``node``: the device's own."""
    for d in devices:
        if d.get("node") == node and d.get("name"):
            return str(d["name"])
    return "System audio" if node == SYSTEM_AUDIO else node


@dataclass(frozen=True)
class Field:
    """A setting a new source asks for in the add form."""

    key: str
    label: str
    #: ``text``, ``number``, ``color``, ``checkbox`` or ``audio-device`` (a picker of what the
    #: engine can capture, from ``audio.devices``; a node name can be typed too).
    type: str
    value: Any


@dataclass(frozen=True)
class SourceKind:
    label: str
    fields: tuple[Field, ...]


NEW_SOURCE_KINDS: dict[str, SourceKind] = {
    "color": SourceKind("Colour", (Field("color", "Colour", "color", "#202020"),)),
    "image": SourceKind("Image", (Field("path", "File", "text", ""),)),
    "text": SourceKind(
        "Text",
        (
            Field("text", "Text", "text", ""),
            Field("width", "Width", "number", 800),
            Field("height", "Height", "number", 120),
            Field("size", "Font size", "number", 64),
        ),
    ),
    "browser": SourceKind(
        "Web page",
        (
            Field("url", "URL", "text", ""),
            Field("width", "Width", "number", 1920),
            Field("height", "Height", "number", 1080),
        ),
    ),
    "media": SourceKind(
        "Media file",
        (Field("path", "File", "text", ""), Field("loop", "Loop", "checkbox", True)),
    ),
    "pipewire-audio": SourceKind(
        "Audio",
        (Field("node", "Device", "audio-device", SYSTEM_AUDIO),),
    ),
    "test-pattern": SourceKind(
        "Test pattern",
        (
            Field("pattern", "Pattern", "text", "smpte"),
            Field("width", "Width", "number", 1280),
            Field("height", "Height", "number", 720),
        ),
    ),
}


def new_source(kind: str, name: str, values: dict[str, Any], taken: Iterable[str]) -> Source:
    """A new source of ``kind`` from the form's values. Empty text fields are left out, so the
    engine's own checks name what's missing."""
    src: Source = {"id": fresh_id(name, taken), "name": name, "kind": kind}
    sk = NEW_SOURCE_KINDS.get(kind)
    for f in sk.fields if sk else ():
        v = values.get(f.key, f.value)
        if f.type == "number":
            try:
                n = float(v)
            except (TypeError, ValueError):
                continue
            if n > 0 and n != float("inf"):
                src[f.key] = round(n)
        elif f.type == "checkbox":
            src[f.key] = bool(v)
        elif str(v).strip():
            src[f.key] = str(v).strip()
    return src


def add_new_source(
    scene: Scene, sources: list[Source], source: Source, transform: dict[str, Any] | None
) -> Op:
    """Puts a new source in the config and on top of ``scene``, as one change (one undo)."""
    item: Item = {"source": source["id"]}
    if transform:
        item["transform"] = transform
    return {
        "op": "batch",
        "ops": [
            {"op": "add-source", "index": len(sources), "source": source},
            add_item_on_top(scene, item),
        ],
    }


def add_existing(
    scene: Scene, source: str | None, nested: str | None, transform: dict[str, Any] | None
) -> Op:
    """An existing source (or another scene, nested) on top of ``scene``."""
    item: Item = {"scene": nested} if nested else {"source": source}
    if transform:
        item["transform"] = transform
    return add_item_on_top(scene, item)


def patch_item(item: Item, patch: dict[str, Any]) -> Item:
    """Applies a set-item patch to a local copy of the item, so the canvas shows the change
    before the engine's answer arrives. None clears a field."""
    out = dict(item)
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out
