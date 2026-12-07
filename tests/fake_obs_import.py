"""A stand-in for the engine's OBS import (castwright/castwright#282, #285), for the booth's
tests.

It answers ``import.obs.collections``, ``import.obs.preview`` and ``import.obs.apply`` in the
wire format posted on castwright/booth#58: plain-string notes as the CLI prints them, and a
``replace`` and a ``merge`` plan (``add``/``replace``/``same``/``remove``/``keep``, ``renamed``,
``problems``, ``unchanged``). The conversion is a small cut of ``castwright_core::import_obs``:
enough source kinds, notes and scene items for the booth to show, not the real mapping.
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
FLATPAK_DIR = "/home/castwright/.var/app/com.obsproject.Studio/config/obs-studio/basic/scenes"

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


class Refused(Exception):
    pass


def slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "item"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    taken.add(out)
    return out


def convert(collection: dict[str, Any]) -> dict[str, Any]:
    """An OBS collection → ``{"sources", "scenes", "notes"}``, notes as the CLI's strings."""
    notes: list[str] = []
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
            notes.append(f"`{name}`: OBS source kind `{s.get('id')}` isn't supported; left out")
            continue
        sid = slug(name, taken)
        ids[name] = sid
        src: dict[str, Any] = {"id": sid, "name": name, "kind": kind}
        settings = s.get("settings") or {}
        if kind == "browser":
            src.update(url=settings.get("url", ""), width=800, height=600)
            if settings.get("css"):
                notes.append(
                    f"`{name}`: OBS's custom CSS isn't injected; the page shows as it is served"
                )
        elif kind == "window-capture":
            src["title_hint"] = settings.get("capture_window", name)
            notes.append(
                f"`{name}`: window capture — pick the window once when the engine first starts it"
            )
        elif kind == "pipewire-audio":
            src["node"] = settings.get("device_id", "")
            if src["node"] in ("", "default"):
                notes.append(
                    f"`{name}`: OBS used the default device; name the PipeWire node in `node`"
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
                    f"scene `{s['name']}`: item `{target}` was left out (its source didn't import)"
                )
        scenes.append({"id": scene_ids[s["name"]], "name": s["name"], "items": items})
    return {"sources": sources, "scenes": scenes, "notes": notes}


def _empty() -> dict[str, list[Any]]:
    return {"add": [], "replace": [], "same": [], "remove": [], "keep": []}


def plan(cfg: dict[str, Any], out: dict[str, Any], mode: str) -> dict[str, Any]:
    """What applying ``out`` in ``mode`` would do, plus the config it would leave (``_cfg``)."""
    new = copy.deepcopy(cfg)
    scenes, sources, renamed = _empty(), _empty(), []
    if mode == "merge":
        src_map: dict[str, str] = {}
        have = {s["id"]: s for s in new["sources"]}
        for s in out["sources"]:
            sid, name, n = s["id"], s["name"], 2
            while sid in have and have[sid] != {**s, "id": sid, "name": name}:
                sid, name, n = f"{s['id']}-{n}", f"{s['name']} ({n})", n + 1
            src_map[s["id"]] = sid
            if sid in have:
                sources["same"].append(sid)
                continue
            if sid != s["id"]:
                renamed.append({"kind": "source", "from": s["id"], "to": sid, "name": name})
            have[sid] = {**s, "id": sid, "name": name}
            new["sources"].append(have[sid])
            sources["add"].append(sid)
        have_sc = {s["id"]: s for s in new["scenes"]}
        scene_map: dict[str, str] = {}
        remapped = []
        for s in out["scenes"]:
            items = [
                {**it, "source": src_map.get(it["source"], it["source"])} if "source" in it else it
                for it in s["items"]
            ]
            remapped.append({**s, "items": items})
        for s in remapped:
            sid, name, n = s["id"], s["name"], 2
            while sid in have_sc and have_sc[sid] != {**s, "id": sid, "name": name}:
                sid, name, n = f"{s['id']}-{n}", f"{s['name']} ({n})", n + 1
            scene_map[s["id"]] = sid
            if sid in have_sc:
                scenes["same"].append(sid)
                continue
            if sid != s["id"]:
                renamed.append({"kind": "scene", "from": s["id"], "to": sid, "name": name})
            have_sc[sid] = {**s, "id": sid, "name": name}
            new["scenes"].append(have_sc[sid])
            scenes["add"].append(sid)
        for s in new["scenes"]:
            for it in s["items"]:
                if "scene" in it and s["id"] in scenes["add"]:
                    it["scene"] = scene_map.get(it["scene"], it["scene"])
    else:
        keep_scene = cfg.get("program_scene")
        imported_scenes = {s["id"] for s in out["scenes"]}
        kept_sc = [
            s for s in cfg["scenes"] if s["id"] == keep_scene and s["id"] not in imported_scenes
        ]
        kept_src_ids = {it.get("source") for s in kept_sc for it in s["items"]}
        imported_sources = {s["id"] for s in out["sources"]}
        kept_src = [
            s for s in cfg["sources"] if s["id"] in kept_src_ids and s["id"] not in imported_sources
        ]
        for things, plan_part, was in (
            (out["sources"], sources, {s["id"]: s for s in cfg["sources"]}),
            (out["scenes"], scenes, {s["id"]: s for s in cfg["scenes"]}),
        ):
            for s in things:
                key = "add" if s["id"] not in was else "same" if was[s["id"]] == s else "replace"
                plan_part[key].append(s["id"])
        kept = {s["id"] for s in kept_sc} | {s["id"] for s in kept_src}
        scenes["remove"] = [s["id"] for s in cfg["scenes"] if s["id"] not in imported_scenes | kept]
        sources["remove"] = [
            s["id"] for s in cfg["sources"] if s["id"] not in imported_sources | kept
        ]
        scenes["keep"] = [{"id": s["id"], "why": "it's on program"} for s in kept_sc]
        sources["keep"] = [
            {"id": s["id"], "why": f"scene `{keep_scene}` uses it"} for s in kept_src
        ]
        new["sources"] = copy.deepcopy(out["sources"]) + kept_src
        new["scenes"] = copy.deepcopy(out["scenes"]) + kept_sc
    unchanged = not any(p[k] for p in (scenes, sources) for k in ("add", "replace", "remove"))
    return {
        "mode": mode,
        "unchanged": unchanged,
        "scenes": scenes,
        "sources": sources,
        "renamed": renamed,
        "problems": [],
        "_cfg": new,
    }


