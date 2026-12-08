"""Picking, importing and exporting themes (castwright/booth#7), and the one worn on stream
(castwright/booth#39).

The kept theme is remembered in the booth's settings as the engine's stylesheet for it, so
the booth opens themed before it connects. While connected, the list comes from the engine
(`themes.list`), and every theme brought in goes through the engine's checker
(`themes.check`) before it's previewed or installed (`themes.install`).

The booth's own theme and the active theme are separate: the booth keeps its own look, and
`themes.use` sets the theme overlays wear on stream for every client (`themes.active`).

A theme can come as a `.cwtheme` package, a zip that carries its own fonts and images
(castwright/booth#71). It goes to the engine as base64 `package`, and comes back out as one
when the theme has any `assets`. Qt can't follow the `@font-face` rules in the engine's
stylesheet, so the booth fetches each font itself and keeps the bytes with the kept stylesheet,
so it opens in the theme's font before it connects.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import re
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from PySide6.QtCore import QObject, QSettings, QStandardPaths, Qt, QUrl, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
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

from .theme import BUILTINS, QtTheme, font_faces, load_font

EXTENSION = ".cwtheme.toml"
#: A theme packaged with its fonts and images: a zip.
PACKAGE = ".cwtheme"
#: The biggest theme file the engine reads (castwright_core::theme::MAX_FILE).
MAX_FILE = 64 * 1024
#: The engine's package limits (castwright_core::theme_pack): the package, each file in it,
#: and how many files.
MAX_PACKAGE = 6 * 1024 * 1024
MAX_ENTRY = 2 * 1024 * 1024
MAX_ENTRIES = 64
ZIP_MAGIC = b"PK\x03\x04"

#: What the picker takes, worded for the dialog.
LIMITS = (
    "Add a .cwtheme.toml file (64 KiB at most), or a .cwtheme package that brings its own "
    "fonts and images: 2 MiB a file, 6 MiB in all, 64 files at most. Fonts can be woff2, "
    "woff, ttf or otf; images png, jpeg, gif or webp. No SVG."
)

#: Where the engine serves a package's fonts (open, no token).
FONT_URL = re.compile(r"^/themes/[a-z0-9-]+/fonts/[a-z0-9._-]+$")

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
    s = re.sub(r"\.cwtheme$", "", s, flags=re.I)
    s = re.sub(r"\.toml$", "", s, flags=re.I)
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40].rstrip("-")


def free_path(folder: Path, name: str) -> Path:
    """`folder/name`, or `name-2`, `name-3`… if it's taken: an export never overwrites."""
    ext = EXTENSION if name.endswith(EXTENSION) else PACKAGE
    stem = name.removesuffix(ext)
    path = folder / name
    n = 2
    while path.exists():
        path = folder / f"{stem}-{n}{ext}"
        n += 1
    return path


def size_words(n: int) -> str:
    return f"{n // (1024 * 1024)} MiB" if n >= 1024 * 1024 else f"{n // 1024} KiB"


def package_fonts(data: bytes) -> dict[str, bytes]:
    """A `.cwtheme` package's fonts, `fonts/<file>` → bytes, so a package can be previewed in
    its own font before the engine serves it. Only after the engine has passed the package;
    still, nothing over the engine's limits is read."""
    out: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist()[:MAX_ENTRIES]:
                parts = info.filename.split("/")
                if parts[0] == "__MACOSX" or info.is_dir():
                    continue
                if len(parts) == 3:  # one wrapping folder, as zipping a folder makes
                    parts = parts[1:]
                if len(parts) != 2 or parts[0] != "fonts" or info.file_size > MAX_ENTRY:
                    continue
                with z.open(info) as f:
                    font = f.read(MAX_ENTRY + 1)
                if len(font) <= MAX_ENTRY:
                    out[f"fonts/{parts[1]}"] = font
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, ValueError):
        return {}
    return out


