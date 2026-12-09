"""URL docks: web pages (chat, alerts, the benchhud power graph) as dock panels.

Each one is a :class:`QDockWidget` holding a :class:`QWebEngineView`. Its id, URL and title
go in the per-profile layout beside the window's own state, so a profile's layout brings its
docks back. Popping one out and docking it back moves the same view, so the page doesn't
reload.

A Chromium page costs more than the Tauri desk's WebKit one, so a dock loads its page only
while it's showing, and drops it after it has been hidden for :attr:`UrlDock.unload_after_ms`.
A dock in a tab behind another one, or closed from the Docks menu, holds no page after that.
Once no dock holds a page, the shared web profile goes too.

Chromium can't be shut down and started again inside one process: once a page has loaded,
its zygotes (and, on Linux, its GPU thread in the booth) stay until the booth quits. So docks
wait for the engine's layout before loading anything, and a dock that the engine's layout
drops never starts Chromium at all.

A dock can also hold a plugin's page as a ``plugin://<id>/<path>`` URL (castwright/castwright
plugin API §11), so a layout keeps the plugin and not its port. The window resolves it against
the plugin's ``base_url`` from ``plugins.list`` each time it loads, and a dock whose plugin is
down says so instead of loading.

Mirrors the Tauri desk's ``urldock.ts`` and ``docks.ts``.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import string
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import Shiboken

_log = logging.getLogger(__name__)

#: How long a hidden dock keeps its page before dropping it.
UNLOAD_AFTER_MS = 60_000
#: The web profile every dock shares: cookies and sign-ins (a chat's, say) are kept on disk.
PROFILE_NAME = "castwright-docks"
#: A plugin page's scheme (castwright/castwright plugin API §11).
PLUGIN_SCHEME = "plugin"
#: A plugin id, as the engine takes it.
PLUGIN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
IDLE = "Loads when shown."


@dataclass(frozen=True)
class DockSpec:
    """What the layout keeps of a dock."""

    id: str
    url: str
    title: str

    def to_json(self) -> dict[str, str]:
        return {"id": self.id, "url": self.url, "title": self.title}


def plugin_of(url: str) -> str | None:
    """The plugin id of a ``plugin://<id>/…`` URL, or None for any other URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() != PLUGIN_SCHEME or not PLUGIN_ID.fullmatch(parts.netloc):
        return None
    return parts.netloc


def dock_url(text: str) -> str | None:
    """A dock's URL: http, https or ``plugin://<id>/…``, and a bare host gets ``https://``.
    None if it isn't one."""
    s = text.strip()
    if not s or any(c.isspace() for c in s):
        return None
    if plugin_of(s) is not None:
        return s
    if "://" not in s:
        s = "https://" + s
    try:
        parts = urlsplit(s)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    url = QUrl(s)
    return url.toString() if url.isValid() else None


def default_title(url: str) -> str:
    """A title for a dock whose user gave none: the page's host, or its plugin."""
    if (pid := plugin_of(url)) is not None:
        return pid
    try:
        return urlsplit(url).netloc or url
    except ValueError:
        return url


def shown_address(url: str) -> str:
    """What the booth shows of a dock's URL: its scheme and host, never a path or query that
    may hold a token. A plugin page shows as ``plugin://<id>``."""
    if (pid := plugin_of(url)) is not None:
        return f"{PLUGIN_SCHEME}://{pid}"
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return ""
    return f"{parts.scheme}://{host}{port}" if host else ""


def new_dock_id() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "url-" + "".join(secrets.choice(alphabet) for _ in range(8))


def _spec(raw: Any) -> DockSpec | None:
    if not isinstance(raw, dict):
        return None
    id_, url, title = raw.get("id"), raw.get("url"), raw.get("title")
    if not isinstance(id_, str) or not id_.startswith("url-") or not isinstance(url, str):
        return None
    url = dock_url(url)
    if url is None:
        return None
    return DockSpec(id_, url, title if isinstance(title, str) and title else default_title(url))


def encode_state(qt: str, docks: list[DockSpec]) -> str:
    """The window's layout: the bare Qt state when there are no URL docks (what booths before
    URL docks wrote and read), else JSON with the docks beside it."""
    if not docks:
        return qt
    return json.dumps({"qt": qt, "docks": [d.to_json() for d in docks]}, separators=(",", ":"))


def decode_state(state: str | None) -> tuple[str | None, list[DockSpec]]:
    """The Qt state and the URL docks in a saved layout."""
    if not state:
        return None, []
    if not state.startswith("{"):
        return state, []
    try:
        doc = json.loads(state)
    except ValueError:
        return None, []
    if not isinstance(doc, dict):
        return None, []
    qt = doc.get("qt")
    raw = doc.get("docks")
    docks: list[DockSpec] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        d = _spec(item)
        if d is not None and d.id not in seen:
            seen.add(d.id)
            docks.append(d)
    return (qt if isinstance(qt, str) and qt else None), docks