def _public(p: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in p.items() if not k.startswith("_")}


class ObsImports:
    """The engine's side: the collections on its machine and what preview and apply answer."""

    def __init__(self) -> None:
        self.dirs: list[str] = [OBS_DIR, FLATPAK_DIR]
        #: Path on the engine's machine → the collection's JSON.
        self.files: dict[str, dict[str, Any]] = {
            f"{OBS_DIR}/BENCH.json": json.loads((FIXTURES / "obs-bench.json").read_text()),
            f"{OBS_DIR}/Untitled.json": {"name": "Untitled", "sources": []},
        }
        #: Answer every import call with this error (an engine from before #282, say).
        self.refuse: str | None = None
        #: Put these in every plan's ``problems`` (and refuse apply with a 409).
        self.problems: list[str] = []

    def collections(self) -> dict[str, Any]:
        found = [
            {
                "name": c.get("name") or Path(p).stem,
                "path": p,
                "scenes": sum(1 for s in c["sources"] if s.get("id") == "scene"),
                "modified_ms": 1765051200000 - i * 86_400_000,
            }
            for i, (p, c) in enumerate(sorted(self.files.items()))
        ]
        return {"dirs": self.dirs, "collections": found}

    def _collection(self, params: dict[str, Any]) -> dict[str, Any]:
        if ("collection" in params) == ("path" in params):
            raise Refused("give exactly one of `collection` and `path`")
        if "collection" in params:
            c = params["collection"]
            if not isinstance(c, dict) or not isinstance(c.get("sources"), list):
                raise Refused("that isn't an OBS scene collection")
            return c
        path = params["path"]
        if path not in self.files:
            raise Refused(f"no such file: {path}")
        return self.files[path]

    def preview(self, cfg: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        if "mode" in params:
            raise Refused("preview takes no `mode`")
        c = self._collection(params)
        out = convert(c)
        plans = {m: _public(plan(cfg, out, m)) for m in ("replace", "merge")}
        for p in plans.values():
            p["problems"] = list(self.problems)
        return {
            "name": c.get("name"),
            "canvas": cfg["canvas"],
            "resolution": None,
            "program_scene": out["scenes"][0]["id"] if out["scenes"] else None,
            "scenes": [
                {"id": s["id"], "name": s["name"], "items": len(s["items"])} for s in out["scenes"]
            ],
            "sources": [
                {"id": s["id"], "name": s["name"], "kind": s["kind"]} for s in out["sources"]
            ],
            "notes": out["notes"],
            **plans,
        }

    def apply(
        self, cfg: dict[str, Any], params: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """The answer (less ``change`` and ``state``) and the config it leaves."""
        mode = params.get("mode")
        if mode not in ("replace", "merge"):
            raise Refused("`mode` must be replace or merge")
        c = self._collection(params)
        if self.problems:
            raise Refused("the plan has problems: " + "; ".join(self.problems))
        out = convert(c)
        p = plan(cfg, out, mode)
        new = p.pop("_cfg")
        return {"name": c.get("name"), **p, "notes": out["notes"]}, new