class BoothThemes(QObject):
    """The theme this booth keeps, applied to the whole app."""

    changed = Signal(str)

    def __init__(self, app: QApplication, settings: QSettings, parent: QObject | None = None):
        super().__init__(parent)
        self.app = app
        self.settings = settings
        #: The engine fonts are fetched from, once known.
        self.engine: Any | None = None
        #: Theme fonts' bytes, by the path the engine serves them at, starting with the kept
        #: theme's from the settings.
        self.fonts: dict[str, bytes] = self._stored_fonts()
        self._showing = 0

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

    # ---- fonts ----

    def _stored_fonts(self) -> dict[str, bytes]:
        raw = self.settings.value("theme/fonts")
        try:
            stored = json.loads(raw) if isinstance(raw, str) and raw else {}
        except ValueError:
            return {}
        out = {}
        if isinstance(stored, dict):
            for url, b64 in stored.items():
                with contextlib.suppress(TypeError, ValueError):
                    out[url] = base64.b64decode(b64, validate=True)
        return out

    def _store_fonts(self, stylesheet: str | None) -> None:
        """Keeps the bytes of the fonts `stylesheet` uses with it in the settings."""
        kept = {
            url: base64.b64encode(self.fonts[url]).decode("ascii")
            for _family, url in font_faces(stylesheet or "")
            if url in self.fonts
        }
        self.settings.setValue("theme/fonts", json.dumps(kept) if kept else "")

    def load_fonts(self, stylesheet: str | None) -> list[str]:
        """Loads the fonts `stylesheet` names that the booth has; the families it couldn't."""
        failed = []
        for family, url in font_faces(stylesheet or ""):
            data = self.fonts.get(url)
            if (data is None or not load_font(family, data)) and family not in failed:
                failed.append(family)
        return failed

    def ensure_fonts(
        self,
        stylesheet: str | None,
        then: Callable[[list[str]], None],
        fresh: bool = False,
    ) -> None:
        """Fetches the fonts `stylesheet` names from the engine (all of them if `fresh`, else
        those the booth hasn't got), loads them, then calls `then` with the families that
        couldn't be loaded."""
        engine = self.engine
        need = list(
            dict.fromkeys(
                url
                for _family, url in font_faces(stylesheet or "")
                if (fresh or url not in self.fonts) and FONT_URL.match(url)
            )
        )
        if not need or engine is None or not getattr(engine, "is_open", False):
            then(self.load_fonts(stylesheet))
            return
        left = [len(need)]

        def one_done() -> None:
            left[0] -= 1
            if left[0] == 0:
                then(self.load_fonts(stylesheet))

        for url in need:

            def got(data: bytes, url: str = url) -> None:
                self.fonts[url] = data
                one_done()

            engine.get_bytes(url, got, lambda _e: one_done(), token=False, limit=MAX_ENTRY)

    # ---- the theme ----

    def apply_kept(self) -> None:
        """Applies the kept theme, from the settings alone (no engine needed)."""
        css = self.kept_stylesheet()
        self.load_fonts(css)
        self.theme_for(self.kept_id, css).apply(self.app)

    def preview(
        self,
        theme_id_: str,
        stylesheet: str | None,
        then: Callable[[list[str]], None] | None = None,
    ) -> None:
        """Shows a theme, once its fonts are in. `then` hears the font families that
        couldn't be loaded."""
        self._showing += 1
        showing = self._showing

        def show(failed: list[str]) -> None:
            if showing != self._showing:
                return  # another theme was picked while the fonts came
            self.theme_for(theme_id_, stylesheet).apply(self.app)
            if then is not None:
                then(failed)

        self.ensure_fonts(stylesheet, show)

    def keep(self, theme_id_: str, stylesheet: str | None) -> None:
        self.settings.setValue("theme/id", theme_id_)
        self.settings.setValue("theme/stylesheet", stylesheet or "")
        self._store_fonts(stylesheet)
        self.apply_kept()
        self.changed.emit(theme_id_)

        def fonts_in(_failed: list[str]) -> None:
            if self.kept_stylesheet() == (stylesheet or None):
                self._store_fonts(stylesheet)

        self.ensure_fonts(stylesheet, fonts_in)

    def refresh(self, engine: Any) -> None:
        """On connecting, or when the engine's themes change: pick up the kept theme's latest
        version, fonts included. A theme the engine no longer has, or that's now broken, stays
        as it was."""
        self.engine = engine

        def got(r: Any) -> None:
            css = r.get("stylesheet") if isinstance(r, dict) and r.get("valid") else None
            if not isinstance(css, str):
                return
            before = self.settings.value("theme/fonts")

            def fetched(_failed: list[str]) -> None:
                if css != self.kept_stylesheet():
                    self.keep(self.kept_id, css)
                    return
                self._store_fonts(css)
                if self.settings.value("theme/fonts") != before:
                    self.apply_kept()

            self.ensure_fonts(css, fetched, fresh=True)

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
        if engine is not None:
            themes.engine = engine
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
        self.limits = QLabel(LIMITS)
        self.limits.setProperty("cwRole", "muted")
        self.limits.setWordWrap(True)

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
        col.addWidget(self.limits)
        col.addLayout(tools)
        col.addLayout(actions)
        self.resize(460, 420)

        for b in (self.import_file, self.import_url):
            b.setToolTip(LIMITS)
        self.setAcceptDrops(True)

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
            self.themes.preview(tid, css, self.say_fonts)
            if isinstance(r, dict) and (r.get("css") or "").strip():
                self.add_note("Its extra CSS is for web pages; the booth ignores it.")

        self.engine.call("themes.get", {"id": tid}, ok=got, err=self.say)

    # ---- in and out ----

    def _import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import a theme",
            str(Path.home()),
            "Castwright themes (*.cwtheme *.cwtheme.toml *.toml)",
        )
        if path:
            self.import_path(Path(path))

    def import_path(self, p: Path) -> None:
        """A `.cwtheme.toml` or `.cwtheme` from disk."""
        package = p.name.lower().endswith(PACKAGE)
        limit = MAX_PACKAGE if package else MAX_FILE
        if p.stat().st_size > limit:
            self.say(self.too_big(p.name, package))
            return
        self.bring_in_bytes(theme_id(p.name), p.read_bytes(), p.name)

    def bring_in_bytes(self, tid: str, data: bytes, name: str = "That") -> None:
        """A theme as it came: a package if it's a zip, else the theme file's text."""
        package = data.startswith(ZIP_MAGIC)
        if len(data) > (MAX_PACKAGE if package else MAX_FILE):
            self.say(self.too_big(name, package))
        elif package:
            self.bring_in(tid, package=data)
        else:
            self.bring_in(tid, data.decode("utf-8", errors="replace"))

    @staticmethod
    def too_big(name: str, package: bool) -> str:
        if package:
            return f"{name} is bigger than {size_words(MAX_PACKAGE)}, too big for a theme package."
        return f"{name} is bigger than {size_words(MAX_FILE)}, too big for a theme."

    def _import_url(self) -> None:
        url, ok = QInputDialog.getText(
            self, "Import a theme", "Theme URL (http or https), a .cwtheme.toml or .cwtheme:"
        )
        if ok and url.strip():
            self.import_from(url.strip())

    def import_from(self, url: str) -> None:
        name = QUrl(url).fileName() or "That"
        self.fetch(url, lambda data: self.bring_in_bytes(theme_id(url), data, name))

    def fetch(self, url: str, done: Callable[[bytes], None]) -> None:
        """Downloads a theme: http(s) only, and no more than a theme package can be."""
        u = QUrl(url)
        if u.scheme() not in ("http", "https") or not u.host():
            self.say("That isn't a web address.")
            return
        reply = self._net.get(QNetworkRequest(u))
        too_big = [False]

        def progress(received: int, _total: int) -> None:
            if received > MAX_PACKAGE and not too_big[0]:
                too_big[0] = True
                reply.abort()

        def finished() -> None:
            data = bytes(reply.readAll().data())
            failed = reply.error() != QNetworkReply.NetworkError.NoError
            why = reply.errorString()
            reply.deleteLater()
            if too_big[0] or len(data) > MAX_PACKAGE:
                self.say(self.too_big("That", True))
            elif failed:
                self.say(f"Couldn't download it: {why}")
            else:
                done(data)

        reply.downloadProgress.connect(progress)
        reply.finished.connect(finished)

    # ---- dropping a theme on the dialog ----

    @staticmethod
    def _droppable(url: QUrl) -> bool:
        if url.isLocalFile():
            return url.fileName().lower().endswith((PACKAGE, ".toml"))
        return url.scheme() in ("http", "https")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if self.connected and urls and self._droppable(urls[0]):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: Any) -> None:
        event.acceptProposedAction() if self.connected else event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if not self.connected or not urls or not self._droppable(urls[0]):
            event.ignore()
            return
        event.acceptProposedAction()
        self.drop_url(urls[0])

    def drop_url(self, url: QUrl) -> None:
        """A dropped file is imported; a dropped web address is fetched."""
        if url.isLocalFile():
            self.import_path(Path(url.toLocalFile()))
        else:
            self.import_from(url.toString())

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

    def bring_in(self, tid: str, text: str | None = None, package: bytes | None = None) -> None:
        """Checks a theme (its file's text, or a `.cwtheme` package) on the engine, previews
        it, and installs it if it's wanted."""
        if not tid:
            self.say("That name doesn't make a theme id.")
            return
        sent: dict[str, Any] = {"id": tid}
        if package is not None:
            sent["package"] = base64.b64encode(package).decode("ascii")
        else:
            sent["text"] = text or ""

        def checked(r: Any) -> None:
            if not isinstance(r, dict) or not r.get("ok"):
                self.refuse((r or {}).get("problems") or ["the engine refused it"])
                return
            # The engine won't serve a package's fonts until it's installed, so the preview
            # wears them straight from the package, at the paths the stylesheet names.
            was: dict[str, bytes | None] = {}
            if package is not None:
                for path, font in package_fonts(package).items():
                    url = f"/themes/{tid}/{path}"
                    was[url] = self.themes.fonts.get(url)
                    self.themes.fonts[url] = font
            self.themes.preview(tid, r.get("stylesheet"), self.say_fonts)
            replace = bool(r.get("exists"))
            question = (
                f"Replace your theme “{tid}” with this one?"
                if replace
                else f"Add “{r.get('name') or tid}” to your themes?"
            )
            if not self.confirm(question):
                for url, old in was.items():
                    if old is None:
                        self.themes.fonts.pop(url, None)
                    else:
                        self.themes.fonts[url] = old
                self._picked(self.list.currentItem())
                return
            self.engine.call(
                "themes.install",
                {**sent, "replace": replace},
                ok=lambda _r: self.reload(select=tid),
                err=self.say,
            )

        self.engine.call("themes.check", sent, ok=checked, err=self.say)

    def export_current(self, folder: Path | None = None) -> None:
        """Saves the selected theme's file as written, to Downloads, never overwriting: as a
        `.cwtheme` package when it carries fonts or images."""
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
            if r.get("assets"):

                def save(data: bytes) -> None:
                    path = free_path(where, f"{tid}{PACKAGE}")
                    path.write_bytes(data)
                    self.say(f"Saved to {path}")

                self.engine.get_bytes(
                    f"/themes/{quote(tid, safe='')}{PACKAGE}",
                    save,
                    lambda e: self.say(f"Couldn't export it: {e}"),
                    limit=MAX_PACKAGE,
                )
                return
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

    def add_note(self, message: str) -> None:
        note = self.note.text()
        self.say(f"{note}\n{message}" if note else message)

    def say_fonts(self, failed: list[str]) -> None:
        """Says which of a theme's own fonts the booth couldn't load."""
        if failed:
            names = ", ".join(f"“{f}”" for f in failed)
            self.add_note(
                f"The booth couldn't load the theme's font {names}, so it uses the next one "
                "in the theme's list."
            )

    # ---- closing ----

    def accept(self) -> None:
        if self._choice is not None:
            self.themes.keep(*self._choice)
        super().accept()

    def reject(self) -> None:
        self.themes.preview(*self._was)
        super().reject()
