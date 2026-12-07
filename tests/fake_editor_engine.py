"""A stand-in for the engine's editor, for the scene editor's tests: it answers
``edit.config``, ``edit.apply``, ``edit.undo``, ``edit.redo``, ``filters.list``, the OBS
import (see :mod:`fake_obs_import`) and ``scene.still`` (see :mod:`fake_stills`) over a
:class:`FakeSocket`, applies the ops the way ``castwright_core::edit`` does, keeps an undo
history, and sends ``scene.edited`` after each change."""

from __future__ import annotations

import copy
import json
from typing import Any

from PySide6.QtCore import QObject, QTimer

from conftest import FakeSocket
from fake_obs_import import ObsImports, Refused
from fake_stills import FakeStills

AUDIO_DEVICES = [
    {
        "kind": "system",
        "node": "@DEFAULT_MONITOR@",
        "name": "System audio",
        "default": False,
        "following": "LG TV",
    },
    {"kind": "input", "node": "alsa_input.dji", "name": "DJI Mic", "default": True},
    {"kind": "input", "node": "alsa_input.tuner", "name": "ClearClick", "default": False},
    {"kind": "output", "node": "alsa_output.hdmi.monitor", "name": "LG TV", "default": True},
]

FILTER_KINDS = [
    {
        "type": "color-correction",
        "about": "Brightness, contrast, saturation",
        "params": [
            {"name": "brightness", "kind": "number", "default": 0, "min": -1, "max": 1},
            {"name": "contrast", "kind": "number", "default": 1, "min": 0, "max": 4},
        ],
    },
    {
        "type": "image-mask",
        "about": "Shows the picture through a mask image",
        "params": [{"name": "path", "kind": "path"}],
    },
]


def base_config() -> dict[str, Any]:
    return {
        "canvas": {"width": 1920, "height": 1080, "fps": 30},
        "program_scene": "main",
        "sources": [
            {"id": "cam", "name": "Camera", "kind": "test-pattern", "width": 1280, "height": 720},
            {"id": "logo", "name": "Logo", "kind": "color", "color": "#ff0000"},
            {"id": "mic", "name": "Mic", "kind": "pipewire-audio"},
        ],
        "scenes": [
            {
                "id": "main",
                "name": "Main",
                "items": [
                    {"source": "cam", "transform": {"x": 0, "y": 0, "width": 960, "height": 540}},
                    {
                        "source": "logo",
                        "transform": {"x": 1600, "y": 40, "width": 200, "height": 100},
                    },
                    {"source": "mic"},
                ],
            },
            {"id": "brb", "name": "Be right back", "items": []},
        ],
        "sizes": {"cam": [1280, 720]},
    }


class EditError(Exception):
    pass


def apply_op(cfg: dict[str, Any], op: dict[str, Any]) -> None:
    kind = op["op"]

    def scene(sid: str) -> dict[str, Any]:
        for s in cfg["scenes"]:
            if s["id"] == sid:
                return s
        raise EditError(f"no scene {sid!r}")

    if kind == "batch":
        for o in op["ops"]:
            apply_op(cfg, o)
    elif kind == "set-item":
        items = scene(op["scene"])["items"]
        if op["index"] >= len(items):
            raise EditError("no such item")
        item = items[op["index"]]
        for k, v in op.items():
            if k in ("op", "scene", "index"):
                continue
            if v is None:
                item.pop(k, None)
            else:
                item[k] = v
    elif kind == "move-item":
        items = scene(op["scene"])["items"]
        items.insert(op["to"], items.pop(op["from"]))
    elif kind == "add-item":
        scene(op["scene"])["items"].insert(op["index"], op["item"])
    elif kind == "remove-item":
        scene(op["scene"])["items"].pop(op["index"])
    elif kind == "add-scene":
        if any(s["id"] == op["scene"]["id"] for s in cfg["scenes"]):
            raise EditError("taken")
        cfg["scenes"].insert(op["index"], op["scene"])
    elif kind == "remove-scene":
        cfg["scenes"].remove(scene(op["id"]))
    elif kind == "rename-scene":
        scene(op["id"])["name"] = op["name"]
    elif kind == "duplicate-scene":
        orig = scene(op["id"])
        dup = copy.deepcopy(orig)
        dup["id"], dup["name"] = op["new_id"], op["name"]
        cfg["scenes"].insert(cfg["scenes"].index(orig) + 1, dup)
    elif kind == "add-source":
        cfg["sources"].insert(op["index"], op["source"])
    else:
        raise EditError(f"unknown op {kind}")


