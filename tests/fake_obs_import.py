"""A stand-in for the engine's OBS import (castwright/castwright#282), for the desk's tests.

It answers ``import.obs.collections``, ``import.obs.preview`` and ``import.obs.apply`` the way
the issue sketches them. The conversion is a small cut of ``castwright_core::import_obs``:
enough source kinds, notes and scene items for the desk to show, not the real mapping.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"
#: Where the fake engine says OBS keeps its collections.
OBS_DIR = "/home/castwright/.config/obs-studio/basic/scenes"

#: OBS source ids → the Castwright kind they become (None: left out).
KINDS = {
    "xcomposite_input": "window-capture",
    "pipewire-window-capture-source": "window-capture",
    "browser_source": "browser",
    "ffmpeg_source": "media",
    "color_source_v3": "color",
    "image_source": "image",
    "pulse_input_capture": "pipewire-audio",
    "v4l2_input": "v4l2",
}


def slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "item"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    taken.add(out)
    return out


def convert(collection: dict[str, Any]) -> dict[str, Any]:
    """An OBS collection → ``{"sources", "scenes", "notes"}`` in the engine's shapes."""
    notes: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    ids: dict[str, str] = {}
    taken: set[str] = set()
    obs_sources = collection.get("sources", [])
    for s in obs_sources:
        if s.get("id") == "scene":
            continue
        name = s["name"]
        kind = KINDS.get(s.get("id", ""))
        if kind is None:
            notes.append(
                {"text": f"`{name}`: OBS source kind `{s.get('id')}` isn't supported; left out"}
            )
            continue
        sid = slug(name, taken)
        ids[name] = sid
        src: dict[str, Any] = {"id": sid, "name": name, "kind": kind}
        settings = s.get("settings") or {}
        if kind == "browser":
            src.update(url=settings.get("url", ""), width=800, height=600)
            if settings.get("css"):
                notes.append(
                    {
                        "text": f"`{name}`: OBS's custom CSS isn't injected; "
                        "the page shows as it is served",
                        "source": sid,
                    }
                )
        elif kind == "window-capture":
            src["title_hint"] = settings.get("capture_window", name)
            notes.append(
                {
                    "text": f"`{name}`: window capture — pick the window once when the engine "
                    "first starts it",
                    "source": sid,
                    "action": "pick-window",
                }
            )
        elif kind == "pipewire-audio":
            src["node"] = settings.get("device_id", "")
            if src["node"] in ("", "default"):
                notes.append(
                    {
                        "text": f"`{name}`: OBS used the default device; "
                        "name the PipeWire node in `node`",
                        "source": sid,
                        "action": "check",
                    }
                )
        elif kind == "color":
            src["color"] = "#000000"
        elif kind in ("media", "image"):
            src["path"] = settings.get("local_file") or settings.get("file", "")
        sources.append(src)

    scene_taken: set[str] = set()
    scene_ids = {
        s["name"]: slug(s["name"], scene_taken) for s in obs_sources if s.get("id") == "scene"
    }
    scenes = []
    for s in obs_sources:
        if s.get("id") != "scene":
            continue
        items = []
        for it in (s.get("settings") or {}).get("items", []):
            target = it["name"]
            if target in ids:
                items.append({"source": ids[target]})
            elif target in scene_ids:
                items.append({"scene": scene_ids[target]})
            else:
                notes.append(
                    {
                        "text": f"scene `{s['name']}`: item `{target}` was left out "
                        "(its source didn't import)",
                        "scene": scene_ids[s["name"]],
                    }
                )
        scenes.append({"id": scene_ids[s["name"]], "name": s["name"], "items": items})
    return {"sources": sources, "scenes": scenes, "notes": notes}


def summary(out: dict[str, Any]) -> dict[str, Any]:
    return {
        "scenes": [
            {"id": s["id"], "name": s["name"], "items": len(s["items"])} for s in out["scenes"]
        ],
        "sources": [{"id": s["id"], "name": s["name"], "kind": s["kind"]} for s in out["sources"]],
        "notes": out["notes"],
    }


