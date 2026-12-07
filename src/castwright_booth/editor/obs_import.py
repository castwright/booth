"""Import from OBS… (castwright/booth#58): an OBS scene collection into the engine's scenes.

The engine does the conversion (castwright/castwright#282), the same one its
``castwright-engine import-obs`` command does. The booth only picks, shows and applies. The wire
format is the one posted on booth#58:

- ``import.obs.collections`` lists the collections in OBS's folders on the engine's machine
  (``dirs``), newest first. A ``.json`` from elsewhere is read here and sent whole.
- ``import.obs.preview`` says which scenes and sources it would make, the import notes (custom
  CSS dropped, windows to pick, audio to name, kinds left out), and a plan for each mode:
  what it adds, replaces, leaves the same, removes and keeps (and why), what it renames, and
  any problems that would stop it.
- ``import.obs.apply`` replaces the scenes or merges them in, as one change: the editor's Undo
  takes it back, and so does the dialog's own Undo while nothing else has changed since. A
  second apply of the same collection changes nothing (``unchanged``, ``change: null``).

Afterwards the dialog shows a thumbnail of each scene it added or replaced (castwright/booth#62),
from ``scene.still`` at 240 wide. Just-imported sources are still starting, so a scene shows its
placeholders at first and is asked again a few times (see :mod:`..panels.stills`).

The dialog also offers to walk through the window captures. The engine asks for each
window on its own screen when it first starts the source, so the walk shows each one in the
editor and says where to look.

Notes are the CLI's plain strings. The booth finds what each is about by the backquoted name it
starts with, and follows the plan's renames to the id it ended up with. Objects (``text``, and
``source``/``scene``/``action``) are read too, should the engine ever send them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..engine import Engine
from ..panels.stills import NEEDS_FULL_TOKEN, ThumbnailFeed, not_live_text, thumb_pixmap
from .model import Config, find

#: What a window capture is called in the engine's config.
WINDOW_KIND = "window-capture"
#: Words in a plain-string note that mean the user has something to do.
_ACTION_WORDS = ("pick the window", "name the pipewire node", "set `codec")
_NAMED = re.compile(r"^(?:scene )?`([^`]+)`")
_ITEM = re.compile(r"item `([^`]+)`")
#: How wide a still the dialog asks for, and how big it shows them.
STILL_W = 240
THUMB = QSize(STILL_W, STILL_W * 9 // 16)


@dataclass
class Note:
    text: str
    source: str | None = None
    scene: str | None = None
    action: str | None = None

    @property
    def needs_action(self) -> bool:
        return bool(self.action)


def read_notes(raw: Any, scenes: list[dict[str, Any]], sources: list[dict[str, Any]]) -> list[Note]:
    """The answer's notes as :class:`Note`, whichever way the engine wrote them."""
    by_name = {s.get("name"): s["id"] for s in sources if "id" in s}
    scene_by_name = {s.get("name"): s["id"] for s in scenes if "id" in s}
    out: list[Note] = []
    for n in raw if isinstance(raw, list) else []:
        if isinstance(n, dict) and isinstance(n.get("text"), str):
            out.append(
                Note(
                    n["text"],
                    n.get("source") if isinstance(n.get("source"), str) else None,
                    n.get("scene") if isinstance(n.get("scene"), str) else None,
                    n.get("action") if isinstance(n.get("action"), str) else None,
                )
            )
        elif isinstance(n, str):
            note = Note(n)
            m = _NAMED.match(n)
            if m and n.startswith("scene "):
                note.scene = scene_by_name.get(m.group(1))
                item = _ITEM.search(n)
                if item:
                    note.source = by_name.get(item.group(1))
            elif m:
                note.source = by_name.get(m.group(1))
                note.scene = None if note.source else scene_by_name.get(m.group(1))
            low = n.lower()
            if "pick the window" in low:
                note.action = "pick-window"
            elif any(w in low for w in _ACTION_WORDS):
                note.action = "check"
            out.append(note)
    return out


