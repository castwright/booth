"""Picking, importing and exporting themes (castwright/booth#7), and the one worn on stream
(castwright/booth#39).

The kept theme is remembered in the booth's settings as the engine's stylesheet for it, so
the booth opens themed before it connects. While connected, the list comes from the engine
(`themes.list`), and every theme brought in goes through the engine's checker
(`themes.check`) before it's previewed or installed (`themes.install`).

The booth's own theme and the active theme are separate: the booth keeps its own look, and
`themes.use` sets the theme overlays wear on stream for every client (`themes.active`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QSettings, QStandardPaths, Qt, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .theme import BUILTINS, QtTheme

EXTENSION = ".cwtheme.toml"
#: The biggest theme file the engine reads (castwright_core::theme::MAX_FILE).
MAX_FILE = 64 * 1024

DEFAULT = "dark"

#: After the active theme's name in the picker.
ON_STREAM_MARK = " · on stream"


def theme_id(source: str) -> str:
    """An id from a file name or URL: `My Theme.cwtheme.toml` → `my-theme`.
    The same rule as the Tauri desk's `themeId`."""
    s = source.strip()
    if re.match(r"^[a-z]+://", s, re.I):
        s = QUrl(s).fileName()
    s = re.sub(r"\.cwtheme\.toml$", "", s, flags=re.I)
    s = re.sub(r"\.toml$", "", s, flags=re.I)
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40].rstrip("-")


def free_path(folder: Path, name: str) -> Path:
    """`folder/name`, or `name-2`, `name-3`… if it's taken: an export never overwrites."""
    stem = name.removesuffix(EXTENSION)
    path = folder / name
    n = 2
    while path.exists():
        path = folder / f"{stem}-{n}{EXTENSION}"
        n += 1
    return path


class BoothThemes(QObject):
    """The theme this booth keeps, applied to the whole app."""

    changed = Signal(str)

    def __init__(self, app: QApplication, settings: QSettings, parent: QObject | None = None):
        super().__init__(parent)
        self.app = app
        self.settings = settings

    @property
    def kept_id(self) -> str:
        v = self.settings.value("theme/id")
        return v if isinstance(v, str) and v else DEFAULT

    def kept_stylesheet(self) -> str | None:
        v = self.settings.value("theme/stylesheet")
        return v if isinstance(v, str) and v else None

    def theme_for(self, theme_id_: str, stylesheet: str | None) -> QtTheme:
        if stylesheet:
            try:
                return QtTheme.from_css(stylesheet)
            except (ValueError, KeyError):
                pass
        return QtTheme.builtin(theme_id_ if theme_id_ in BUILTINS else DEFAULT)

    def apply_kept(self) -> None:
        """Applies the kept theme, from the settings alone (no engine needed)."""
        self.theme_for(self.kept_id, self.kept_stylesheet()).apply(self.app)

    def preview(self, theme_id_: str, stylesheet: str | None) -> None:
        self.theme_for(theme_id_, stylesheet).apply(self.app)

    def keep(self, theme_id_: str, stylesheet: str | None) -> None:
        self.settings.setValue("theme/id", theme_id_)
        self.settings.setValue("theme/stylesheet", stylesheet or "")
        self.apply_kept()
        self.changed.emit(theme_id_)

    def refresh(self, engine: Any) -> None:
        """On connecting, or when the engine's themes change: pick up the kept theme's latest
        version. A theme the engine no longer has, or that's now broken, stays as it was."""

        def got(r: Any) -> None:
            css = r.get("stylesheet") if isinstance(r, dict) and r.get("valid") else None
            if isinstance(css, str) and css != self.kept_stylesheet():
                self.keep(self.kept_id, css)

        engine.call("themes.get", {"id": self.kept_id}, ok=got, err=lambda _e: None)


