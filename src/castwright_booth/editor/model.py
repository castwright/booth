"""The scene editor's view of the engine's config, as ``edit.config`` returns it: the canvas,
every scene and source as written in the file, and the frame size of each running source.

The config stays the engine's JSON (plain dicts), so whatever the booth doesn't know about
passes through untouched. Fields the engine leaves out when they hold their default (a zero
crop, rotation 0, alpha 1, visible) are read with the defaults below. Mirrors the Tauri desk's
``editor/model.ts``.
"""

from __future__ import annotations

from typing import Any

Item = dict[str, Any]
Scene = dict[str, Any]
Source = dict[str, Any]
Config = dict[str, Any]

ANCHORS = (
    "top-left",
    "top",
    "top-right",
    "left",
    "center",
    "right",
    "bottom-left",
    "bottom",
    "bottom-right",
)

FITS = ("stretch", "contain")

#: Audio file extensions, as the engine's ``SourceKind::has_video`` has them.
AUDIO_EXTENSIONS = ("wav", "mp3", "flac", "ogg", "oga", "opus", "m4a", "aac")


def crop_of(item: Item) -> dict[str, int]:
    c = item.get("crop") or {}
    return {side: int(c.get(side) or 0) for side in ("left", "top", "right", "bottom")}


def rotation_of(item: Item) -> int:
    r = int(item.get("rotation") or 0) % 360
    return r if r in (90, 180, 270) else 0


def is_visible(item: Item) -> bool:
    return item.get("visible") is not False


def find(things: list[dict[str, Any]], thing_id: str | None) -> dict[str, Any] | None:
    return next((t for t in things if t.get("id") == thing_id), None)


def item_label(item: Item, cfg: Config) -> str:
    """What the layer list calls an item: its own label, else its source's or scene's name."""
    if item.get("name"):
        return item["name"]
    if item.get("source"):
        src = find(cfg.get("sources", []), item["source"])
        return (src or {}).get("name") or item["source"]
    if item.get("scene"):
        sc = find(cfg.get("scenes", []), item["scene"])
        return (sc or {}).get("name") or item["scene"]
    return "(nothing)"


def source_has_picture(src: Source) -> bool:
    """Whether a source makes a picture. Mics (``pipewire-audio``) and audio files (``media``
    with an audio extension) are sound only: they sit in a scene for the mix, with no box."""
    kind = src.get("kind")
    if kind == "pipewire-audio":
        return False
    path = src.get("path")
    if kind == "media" and isinstance(path, str):
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        if "." in name and name.rsplit(".", 1)[1].lower() in AUDIO_EXTENSIONS:
            return False
    return True


def has_picture(item: Item, cfg: Config) -> bool:
    if item.get("scene"):
        return True
    src = find(cfg.get("sources", []), item.get("source"))
    return src is None or source_has_picture(src)


#: Source kinds whose camera has controls the engine can set (castwright#439).
CAMERA_KINDS = ("v4l2",)


def camera_source(item: Item, cfg: Config) -> str | None:
    """The id of the camera behind ``item``, if it's one with controls: a V4L2 device, or a
    network camera's stream that names its camera (``camera = "mevo"``, castwright#444)."""
    src = find(cfg.get("sources", []), item.get("source"))
    if src is None:
        return None
    if src.get("kind") in CAMERA_KINDS or (src.get("kind") == "srt" and src.get("camera")):
        return src["id"]
    return None