class EditorSocket(FakeSocket):
    """Answers the editor's calls a tick later, like a real socket."""

    def __init__(self, parent: QObject | None = None, cfg: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg or base_config()
        self.undo: list[dict[str, Any]] = []
        self.redo: list[dict[str, Any]] = []
        self.seq = 0
        self.engine: Any = None
        self.refuse: str | None = None
        #: Answer ``audio.devices`` as an engine from before it existed would.
        self.no_devices = False
        #: The OBS import (castwright#282).
        self.obs = ObsImports()
        #: Scene stills (castwright#291); a scene just imported shows its sources starting.
        self.stills = FakeStills(self)
        #: Calls sent and not answered yet.
        self.pending = 0

    @property
    def calls(self) -> list[dict[str, Any]]:
        return [json.loads(t) for t in self.sent]

    def edits(self) -> list[dict[str, Any]]:
        """The ops sent with ``edit.apply``, in order."""
        return [c["params"] for c in self.calls if c["method"] == "edit.apply"]

    def methods(self) -> list[str]:
        return [c["method"] for c in self.calls]

    def sendTextMessage(self, text: str) -> int:
        n = super().sendTextMessage(text)
        m = json.loads(text)
        self.pending += 1
        QTimer.singleShot(0, self, lambda: self._answer_one(m))
        return n

    def _reply(
        self, call_id: int, result: Any = None, error: str | None = None, code: int | None = None
    ) -> None:
        msg: dict[str, Any] = {"id": call_id}
        if error is not None:
            msg["error"] = {"message": error} if code is None else {"code": code, "message": error}
        else:
            msg["result"] = result
        self.engine.on_message(msg)

    def config(self) -> dict[str, Any]:
        out = copy.deepcopy(self.cfg)
        out.update(seq=self.seq, can_undo=bool(self.undo), can_redo=bool(self.redo))
        return out

    def _answer_one(self, m: dict[str, Any]) -> None:
        try:
            self._answer(m)
        finally:
            self.pending -= 1

    def _answer(self, m: dict[str, Any]) -> None:
        method, params, cid = m["method"], m.get("params") or {}, m["id"]
        if method == "edit.config":
            self._reply(cid, self.config())
        elif method == "filters.list":
            self._reply(cid, {"filters": FILTER_KINDS})
        elif method == "edit.apply":
            if self.refuse:
                self._reply(cid, error=self.refuse)
                return
            before = copy.deepcopy(self.cfg)
            try:
                apply_op(self.cfg, params)
            except (EditError, IndexError, KeyError) as e:
                self.cfg = before
                self._reply(cid, error=str(e))
                return
            self.undo.append(before)
            self.redo.clear()
            self._changed(cid)
        elif method in ("edit.undo", "edit.redo"):
            stack, other = (
                (self.undo, self.redo) if method == "edit.undo" else (self.redo, self.undo)
            )
            if not stack:
                self._reply(cid, error="nothing to " + method.split(".")[1])
                return
            other.append(copy.deepcopy(self.cfg))
            self.cfg = stack.pop()
            self._changed(cid)
        elif method in ("program.get",):
            self._reply(cid, {"scene": self.cfg["program_scene"]})
        elif method == "audio.devices":
            if self.no_devices:
                self._reply(cid, error="no method `audio.devices`")
            else:
                self._reply(cid, {"devices": AUDIO_DEVICES})
        elif method == "scene.still":
            self.stills.scenes = {
                s["id"]: [it["source"] for it in s.get("items", []) if "source" in it]
                for s in self.cfg["scenes"]
            }

            def answered(result: Any, error: dict[str, Any] | None) -> None:
                if error is None:
                    self._reply(cid, result)
                else:
                    self._reply(cid, error=error["message"], code=error["code"])

            self.stills.answer(params, answered)
        elif method.startswith("import.obs."):
            self._import(cid, method, params)
        elif method == "catalog.get":
            self._reply(cid, {"scenes": [], "units": []})
        else:
            self._reply(cid, error=f"no method {method}")

    def _import(self, cid: int, method: str, params: dict[str, Any]) -> None:
        if self.obs.refuse:
            self._reply(cid, error=self.obs.refuse)
            return
        try:
            if method == "import.obs.collections":
                self._reply(cid, self.obs.collections())
            elif method == "import.obs.preview":
                self._reply(cid, self.obs.preview(self.cfg, params))
            elif method == "import.obs.apply":
                answer, new = self.obs.apply(self.cfg, params)
                if answer["unchanged"]:
                    self._reply(cid, {**answer, "change": None, "state": self._state()})
                    return
                self.undo.append(copy.deepcopy(self.cfg))
                self.redo.clear()
                self.cfg = new
                for sid in answer["scenes"]["add"] + answer["scenes"]["replace"]:
                    self.stills.start(sid)
                self._changed(cid, answer)
                self.engine.on_message(
                    {
                        "event": "import.obs.applied",
                        "data": {
                            k: answer[k] for k in ("name", "mode", "scenes", "sources", "renamed")
                        }
                        | {"seq": self.seq},
                    }
                )
            else:
                self._reply(cid, error=f"no method {method}")
        except Refused as e:
            self._reply(cid, error=str(e))

    def _state(self) -> dict[str, Any]:
        return {"seq": self.seq, "can_undo": bool(self.undo), "can_redo": bool(self.redo)}

    def _changed(self, cid: int, answer: dict[str, Any] | None = None) -> None:
        self.seq += 1
        state = {"seq": self.seq, "can_undo": bool(self.undo), "can_redo": bool(self.redo)}
        change = {"seq": self.seq, "kind": "edit"} if answer else {"seq": self.seq}
        self._reply(cid, {**(answer or {}), "change": change, "state": state})
        self.engine.on_message({"event": "scene.edited", "data": {"state": state}})