def where(cfg: Config | None, scene: str | None, source: str | None) -> tuple[str, int | None]:
    """The scene to show for a note about ``scene`` and/or ``source``, and the item in it to
    select. A source with no scene goes to the first scene it's in. ``("", None)``: nowhere."""
    if cfg is None:
        return "", None
    scenes = cfg.get("scenes", [])
    if scene and find(scenes, scene) is None:
        scene = None
    candidates = [find(scenes, scene)] if scene else scenes
    if source:
        for sc in candidates:
            for i, it in enumerate((sc or {}).get("items", [])):
                if it.get("source") == source:
                    return sc["id"], i
    return (scene or "", None)


def renames(plan: Any) -> dict[tuple[str, str], str]:
    """A plan's ``renamed`` as ``(kind, from) → to``."""
    out: dict[tuple[str, str], str] = {}
    for r in (plan or {}).get("renamed") or [] if isinstance(plan, dict) else []:
        if isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("kind", "from", "to")):
            out[(r["kind"], r["from"])] = r["to"]
    return out


def follow_renames(notes: list[Note], plan: Any) -> list[Note]:
    """Points notes at the ids things ended up with after a merge renamed them."""
    moved = renames(plan)
    for n in notes:
        if n.source:
            n.source = moved.get(("source", n.source), n.source)
        if n.scene:
            n.scene = moved.get(("scene", n.scene), n.scene)
    return notes


def ids_in(part: Any, *keys: str) -> list[str]:
    """The ids under ``keys`` of a plan's ``scenes`` or ``sources`` (``keep`` holds objects)."""
    out: list[str] = []
    for k in keys:
        for x in (part or {}).get(k) or [] if isinstance(part, dict) else []:
            x = x.get("id") if isinstance(x, dict) else x
            if isinstance(x, str):
                out.append(x)
    return out


def window_sources(preview: dict[str, Any], plan: Any) -> list[str]:
    """The window captures an import put in the config, in the order the preview lists them:
    the ones it added, replaced or found already there, under the ids they ended up with."""
    moved = renames(plan)
    there = set(ids_in((plan or {}).get("sources"), "add", "replace", "same"))
    out = []
    for s in preview.get("sources") or []:
        if isinstance(s, dict) and s.get("kind") == WINDOW_KIND and isinstance(s.get("id"), str):
            sid = moved.get(("source", s["id"]), s["id"])
            if sid in there:
                out.append(sid)
    return out


def _count(n: int, what: str) -> str:
    return f"{n} {what}" + ("" if n == 1 else "s")


def describe(plan: Any, names: dict[str, str], done: bool = False) -> str:
    """What a plan does (or did), in a sentence or three of rich text."""
    if not isinstance(plan, dict):
        return ""
    problems = [p for p in plan.get("problems") or [] if isinstance(p, str)]
    if problems:
        return "<b>This can't be imported:</b> " + _esc("; ".join(problems))
    if plan.get("unchanged"):
        return (
            "Nothing changed: everything in it was already here."
            if done
            else "This would change nothing: everything in it is already here."
        )
    sc, src = plan.get("scenes"), plan.get("sources")
    verbs = (
        ("add", "Added" if done else "Adds"),
        ("replace", "replaced" if done else "replaces"),
        ("remove", "removed" if done else "removes"),
    )
    parts = []
    for key, verb in verbs:
        a, b = len(ids_in(sc, key)), len(ids_in(src, key))
        if a or b:
            parts.append(f"{verb.lower()} {_count(a, 'scene')} and {_count(b, 'source')}")
    text = (", ".join(parts) or "changes nothing") + "."
    text = text[0].upper() + text[1:]
    same = len(ids_in(sc, "same"))
    if same:
        text += f" {_count(same, 'scene')} {'was' if same == 1 else 'were'} already there as is."
    kept = [k for k in (sc or {}).get("keep") or [] if isinstance(k, dict) and "id" in k]
    for k in kept:
        name = _esc(names.get(k["id"], k["id"]))
        text += f" {'Kept' if done else 'Keeps'} <b>{name}</b>: {_esc(str(k.get('why', '')))}."
    taken = [r for r in plan.get("renamed") or [] if isinstance(r, dict)]
    if taken:
        listed = ", ".join(_esc(str(r.get("name") or r.get("to"))) for r in taken)
        text += f"<br>Names already taken got a number: {listed}."
    return text