# ---- the web view ----

_profile = None
#: Pages made on :func:`web_profile` and not yet freed.
_live_pages = 0


def web_profile():
    """The profile the docks share, made on first use (so Chromium starts only then)."""
    global _profile
    if _profile is None:
        from PySide6.QtWebEngineCore import QWebEngineProfile

        _profile = QWebEngineProfile(PROFILE_NAME, QApplication.instance())
    return _profile


def has_web_profile() -> bool:
    return _profile is not None


def _page_gone(*_args) -> None:
    global _live_pages
    _live_pages = max(0, _live_pages - 1)


def release_web_profile() -> bool:
    """Frees the shared profile once no page uses it. Its cookies stay on disk, so the next
    page signs in as before. Returns whether it went."""
    global _profile
    if _profile is None or _live_pages:
        return False
    profile, _profile = _profile, None
    Shiboken.delete(profile)
    return True


def web_view(parent: QWidget, url: str) -> QWidget:
    """A QtWebEngine view showing ``url``. Imported here so Chromium loads only when used."""
    from PySide6.QtWebEngineCore import QWebEnginePage
    from PySide6.QtWebEngineWidgets import QWebEngineView

    global _live_pages
    view = QWebEngineView(parent)
    page = QWebEnginePage(web_profile(), view)
    _live_pages += 1
    page.destroyed.connect(_page_gone)
    page.setBackgroundColor(parent.palette().window().color())
    # A link that wants a window of its own opens in the system browser.
    page.newWindowRequested.connect(lambda req: QDesktopServices.openUrl(req.requestedUrl()))
    view.setPage(page)
    view.setUrl(QUrl(url))
    return view


#: Builds the widget that shows a dock's page.
ViewFactory = Callable[[QWidget, str], QWidget]
#: Turns a dock's URL into the one to load: (url, None), or (None, why it can't load now).
Resolver = Callable[[str], "tuple[str | None, str | None]"]


def no_engine(url: str) -> tuple[str | None, str | None]:
    """The resolver before a window gives one: web pages load, plugin pages wait."""
    if plugin_of(url) is not None:
        return None, "Connect to an engine to open this plugin's page."
    return url, None