def merge(cfg: dict[str, Any], out: dict[str, Any]) -> dict[str, str]:
    """Adds ``out`` to ``cfg``; ids and names already there get a suffix. Returns the renames."""
    renamed: dict[str, str] = {}
    src_ids = {s["id"] for s in cfg["sources"]}
    scene_ids = {s["id"] for s in cfg["scenes"]}
    src_map: dict[str, str] = {}
    scene_map: dict[str, str] = {}
    names = {s.get("name") for s in cfg["sources"]} | {s.get("name") for s in cfg["scenes"]}

    def fresh(name: str) -> str:
        if name not in names:
            names.add(name)
            return name
        n = 2
        while f"{name} ({n})" in names:
            n += 1
        names.add(f"{name} ({n})")
        renamed[name] = f"{name} ({n})"
        return f"{name} ({n})"

    for s in out["sources"]:
        new = slug(s["id"], src_ids)
        src_map[s["id"]] = new
        cfg["sources"].append({**s, "id": new, "name": fresh(s["name"])})
    for s in out["scenes"]:
        scene_map[s["id"]] = slug(s["id"], scene_ids)
    for s in out["scenes"]:
        items = []
        for it in s["items"]:
            if "source" in it:
                items.append({**it, "source": src_map[it["source"]]})
            else:
                items.append({**it, "scene": scene_map[it["scene"]]})
        cfg["scenes"].append(
            {**s, "id": scene_map[s["id"]], "name": fresh(s["name"]), "items": items}
        )
    out["notes"] = [
        {
            **n,
            **({"source": src_map[n["source"]]} if n.get("source") in src_map else {}),
            **({"scene": scene_map[n["scene"]]} if n.get("scene") in scene_map else {}),
        }
        for n in out["notes"]
    ]
    out["sources"] = [{**s, "id": src_map[s["id"]]} for s in out["sources"]]
    out["scenes"] = [{**s, "id": scene_map[s["id"]]} for s in out["scenes"]]
    return renamed


class ObsImports:
    """The engine's side: the collections on its machine and what preview and apply answer."""

    def __init__(self) -> None:
        self.dir: str | None = OBS_DIR
        #: Path on the engine's machine → the collection's JSON.
        self.files: dict[str, dict[str, Any]] = {
            f"{OBS_DIR}/BENCH.json": json.loads((FIXTURES / "obs-bench.json").read_text()),
            f"{OBS_DIR}/Untitled.json": {"name": "Untitled", "sources": []},
        }
        #: Answer every import call with this error (an engine from before #282, say).
        self.refuse: str | None = None
        #: Plain-string notes, as the CLI prints them.
        self.string_notes = False

    def collections(self) -> dict[str, Any]:
        return {
            "dir": self.dir,
            "collections": [
                {"name": c.get("name") or Path(p).stem, "path": p, "modified": 1765000000 + i}
                for i, (p, c) in enumerate(sorted(self.files.items()))
            ]
            if self.dir
            else [],
        }

    def _collection(self, params: dict[str, Any]) -> dict[str, Any]:
        if "collection" in params:
            c = params["collection"]
            if not isinstance(c, dict) or "sources" not in c:
                raise ValueError("that isn't an OBS scene collection")
            return c
        path = params.get("path")
        if path not in self.files:
            raise ValueError(f"no such file: {path}")
        return self.files[path]

    def _notes(self, out: dict[str, Any]) -> dict[str, Any]:
        if self.string_notes:
            out["notes"] = [n["text"] for n in out["notes"]]
        return out

    def preview(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._notes(summary(convert(self._collection(params))))

    def apply(self, cfg: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        """Changes ``cfg`` in place and returns the answer, less ``change`` and ``state``."""
        mode = params.get("mode")
        if mode not in ("replace", "merge"):
            raise ValueError(f"mode must be replace or merge, not {mode!r}")
        out = convert(self._collection(params))
        renamed: dict[str, str] = {}
        if mode == "replace":
            cfg["sources"] = copy.deepcopy(out["sources"])
            cfg["scenes"] = copy.deepcopy(out["scenes"])
            if out["scenes"]:
                cfg["program_scene"] = out["scenes"][0]["id"]
        else:
            renamed = merge(cfg, out)
        answer = self._notes(summary(out))
        answer["mode"] = mode
        answer["renamed"] = renamed
        return answer