class ThemeDialog(QDialog):
    """Theme…: the engine's themes, previewed as they're picked. Use keeps one; Cancel puts
    the old one back."""

    def __init__(self, themes: BoothThemes, engine: Any | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Theme")
        self.themes = themes
        self.engine = engine
        self._was = (themes.kept_id, themes.kept_stylesheet())
        self._choice: tuple[str, str | None] | None = None
        self.editor: QDialog | None = None
        self._net = QNetworkAccessManager(self)
        #: The theme overlays wear on stream (`themes.active`), or None if it isn't known.
        self.active: str | None = None
        if engine is not None:
            state = getattr(engine, "state", None)
            if isinstance(state, dict):
                self.active = state.get("active_theme")
            changed = getattr(engine, "changed", None)
            if changed is not None:
                changed.connect(self._engine_changed)

        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._picked)
        self.note = QLabel()
        self.note.setProperty("cwRole", "muted")
        self.note.setWordWrap(True)

        self.import_file = QPushButton("Import file…")
        self.import_file.clicked.connect(self._import_file)
        self.import_url = QPushButton("Import from URL…")
        self.import_url.clicked.connect(self._import_url)
        self.export = QPushButton("Export…")
        self.export.clicked.connect(self.export_current)
        self.edit_copy = QPushButton("Edit a copy…")
        self.edit_copy.clicked.connect(lambda: self.edit(copy=True))
        self.edit_own = QPushButton("Edit…")
        self.edit_own.clicked.connect(lambda: self.edit(copy=False))
        self.on_stream = QPushButton("Use on stream")
        self.on_stream.setToolTip(
            "Make this the theme overlays wear on stream. The booth keeps its own theme."
        )
        self.on_stream.setEnabled(False)
        self.on_stream.clicked.connect(self.use_on_stream)
        self.use = QPushButton("Use this theme")
        self.use.setProperty("cwRole", "accent")
        self.use.setDefault(True)
        self.use.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)

        tools = QHBoxLayout()
        for b in (self.import_file, self.import_url, self.export, self.edit_copy, self.edit_own):
            tools.addWidget(b)
        tools.addStretch(1)
        actions = QHBoxLayout()
        actions.addWidget(self.on_stream)
        actions.addStretch(1)
        actions.addWidget(cancel)
        actions.addWidget(self.use)
        col = QVBoxLayout(self)
        col.addWidget(self.list, 1)
        col.addWidget(self.note)
        col.addLayout(tools)
        col.addLayout(actions)
        self.resize(460, 420)

        if self.connected:
            self.reload()
        else:
            for b in (
                self.import_file,
                self.import_url,
                self.export,
                self.edit_copy,
                self.edit_own,
            ):
                b.setEnabled(False)
            self.note.setText("Not connected: only the built-in themes are here.")
            self.fill(
                [{"id": t, "name": t.title(), "builtin": True, "valid": True} for t in BUILTINS]
            )

    @property
    def connected(self) -> bool:
        return self.engine is not None and self.engine.is_open

    # ---- the list ----

    def reload(self, select: str | None = None) -> None:
        self.engine.call(
            "themes.list",
            ok=lambda r: self.fill((r or {}).get("themes", []), select, (r or {}).get("active")),
            err=lambda e: self.say(f"Couldn't list the engine's themes: {e}"),
        )

    def fill(
        self,
        listing: list[dict[str, Any]],
        select: str | None = None,
        active: str | None = None,
    ) -> None:
        if isinstance(active, str):
            self.active = active
        self.list.blockSignals(True)
        self.list.clear()
        want = select or self.themes.kept_id
        current = None
        for t in listing:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, t)
            if not t.get("valid", True):
                problems = t.get("problems") or []
                item.setToolTip("\n".join(problems))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.list.addItem(item)
            if t["id"] == want:
                current = item
        self._label_all()
        self.list.blockSignals(False)
        if current is not None:
            self.list.setCurrentItem(current)

    def _label_all(self) -> None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            t = item.data(Qt.ItemDataRole.UserRole)
            label = t.get("name") or t["id"]
            if t.get("author"):
                label += f" — {t['author']}"
            if not t.get("valid", True):
                n = len(t.get("problems") or [])
                label += f" (can't be used: {n} problem{'s' if n != 1 else ''})"
            if t["id"] == self.active:
                label += ON_STREAM_MARK
            item.setText(label)
        self._update_on_stream()

    def _update_on_stream(self) -> None:
        item = self.list.currentItem()
        t = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        self.on_stream.setEnabled(
            self.connected
            # An engine from before the active theme never says which one it is.
            and self.active is not None
            and t is not None
            and t.get("valid", True)
            and t["id"] != self.active
        )

    def _engine_changed(self, change: str) -> None:
        if change == "active_theme":
            self.active = self.engine.state.get("active_theme")
            self._label_all()

    def use_on_stream(self) -> None:
        """Makes the selected theme the one overlays wear (`themes.use`), for every client."""
        item = self.list.currentItem()
        if item is None or not self.connected:
            return
        tid = item.data(Qt.ItemDataRole.UserRole)["id"]

        def done(r: Any) -> None:
            self.active = r.get("id", tid) if isinstance(r, dict) else tid
            self._label_all()
            self.say(f"Overlays now wear “{self.active}”.")

        self.engine.call("themes.use", {"id": tid}, ok=done, err=self.say)

    def _picked(self, item: QListWidgetItem | None, _prev: Any = None) -> None:
        if item is None:
            return
        t = item.data(Qt.ItemDataRole.UserRole)
        tid = t["id"]
        self.say(t.get("description") or "")
        self.edit_own.setEnabled(self.connected and t.get("valid", True) and not t.get("builtin"))
        self.edit_copy.setEnabled(self.connected and t.get("valid", True))
        self._update_on_stream()
        if not self.connected:
            self._choice = (tid, None)
            self.themes.preview(tid, None)
            return

        def got(r: Any) -> None:
            css = r.get("stylesheet") if isinstance(r, dict) else None
            self._choice = (tid, css)
            self.themes.preview(tid, css)
            if isinstance(r, dict) and (r.get("css") or "").strip():
                extra = "Its extra CSS is for web pages; the booth ignores it."
                note = self.note.text()
                self.say(f"{note}\n{extra}" if note else extra)

        self.engine.call("themes.get", {"id": tid}, ok=got, err=self.say)

    # ---- in and out ----

    def _import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import a theme", str(Path.home()), "Castwright themes (*.cwtheme.toml *.toml)"
        )
        if path:
            self.import_path(Path(path))

    def import_path(self, p: Path) -> None:
        if p.stat().st_size > MAX_FILE:
            self.say(f"{p.name} is bigger than {MAX_FILE // 1024} KiB, too big for a theme.")
            return
        self.bring_in(theme_id(p.name), p.read_text(encoding="utf-8", errors="replace"))

    def _import_url(self) -> None:
        url, ok = QInputDialog.getText(self, "Import a theme", "Theme URL (http or https):")
        if ok and url.strip():
            self.fetch(url.strip(), lambda text: self.bring_in(theme_id(url), text))

    def fetch(self, url: str, done: Callable[[str], None]) -> None:
        """Downloads a theme: http(s) only, and no more than a theme can be."""
        u = QUrl(url)
        if u.scheme() not in ("http", "https") or not u.host():
            self.say("That isn't a web address.")
            return
        reply = self._net.get(QNetworkRequest(u))

        def finished() -> None:
            data = bytes(reply.readAll().data())
            failed = reply.error() != QNetworkReply.NetworkError.NoError
            why = reply.errorString()
            reply.deleteLater()
            if failed:
                self.say(f"Couldn't download it: {why}")
            elif len(data) > MAX_FILE:
                self.say(f"That's bigger than {MAX_FILE // 1024} KiB, too big for a theme.")
            else:
                done(data.decode("utf-8", errors="replace"))

        reply.finished.connect(finished)

    def confirm(self, question: str) -> bool:
        """Asks yes or no. Its own method so tests can answer."""
        return QMessageBox.question(self, "Theme", question) == QMessageBox.StandardButton.Yes

    def refuse(self, problems: list[str]) -> None:
        n = len(problems)
        QMessageBox.warning(
            self,
            "Theme",
            f"That theme can't be used, for {n} reason{'s' if n != 1 else ''}:\n\n• "
            + "\n• ".join(problems),
        )

    def bring_in(self, tid: str, text: str) -> None:
        """Checks a theme on the engine, previews it, and installs it if it's wanted."""
        if not tid:
            self.say("That name doesn't make a theme id.")
            return

        def checked(r: Any) -> None:
            if not isinstance(r, dict) or not r.get("ok"):
                self.refuse((r or {}).get("problems") or ["the engine refused it"])
                return
            self.themes.preview(tid, r.get("stylesheet"))
            replace = bool(r.get("exists"))
            question = (
                f"Replace your theme “{tid}” with this one?"
                if replace
                else f"Add “{r.get('name') or tid}” to your themes?"
            )
            if not self.confirm(question):
                self._picked(self.list.currentItem())
                return
            self.engine.call(
                "themes.install",
                {"id": tid, "text": text, "replace": replace},
                ok=lambda _r: self.reload(select=tid),
                err=self.say,
            )

        self.engine.call("themes.check", {"id": tid, "text": text}, ok=checked, err=self.say)

    def export_current(self, folder: Path | None = None) -> None:
        """Saves the selected theme's file as written, to Downloads, never overwriting."""
        item = self.list.currentItem()
        if item is None or not self.connected:
            return
        tid = item.data(Qt.ItemDataRole.UserRole)["id"]

        def got(r: Any) -> None:
            source = r.get("source") if isinstance(r, dict) else None
            if not isinstance(source, str):
                self.say("That theme can't be read, so it can't be exported.")
                return
            where = folder
            if where is None:
                downloads = QStandardPaths.writableLocation(
                    QStandardPaths.StandardLocation.DownloadLocation
                )
                where = Path(downloads) if downloads else Path.home()
            where.mkdir(parents=True, exist_ok=True)
            path = free_path(where, f"{tid}{EXTENSION}")
            path.write_text(source, encoding="utf-8")
            self.say(f"Saved to {path}")

        self.engine.call("themes.get", {"id": tid}, ok=got, err=self.say)

    def edit(self, copy: bool) -> None:
        """Opens the token editor on the selected theme: a copy, or the theme itself if it's
        one of the user's own."""
        from .theme_editor import ThemeEditor, draft_from

        item = self.list.currentItem()
        if item is None or not self.connected:
            return
        tid = item.data(Qt.ItemDataRole.UserRole)["id"]

        def got(r: Any) -> None:
            if not isinstance(r, dict) or not r.get("valid"):
                self.say("That theme can't be read, so it can't be edited.")
                return
            editor = ThemeEditor(self.themes, self.engine, draft_from(r, copy), not copy, self)
            self.editor = editor

            def closed(_result: int) -> None:
                self.editor = None
                if editor.saved_id:
                    self.reload(select=editor.saved_id)
                else:
                    self._picked(self.list.currentItem())

            editor.finished.connect(closed)
            editor.open()

        self.engine.call("themes.get", {"id": tid}, ok=got, err=self.say)

    def say(self, message: str) -> None:
        self.note.setText(str(message))

    # ---- closing ----

    def accept(self) -> None:
        if self._choice is not None:
            self.themes.keep(*self._choice)
        super().accept()

    def reject(self) -> None:
        self.themes.preview(*self._was)
        super().reject()