def can_apply(plan: Any) -> bool:
    return isinstance(plan, dict) and not plan.get("problems") and not plan.get("unchanged")


def _when(ms: Any) -> str:
    if not isinstance(ms, int | float):
        return ""
    from datetime import datetime

    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")


def _too_old(msg: str) -> bool:
    return "no method" in msg or "unknown method" in msg


class ObsImportDialog(QDialog):
    """Pick a collection → preview → replace or merge → done (Undo, notes, windows)."""

    #: A note's Show: the scene id ("" for none) and the source id ("" for none).
    show_wanted = Signal(str, str)
    #: Walk through these window captures.
    windows_wanted = Signal(list)

    def __init__(
        self,
        engine: Engine,
        config: Callable[[], Config | None],
        undo: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("obs-import")
        self.setWindowTitle("Import from OBS")
        self.engine = engine
        self._config = config
        self._undo = undo
        #: How the collection is named to the engine: ``{"path"}`` or ``{"collection"}``.
        self.params: dict[str, Any] | None = None
        self.preview: dict[str, Any] | None = None
        self.notes: list[Note] = []
        self.answer: dict[str, Any] | None = None
        self.busy = False
        self.feed = ThumbnailFeed(STILL_W, self)
        self.feed.updated.connect(self._still_updated)
        self.finished.connect(lambda _r: self.feed.stop())
        self.resize(640, 620)

        col = QVBoxLayout(self)
        self.pages = QStackedWidget()
        col.addWidget(self.pages, 1)
        self.status = QLabel()
        self.status.setObjectName("obs-import-status")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.hide()
        col.addWidget(self.status)

        self._build_pick()
        self._build_preview()
        self._build_done()
        self.pages.setCurrentWidget(self.pick_page)
        self.load_collections()

    # ---- pages ----

    def _build_pick(self) -> None:
        page = self.pick_page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(QLabel("<b>Pick an OBS scene collection</b>"))
        self.folder = QLabel("Looking in OBS's folder on the engine's machine…")
        self.folder.setWordWrap(True)
        self.folder.setProperty("cwRole", "muted")
        self.folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.folder)
        self.collections = QListWidget()
        self.collections.setObjectName("obs-collections")
        self.collections.setAccessibleName("OBS scene collections")
        self.collections.itemDoubleClicked.connect(lambda _i: self.preview_picked())
        self.collections.currentRowChanged.connect(lambda _r: self._render_pick())
        col.addWidget(self.collections, 1)
        row = QHBoxLayout()
        self.browse_btn = QPushButton("Browse for a .json…")
        self.browse_btn.setToolTip("A scene collection exported from OBS, from this computer")
        self.browse_btn.clicked.connect(self.browse)
        row.addWidget(self.browse_btn)
        row.addStretch(1)
        self.pick_cancel = QPushButton("Cancel")
        self.pick_cancel.clicked.connect(self.reject)
        row.addWidget(self.pick_cancel)
        self.preview_btn = QPushButton("Preview")
        self.preview_btn.setDefault(True)
        self.preview_btn.clicked.connect(self.preview_picked)
        row.addWidget(self.preview_btn)
        col.addLayout(row)
        self.pages.addWidget(page)

    def _build_preview(self) -> None:
        page = self.preview_page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        self.preview_title = QLabel()
        self.preview_title.setWordWrap(True)
        col.addWidget(self.preview_title)
        self.tree = QTreeWidget()
        self.tree.setObjectName("obs-preview")
        self.tree.setHeaderLabels(["Would make", "What"])
        self.tree.setRootIsDecorated(True)
        col.addWidget(self.tree, 3)
        col.addWidget(QLabel("<b>Import notes</b>"))
        self.preview_notes = QListWidget()
        self.preview_notes.setObjectName("obs-preview-notes")
        self.preview_notes.setWordWrap(True)
        self.preview_notes.currentRowChanged.connect(self._note_picked_in_preview)
        col.addWidget(self.preview_notes, 2)

        modes = QHBoxLayout()
        self.merge_radio = QRadioButton("Merge in")
        self.merge_radio.setToolTip(
            "Add the scenes and sources beside the ones there now; names already taken get a number"
        )
        self.replace_radio = QRadioButton("Replace the scenes")
        self.replace_radio.setToolTip("The engine's scenes and sources become OBS's")
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.merge_radio)
        self.mode_group.addButton(self.replace_radio)
        self.merge_radio.setChecked(True)
        self.merge_radio.toggled.connect(lambda _on: self._render_mode())
        modes.addWidget(self.merge_radio)
        modes.addWidget(self.replace_radio)
        modes.addStretch(1)
        col.addLayout(modes)
        self.mode_note = QLabel()
        self.mode_note.setWordWrap(True)
        self.mode_note.setProperty("cwRole", "muted")
        col.addWidget(self.mode_note)

        row = QHBoxLayout()
        self.back_btn = QPushButton("Back")
        self.back_btn.clicked.connect(self.back)
        row.addWidget(self.back_btn)
        row.addStretch(1)
        self.preview_cancel = QPushButton("Cancel")
        self.preview_cancel.clicked.connect(self.reject)
        row.addWidget(self.preview_cancel)
        self.apply_btn = QPushButton("Import")
        self.apply_btn.setDefault(True)
        self.apply_btn.clicked.connect(self.apply)
        row.addWidget(self.apply_btn)
        col.addLayout(row)
        self.pages.addWidget(page)

    def _build_done(self) -> None:
        page = self.done_page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        self.done_title = QLabel()
        self.done_title.setWordWrap(True)
        col.addWidget(self.done_title)
        self.thumbs = QListWidget()
        self.thumbs.setObjectName("obs-done-thumbs")
        self.thumbs.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumbs.setFlow(QListWidget.Flow.LeftToRight)
        self.thumbs.setWrapping(False)
        self.thumbs.setMovement(QListWidget.Movement.Static)
        self.thumbs.setIconSize(THUMB)
        self.thumbs.setSpacing(6)
        self.thumbs.setFixedHeight(THUMB.height() + 64)
        self.thumbs.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.thumbs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.thumbs.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.thumbs.hide()
        col.addWidget(self.thumbs)
        self.thumbs_note = QLabel()
        self.thumbs_note.setObjectName("obs-done-thumbs-note")
        self.thumbs_note.setProperty("cwRole", "muted")
        self.thumbs_note.hide()
        col.addWidget(self.thumbs_note)
        self.done_hint = QLabel(
            "Notes marked ⚠ need you. Pick one and press Show to go to it in the editor."
        )
        self.done_hint.setWordWrap(True)
        self.done_hint.setProperty("cwRole", "muted")
        col.addWidget(self.done_hint)
        self.done_notes = QListWidget()
        self.done_notes.setObjectName("obs-done-notes")
        self.done_notes.setWordWrap(True)
        self.done_notes.currentRowChanged.connect(lambda _r: self._render_done_buttons())
        self.done_notes.itemDoubleClicked.connect(lambda _i: self.show_note())
        col.addWidget(self.done_notes, 1)
        row = QHBoxLayout()
        self.show_btn = QPushButton("Show")
        self.show_btn.setToolTip("Go to the source this note is about in the scene editor")
        self.show_btn.clicked.connect(self.show_note)
        row.addWidget(self.show_btn)
        self.windows_btn = QPushButton("Pick windows…")
        self.windows_btn.clicked.connect(self.walk_windows)
        row.addWidget(self.windows_btn)
        row.addStretch(1)
        self.undo_btn = QPushButton("Undo import")
        self.undo_btn.clicked.connect(self.undo)
        row.addWidget(self.undo_btn)
        self.close_btn = QPushButton("Close")
        self.close_btn.setDefault(True)
        self.close_btn.clicked.connect(self.accept)
        row.addWidget(self.close_btn)
        col.addLayout(row)
        self.pages.addWidget(page)

    # ---- talking to the engine ----

    def say(self, text: str, kind: str = "error") -> None:
        self.status.setText(text)
        self.status.setProperty("cwRole", "muted" if kind == "info" else kind)
        self.status.setVisible(bool(text))

    def _failed(self, what: str) -> Callable[[str], None]:
        def failed(msg: str) -> None:
            self.busy = False
            if _too_old(msg):
                self.say(
                    "This engine can't import from OBS yet. It needs a newer engine "
                    "(castwright/castwright#282)."
                )
            else:
                self.say(f"Couldn't {what}: {msg}")
            self._render()

        return failed

    def load_collections(self) -> None:
        def got(r: Any) -> None:
            self.collections.clear()
            r = r if isinstance(r, dict) else {}
            dirs = [d for d in r.get("dirs") or [] if isinstance(d, str)]
            found = [c for c in r.get("collections") or [] if isinstance(c, dict) and "path" in c]
            self.folder.setToolTip("\n".join(dirs))
            if found:
                self.folder.setText(
                    "OBS's scene collections on the engine's machine, newest first:"
                )
            elif dirs:
                self.folder.setText(
                    f"No scene collections in {' or '.join(dirs)} on the engine's machine. "
                    "Browse for an exported .json instead."
                )
            else:
                self.folder.setText(
                    "OBS isn't installed on the engine's machine. Browse for an exported .json "
                    "instead."
                )
            for c in found:
                bits = [c.get("name") or Path(c["path"]).stem]
                if isinstance(c.get("scenes"), int):
                    bits.append(_count(c["scenes"], "scene"))
                if _when(c.get("modified_ms")):
                    bits.append(_when(c.get("modified_ms")))
                row = QListWidgetItem("   ·   ".join(bits))
                row.setData(Qt.ItemDataRole.UserRole, c["path"])
                row.setToolTip(c["path"])
                self.collections.addItem(row)
            if found:
                self.collections.setCurrentRow(0)
            self._render()

        def failed(msg: str) -> None:
            self.folder.setText("Couldn't list OBS's folder on the engine's machine.")
            self._failed("list the collections")(msg)

        self.engine.call("import.obs.collections", ok=got, err=failed)

    def preview_picked(self) -> None:
        row = self.collections.currentItem()
        if row is None:
            return
        self.ask_preview({"path": row.data(Qt.ItemDataRole.UserRole)}, row.text().split("   ")[0])

    def browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "OBS scene collection",
            str(Path.home()),
            "OBS scene collections (*.json);;All files (*)",
        )
        if path:
            self.read_file(path)

    def read_file(self, path: str) -> None:
        """A collection on this computer, sent to the engine whole."""
        try:
            collection = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            self.say(f"Couldn't read {Path(path).name}: {e}")
            return
        if not isinstance(collection, dict) or not isinstance(collection.get("sources"), list):
            self.say(f"{Path(path).name} isn't an OBS scene collection.")
            return
        self.ask_preview({"collection": collection}, collection.get("name") or Path(path).stem)

    def ask_preview(self, params: dict[str, Any], name: str) -> None:
        self.busy = True
        self.say("Reading the collection…", "info")
        self._render()

        def got(r: Any) -> None:
            self.busy = False
            self.say("")
            self.params, self.preview = params, (r if isinstance(r, dict) else {})
            self.notes = read_notes(
                self.preview.get("notes"),
                self.preview.get("scenes") or [],
                self.preview.get("sources") or [],
            )
            title = self.preview.get("name") or name
            self.preview_title.setText(f"<b>{_esc(str(title))}</b>")
            self._fill_preview()
            self.pages.setCurrentWidget(self.preview_page)
            self._render()

        self.engine.call("import.obs.preview", params, ok=got, err=self._failed("read it"))

    def mode(self) -> str:
        return "replace" if self.replace_radio.isChecked() else "merge"

    def apply(self) -> None:
        if self.params is None or self.busy:
            return
        self.busy = True
        self.say("Importing…", "info")
        self._render()

        def got(r: Any) -> None:
            self.busy = False
            self.say("")
            self.answer = r if isinstance(r, dict) else {}
            p = self.preview or {}
            self.notes = follow_renames(
                read_notes(self.answer.get("notes"), p.get("scenes") or [], p.get("sources") or []),
                self.answer,
            )
            self._fill_done()
            self.pages.setCurrentWidget(self.done_page)
            self._render()

        self.engine.call(
            "import.obs.apply",
            {**self.params, "mode": self.mode()},
            ok=got,
            err=self._failed("import it"),
        )

    def back(self) -> None:
        self.say("")
        self.pages.setCurrentWidget(self.pick_page)
        self._render()

    def undo(self) -> None:
        if self.can_undo():
            self._undo()
            self.answer = None
            self._fill_thumbs()
            self.say("The import was undone.", "info")
            self.undo_btn.setEnabled(False)
            self.show_btn.setEnabled(False)
            self.windows_btn.setEnabled(False)

    def can_undo(self) -> bool:
        """The import is the engine's newest change: nothing has been edited since."""
        if self.answer is None:
            return False
        change = self.answer.get("change")
        seq = change.get("seq") if isinstance(change, dict) else None
        cfg = self._config()
        now = cfg.get("seq") if cfg is not None else None
        # Behind the import's seq: the read after it hasn't landed yet.
        return isinstance(seq, int) and (not isinstance(now, int) or now <= seq)

    def show_note(self) -> None:
        row = self.done_notes.currentRow()
        if not 0 <= row < len(self.notes):
            return
        n = self.notes[row]
        if n.source or n.scene:
            self.show_wanted.emit(n.scene or "", n.source or "")

    def walk_windows(self) -> None:
        ids = window_sources(self.preview or {}, self.answer)
        if ids:
            self.windows_wanted.emit(ids)
            self.accept()

    # ---- what's shown ----

    def _fill_preview(self) -> None:
        p = self.preview or {}
        self.tree.clear()
        scenes = [s for s in p.get("scenes") or [] if isinstance(s, dict)]
        sources = [s for s in p.get("sources") or [] if isinstance(s, dict)]
        top = QTreeWidgetItem([f"{len(scenes)} scenes", ""])
        for s in scenes:
            n = s.get("items")
            row = QTreeWidgetItem(
                [s.get("name") or s.get("id", ""), f"{n} items" if isinstance(n, int) else ""]
            )
            row.setData(0, Qt.ItemDataRole.UserRole, ("scene", s.get("id")))
            top.addChild(row)
        self.tree.addTopLevelItem(top)
        top.setExpanded(True)
        top = QTreeWidgetItem([f"{len(sources)} sources", ""])
        for s in sources:
            row = QTreeWidgetItem([s.get("name") or s.get("id", ""), s.get("kind", "")])
            row.setData(0, Qt.ItemDataRole.UserRole, ("source", s.get("id")))
            top.addChild(row)
        self.tree.addTopLevelItem(top)
        top.setExpanded(True)
        self.tree.resizeColumnToContents(0)
        self._fill_notes(self.preview_notes)
        self._render_mode()

    def _fill_notes(self, w: QListWidget) -> None:
        w.clear()
        if not self.notes:
            row = QListWidgetItem("Nothing to note: everything carries over.")
            row.setFlags(Qt.ItemFlag.NoItemFlags)
            w.addItem(row)
            return
        # The ones that need the user first.
        self.notes.sort(key=lambda n: not n.needs_action)
        for n in self.notes:
            w.addItem(QListWidgetItem(("⚠ " if n.needs_action else "· ") + n.text))

    def _note_picked_in_preview(self, row: int) -> None:
        if not 0 <= row < len(self.notes):
            return
        n = self.notes[row]
        want = ("source", n.source) if n.source else ("scene", n.scene) if n.scene else None
        if want is None:
            return
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                if tuple(top.child(j).data(0, Qt.ItemDataRole.UserRole) or ()) == want:
                    self.tree.setCurrentItem(top.child(j))
                    return

    def plan(self) -> Any:
        """The preview's plan for the mode picked."""
        return (self.preview or {}).get(self.mode())

    def names(self) -> dict[str, str]:
        """Ids → names, from the editor's config and the preview."""
        out = {}
        cfg = self._config() or {}
        p = self.preview or {}
        for things in (cfg.get("scenes"), cfg.get("sources"), p.get("scenes"), p.get("sources")):
            for t in things or []:
                if isinstance(t, dict) and isinstance(t.get("id"), str):
                    out[t["id"]] = t.get("name") or t["id"]
        return out

    def _render_mode(self) -> None:
        text = describe(self.plan(), self.names())
        if self.mode() == "replace" and can_apply(self.plan()):
            text += " Undo brings back what was there."
        self.mode_note.setText(text)
        self.apply_btn.setText("Replace" if self.mode() == "replace" else "Merge in")
        self._render()

    def _fill_done(self) -> None:
        a = self.answer or {}
        name = _esc(str(a.get("name") or (self.preview or {}).get("name") or "the collection"))
        how = "replaced the scenes" if a.get("mode") == "replace" else "merged in"
        if a.get("unchanged"):
            title = f"<b>{name}: nothing to import.</b>"
        else:
            title = f"<b>Imported {name}, {how}.</b>"
        self.done_title.setText(f"{title}<br>{describe(a, self.names(), done=True)}")
        self._fill_notes(self.done_notes)
        windows = window_sources(self.preview or {}, a)
        self.windows_btn.setVisible(bool(windows))
        self.windows_btn.setText(
            f"Pick {len(windows)} window" + ("s…" if len(windows) != 1 else "…")
        )
        self.windows_btn.setToolTip(
            "Go through the window captures one at a time; the engine asks for each window "
            "on its own screen"
        )
        self.done_hint.setVisible(any(n.needs_action for n in self.notes))
        self._fill_thumbs()

    def thumb_scenes(self) -> list[str]:
        """The scenes the import added or replaced, under the ids they ended up with."""
        a = self.answer
        if not a or a.get("unchanged"):
            return []
        return list(dict.fromkeys(ids_in(a.get("scenes"), "add", "replace")))

    def _fill_thumbs(self) -> None:
        scenes = self.thumb_scenes()
        if scenes:
            self.feed.set_engine(self.engine)
        self.feed.set_scenes(scenes)
        names = self.names()
        self.thumbs.clear()
        for sid in scenes:
            item = QListWidgetItem(names.get(sid, sid))
            item.setData(Qt.ItemDataRole.UserRole, sid)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.thumbs.addItem(item)
        self._render_thumbs()

    def _render_thumbs(self) -> None:
        names = self.names()
        dpr = self.devicePixelRatioF() or 1.0
        on = self.feed.available
        for i in range(self.thumbs.count()):
            item = self.thumbs.item(i)
            self._draw_thumb(item, names, dpr)
        self.thumbs.setVisible(on and self.thumbs.count() > 0)
        token = self.feed.unavailable == NEEDS_FULL_TOKEN and self.thumbs.count() > 0
        self.thumbs_note.setText(
            "Scene thumbnails need the engine's full API token." if token else ""
        )
        self.thumbs_note.setVisible(token)

    def _draw_thumb(self, item: QListWidgetItem, names: dict[str, str], dpr: float) -> None:
        sid = item.data(Qt.ItemDataRole.UserRole)
        still = self.feed.stills.get(sid)
        item.setIcon(QIcon(thumb_pixmap(still, THUMB.width(), THUMB.height(), dpr)))
        tip = not_live_text(still, names)
        if still is None:
            tip = "Drawing…"
        elif not tip:
            tip = "Every source is live."
        else:
            tip += "\nSources that were just imported may still be starting."
        item.setToolTip(f"{names.get(sid, sid)}\n{tip}")

    def _still_updated(self, scene: str) -> None:
        if not scene:
            self._render_thumbs()
            return
        names = self.names()
        dpr = self.devicePixelRatioF() or 1.0
        for i in range(self.thumbs.count()):
            item = self.thumbs.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == scene:
                self._draw_thumb(item, names, dpr)

    def _render_pick(self) -> None:
        self.preview_btn.setEnabled(self.collections.currentItem() is not None and not self.busy)

    def _render_done_buttons(self) -> None:
        row = self.done_notes.currentRow()
        n = self.notes[row] if 0 <= row < len(self.notes) else None
        self.show_btn.setEnabled(
            self.answer is not None and n is not None and bool(n.source or n.scene)
        )
        self.undo_btn.setEnabled(self.can_undo())
        self.undo_btn.setToolTip(
            "Put the scenes back as they were before the import"
            if self.can_undo()
            else "Something changed after the import: use the editor's Undo"
        )

    def _render(self) -> None:
        self._render_pick()
        self.browse_btn.setEnabled(not self.busy)
        self.apply_btn.setEnabled(
            not self.busy and self.params is not None and can_apply(self.plan())
        )
        self.back_btn.setEnabled(not self.busy)
        self._render_done_buttons()


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class WindowPass(QFrame):
    """The guided pass over the window captures an import made: one at a time, shown in the
    editor, with where to pick the window."""

    #: Show this source in the editor.
    show_wanted = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("window-pass")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.ids: list[str] = []
        self.names: dict[str, str] = {}
        self.at = 0
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        self.text = QLabel()
        self.text.setWordWrap(True)
        row.addWidget(self.text, 1)
        self.prev_btn = QPushButton("Back")
        self.prev_btn.clicked.connect(lambda: self.go(self.at - 1))
        self.next_btn = QPushButton("Next")
        self.next_btn.clicked.connect(lambda: self.go(self.at + 1))
        self.done_btn = QPushButton("Done")
        self.done_btn.clicked.connect(self.stop)
        for b in (self.prev_btn, self.next_btn, self.done_btn):
            row.addWidget(b)
        self.hide()

    def start(self, ids: list[str], names: dict[str, str]) -> None:
        self.ids, self.names = list(ids), dict(names)
        if not self.ids:
            self.stop()
            return
        self.show()
        self.go(0)

    def go(self, at: int) -> None:
        if not self.ids:
            return
        self.at = max(0, min(at, len(self.ids) - 1))
        sid = self.ids[self.at]
        name = _esc(self.names.get(sid, sid))
        self.text.setText(
            f"<b>Window {self.at + 1} of {len(self.ids)}: {name}.</b> The engine asks which "
            "window to capture on its own screen when it first starts this source: pick it "
            "there once, and the engine remembers it."
        )
        self.prev_btn.setEnabled(self.at > 0)
        last = self.at == len(self.ids) - 1
        self.next_btn.setEnabled(not last)
        self.done_btn.setDefault(last)
        self.show_wanted.emit(sid)

    def stop(self) -> None:
        self.ids = []
        self.hide()