class UrlDock(QDockWidget):
    """One URL dock. Loads its page while it's showing and drops it once it's been hidden a
    while."""

    remove_requested = Signal(str)

    def __init__(
        self,
        spec: DockSpec,
        parent: QWidget | None = None,
        view_factory: ViewFactory | None = None,
    ) -> None:
        super().__init__(spec.title, parent)
        self.spec = spec
        self.setObjectName(f"panel-{spec.id}")
        self.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
        )
        self._view_factory = view_factory or web_view
        self.unload_after_ms = UNLOAD_AFTER_MS
        self.view: QWidget | None = None
        #: Whether the dock is showing, as Qt last said. A dock in a tab behind another stays
        #: isVisible(), so this is the only way to know.
        self.showing = False
        #: How many times the page has been loaded into a new view.
        self.loads = 0
        #: Whether the dock may load its page now. :class:`UrlDocks` holds loads back until
        #: the engine's layout has been shown.
        self.can_load: Callable[[], bool] = lambda: True
        #: Turns the spec's URL into the one to load (see :data:`Resolver`).
        self.resolve: Resolver = no_engine
        #: The URL the current view loaded, after resolving.
        self.loaded_url: str | None = None

        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("urldock-bar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(6, 2, 2, 2)
        self.address = QLabel()
        self.address.setProperty("cwRole", "muted")
        self.address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.pop_button = QPushButton("Pop out")
        self.pop_button.clicked.connect(self.toggle_popped)
        remove = QPushButton("Remove")
        remove.setToolTip("Take this dock off the booth")
        remove.clicked.connect(lambda: self.remove_requested.emit(self.spec.id))
        row.addWidget(self.address, 1)
        row.addWidget(self.pop_button)
        row.addWidget(remove)
        self._stack_host = QWidget()
        self._stack = QStackedLayout(self._stack_host)
        self._idle = QLabel(IDLE)
        self._idle.setObjectName("urldock-idle")
        self._idle.setWordWrap(True)
        self._idle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._idle.setProperty("cwRole", "muted")
        self._stack.addWidget(self._idle)
        col.addWidget(bar)
        col.addWidget(self._stack_host, 1)
        body.setMinimumSize(160, 120)
        self.setWidget(body)
        self._show_address()

        # Wait for the event loop before loading, so the shows and hides of a layout being
        # restored don't start a page that ends up behind another tab.
        self._load_timer = QTimer(self)
        self._load_timer.setSingleShot(True)
        self._load_timer.timeout.connect(self._maybe_load)
        self._unload_timer = QTimer(self)
        self._unload_timer.setSingleShot(True)
        self._unload_timer.timeout.connect(self._maybe_unload)
        self.visibilityChanged.connect(self._visibility_changed)
        self.topLevelChanged.connect(self._popped_changed)

    def _show_address(self) -> None:
        # Only the site is shown: chat and alert pages keep their tokens in the path or query,
        # and the booth may be on screen in a stream.
        shown = shown_address(self.spec.url)
        self.address.setText(shown)
        self.address.setToolTip(shown)

    # ---- loading ----

    @property
    def loaded(self) -> bool:
        return self.view is not None

    def _visibility_changed(self, visible: bool) -> None:
        self.showing = visible
        if visible:
            self._unload_timer.stop()
            self._load_timer.start(0)
        else:
            self._load_timer.stop()
            if self.view is not None:
                self._unload_timer.start(self.unload_after_ms)

    def _maybe_load(self) -> None:
        if self.showing and self.can_load():
            self.load()

    def _maybe_unload(self) -> None:
        # Still hidden, and not only because the booth is minimised.
        if not self.showing and not self.window().isMinimized():
            self.unload()

    @property
    def is_plugin(self) -> bool:
        return plugin_of(self.spec.url) is not None

    def load(self) -> None:
        if self.view is not None:
            return
        url, why = self.resolve(self.spec.url)
        if url is None:
            self._idle.setText(why or "This page can't load now.")
            return
        self._idle.setText(IDLE)
        try:
            view = self._view_factory(self._stack_host, url)
        except Exception as err:  # a broken QtWebEngine (a missing system library on Linux)
            _log.warning("dock %s couldn't load: %s", self.spec.id, err)
            self._idle.setText(f"This dock needs Qt WebEngine, which didn't load: {err}")
            return
        self.view = view
        self.loaded_url = url
        self.loads += 1
        self._stack.addWidget(view)
        self._stack.setCurrentWidget(view)

    def unload(self) -> None:
        self._unload_timer.stop()
        view, self.view = self.view, None
        self.loaded_url = None
        if view is None:
            return
        self._stack.removeWidget(view)
        self._stack.setCurrentWidget(self._idle)
        # Now, not later: the shared web profile mustn't outlive a page, and the booth may be
        # quitting.
        view.setParent(None)
        Shiboken.delete(view)
        # The last page gone: the profile too.
        release_web_profile()

    def set_spec(self, spec: DockSpec) -> None:
        """Takes a new title or URL from a layout; a new URL loads it."""
        old, self.spec = self.spec, spec
        if spec.title != old.title:
            self.setWindowTitle(spec.title)
        if spec.url != old.url:
            self._show_address()
            if self.view is not None:
                url, why = self.resolve(spec.url)
                if url is None:
                    self.unload()
                    self._idle.setText(why or "This page can't load now.")
                else:
                    self.loaded_url = url
                    self.view.setUrl(QUrl(url))

    def recheck(self) -> None:
        """A plugin page after its plugin changed: dropped if the plugin went down or moved,
        loaded if it came back while the dock is showing."""
        if not self.is_plugin:
            return
        url, why = self.resolve(self.spec.url)
        if self.view is not None and url != self.loaded_url:
            self.unload()
        if url is None:
            self._idle.setText(why or "This page can't load now.")
        else:
            self._idle.setText(IDLE)
            self._maybe_load()

    # ---- pop-out ----

    def toggle_popped(self) -> None:
        self.setFloating(not self.isFloating())

    def _popped_changed(self, floating: bool) -> None:
        self.pop_button.setText("Dock back" if floating else "Pop out")

    def closeEvent(self, event: QCloseEvent) -> None:
        # Closing a popped-out dock's window docks it back, like the Tauri desk's pop-outs.
        if self.isFloating():
            event.ignore()
            self.setFloating(False)
            return
        super().closeEvent(event)


class AddDockDialog(QDialog):
    """Asks for a dock's title and URL."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add a URL dock")
        self.result_spec: DockSpec | None = None
        col = QVBoxLayout(self)
        help_ = QLabel(
            "A web page in a panel of its own. It keeps running when you move it, pop it out "
            "or dock it back, and it's saved with this profile's layout."
        )
        help_.setWordWrap(True)
        self.title = QLineEdit()
        self.title.setPlaceholderText("Title, like Chat (the page's host if left empty)")
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://… (a chat, an alerts page, the benchhud controls)")
        self.problem = QLabel("That isn't a web address (http, https or plugin://).")
        self.problem.setProperty("cwRole", "danger")
        self.problem.hide()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Add dock")
        buttons.accepted.connect(self._add)
        buttons.rejected.connect(self.reject)
        for w in (help_, self.title, self.url, self.problem, buttons):
            col.addWidget(w)
        self.url.setFocus()

    def _add(self) -> None:
        u = dock_url(self.url.text())
        if u is None:
            self.problem.show()
            return
        self.result_spec = DockSpec(new_dock_id(), u, self.title.text().strip() or default_title(u))
        self.accept()


class UrlDocks(QObject):
    """A window's URL docks: made, placed, listed in its Docks menu, and kept in step with
    layouts."""

    #: A dock was added or removed.
    changed = Signal()

    def __init__(
        self,
        window: QMainWindow,
        view_factory: ViewFactory | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent or window)
        self._window = window
        self._view_factory = view_factory
        self.docks: dict[str, UrlDock] = {}
        self._menu: QMenu | None = None
        self._anchor: QAction | None = None
        #: Called on each new dock, for the window to follow its moves.
        self.on_new_dock: Callable[[UrlDock], None] | None = None
        #: While held, docks don't load their pages (see :meth:`hold`).
        self.held = False
        #: Resolves ``plugin://`` URLs; the window sets it to follow its engine.
        self.resolve: Resolver = no_engine

    def specs(self) -> list[DockSpec]:
        return [d.spec for d in self.docks.values()]

    # ---- the menu ----

    def attach_menu(self, menu: QMenu) -> None:
        """Adds "Add dock…" to ``menu``, then each dock's show/hide toggle as it comes."""
        add = QAction("&Add dock…", menu)
        add.triggered.connect(self.ask_add)
        menu.addAction(add)
        self._menu = menu
        self._anchor = menu.addSeparator()
        for d in self.docks.values():
            menu.insertAction(self._anchor, d.toggleViewAction())

    def ask_add(self) -> DockSpec | None:
        dialog = AddDockDialog(self._window)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.result_spec is None:
            return None
        self.add(dialog.result_spec)
        return dialog.result_spec

    # ---- docks ----

    def add(self, spec: DockSpec) -> UrlDock:
        """A new dock, in a column of its own on the right, the way the Tauri desk adds them."""
        d = self._make(spec)
        self.place(d)
        d.show()
        self.changed.emit()
        return d

    def place(self, dock: UrlDock) -> None:
        dock.setFloating(False)
        self._window.addDockWidget(
            Qt.DockWidgetArea.RightDockWidgetArea, dock, Qt.Orientation.Horizontal
        )

    def hold(self) -> None:
        """No dock loads its page until :meth:`release`. For startup: the layout this booth
        kept locally shows first, and the engine's may drop its docks, so loading one would
        start Chromium for nothing."""
        self.held = True

    def release(self) -> None:
        """Lets docks load again, and loads the ones showing."""
        if not self.held:
            return
        self.held = False
        for d in self.docks.values():
            d._maybe_load()

    def _make(self, spec: DockSpec) -> UrlDock:
        d = UrlDock(spec, self._window, self._view_factory)
        d.can_load = lambda: not self.held
        d.resolve = lambda url: self.resolve(url)
        d.remove_requested.connect(self.remove)
        self.docks[spec.id] = d
        if self._menu is not None and self._anchor is not None:
            self._menu.insertAction(self._anchor, d.toggleViewAction())
        if self.on_new_dock is not None:
            self.on_new_dock(d)
        return d

    def remove(self, id_: str) -> None:
        d = self.docks.pop(id_, None)
        if d is None:
            return
        self._drop(d)
        self.changed.emit()

    def _drop(self, d: UrlDock) -> None:
        d.unload()
        if self._menu is not None:
            self._menu.removeAction(d.toggleViewAction())
        self._window.removeDockWidget(d)
        # Still the window's child, so Qt owns it: freed later, as the Remove button that
        # asked for this may still be on the stack.
        d.hide()
        d.deleteLater()

    def keep(self, specs: list[DockSpec]) -> list[UrlDock]:
        """Makes the docks match a layout's: new ones made (and placed on the right, for the
        window's state to move), gone ones closed, the rest kept running. Returns the new
        ones."""
        wanted = {s.id: s for s in specs}
        for id_ in [i for i in self.docks if i not in wanted]:
            self._drop(self.docks.pop(id_))
        made = []
        for s in specs:
            d = self.docks.get(s.id)
            if d is None:
                d = self._make(s)
                self.place(d)
                made.append(d)
            else:
                d.set_spec(s)
        return made

    def plugins_changed(self) -> None:
        """The engine's plugins changed: plugin docks drop or load their pages to match."""
        for d in self.docks.values():
            d.recheck()

    def unload_all(self) -> None:
        for d in self.docks.values():
            d.unload()
        release_web_profile()
