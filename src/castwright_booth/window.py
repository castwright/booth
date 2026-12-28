"""The booth's main window: the top bar, and the panels as docks.

Every panel is a :class:`QDockWidget`, so it can be tabbed with others, split beside them,
popped out into a window of its own, and docked back (double-click its title, or drag it).
The arrangement is saved to the engine per profile by :class:`~.layouts.LayoutSync`.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QEvent, QObject, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QDockWidget,
    QLabel,
    QMainWindow,
    QMenuBar,
    QMessageBox,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .connect_dialog import ConnectDialog
from .connection import Connection, ConnectionStore, SavedConnectionError
from .editor import SceneEditor
from .engine import Engine
from .layouts import LAYOUT_VERSION, LayoutSync
from .local_engine import this_machines_engine
from .panels import PanelWidget, TotalsPanel, make_panel
from .panels.radio import has_radios
from .panels.uploads import has_uploads
from .plugins import PluginManager, plugin_dock_id, plugin_docks, resolve_plugin_url
from .preview import PreviewPanel
from .themes_ui import BoothThemes, ThemeDialog
from .topbar import TopBar
from .urldocks import DockSpec, UrlDock, UrlDocks, decode_state, encode_state

Area = Qt.DockWidgetArea

#: How long URL docks wait for the engine's layout before loading anyway (an engine that
#: never answers shouldn't keep a chat dock blank).
DOCK_HOLD_MS = 10_000
#: Set while the booth itself has the Radio dock hidden (an engine with no radios), so it
#: comes back when an engine with radios connects, and a Radio dock the user closed doesn't.
RADIO_HIDDEN = "docks/radio-hidden-by-booth"
#: The same for the Uploads dock: an engine that can't upload, or has nothing to upload to.
UPLOADS_HIDDEN = "docks/uploads-hidden-by-booth"


@dataclass(frozen=True)
class Panel:
    id: str
    title: str
    #: Where the real panel is being built, for the placeholder.
    issue: str


#: The built-in panels, with the Tauri desk's ids so the two apps name them the same.
PANELS = (
    Panel("preview", "Program", "castwright/booth#3"),
    Panel("editor", "Scene editor", "castwright/booth#6"),
    Panel("scenes", "Scenes", "castwright/booth#4"),
    Panel("mixer", "Mixer", "castwright/booth#4"),
    Panel("destinations", "Destinations", "castwright/booth#4"),
    Panel("sources", "Sources", "castwright/booth#4"),
    Panel("stats", "Stats", "castwright/booth#4"),
    Panel("hitlist", "Hit list", "castwright/booth#26"),
    Panel("totals", "Stream totals", "castwright/booth#27"),
    Panel("credits", "Credits", "castwright/booth#46"),
    Panel("polls", "Polls", "castwright/booth#94"),
    Panel("predictions", "Predictions", "castwright/castwright#686"),
    Panel("treats", "Treats", "castwright/booth#93"),
    Panel("accounts", "Accounts", "castwright/booth#43"),
    Panel("chat", "Chat", "castwright/booth#29"),
    Panel("radio", "Radio", "castwright/castwright#857"),
    Panel("uploads", "Uploads", "castwright/castwright#858"),
)


class SettingsStore:
    """The local copy of each layout, in the booth's settings."""

    def __init__(self, settings: QSettings) -> None:
        self._s = settings

    def get(self, key: str) -> str | None:
        v = self._s.value(f"layouts/{key.replace('/', '|')}")
        return v if isinstance(v, str) and v else None

    def set(self, key: str, value: str) -> None:
        self._s.setValue(f"layouts/{key.replace('/', '|')}", value)


def _tidy_dock_tabs(bar: QTabBar) -> None:
    """Dock tabs say their whole name, and scroll past the column's width. Ten panels tabbed
    into one column on the bench's small display squeezed theirs to "Ch…" and "Sou…"."""
    bar.setElideMode(Qt.TextElideMode.ElideNone)
    bar.setUsesScrollButtons(True)
    bar.setExpanding(False)


class MainWindow(QMainWindow):
    def __init__(
        self,
        store: ConnectionStore | None = None,
        settings: QSettings | None = None,
        themes: BoothThemes | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Castwright")
        self.setObjectName("castwright-desk")
        self.store = store
        self.settings = settings or QSettings()
        self.local = SettingsStore(self.settings)
        self.themes = themes
        self.engine: Engine | None = None
        # While the window shows or hides a dock itself: that isn't the user moving things.
        self._quiet = False
        # Booth → Plugins… and API tokens… (booth#30, booth#72), made the first time it's
        # asked for.
        self.plugin_manager: PluginManager | None = None
        self.sync: LayoutSync | None = None
        self.editor = SceneEditor()
        self.preview = PreviewPanel()

        self.setDockOptions(
            QMainWindow.DockOption.AllowTabbedDocks
            | QMainWindow.DockOption.AllowNestedDocks
            | QMainWindow.DockOption.AnimatedDocks
            | QMainWindow.DockOption.GroupedDragging
        )
        self.setTabPosition(Qt.DockWidgetArea.AllDockWidgetAreas, QTabWidget.TabPosition.North)
        # No central widget: every panel is a dock, the way the Tauri desk's are.
        self.docks: dict[str, QDockWidget] = {}
        self.panels: dict[str, PanelWidget] = {}
        for p in PANELS:
            self.docks[p.id] = self._make_dock(p)
        # Web pages as docks (booth#5): made and dropped as layouts and the user ask.
        self.url_docks = UrlDocks(self)
        self.url_docks.on_new_dock = self._follow_dock
        self.url_docks.changed.connect(self._layout_changed)
        self.url_docks.resolve = self._resolve_url
        self._dock_hold = QTimer(self)
        self._dock_hold.setSingleShot(True)
        self._dock_hold.timeout.connect(self._release_docks)

        self.topbar = TopBar()
        self.topbar.connection_wanted.connect(self._connection_wanted)
        self.menu = self._make_menu()
        head = QWidget()
        col = QVBoxLayout(head)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self.menu)
        col.addWidget(self.topbar)
        self.setMenuWidget(head)

        self.resize(1280, 800)
        self.default_layout()
        self._default_state = self.save_state()
        geometry = self.settings.value("window/geometry")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        self.installEventFilter(self)
        for bar in self.findChildren(QTabBar):
            if bar.parent() is self:
                _tidy_dock_tabs(bar)

    # ---- docks ----

    def _make_dock(self, p: Panel) -> QDockWidget:
        dock = QDockWidget(p.title, self)
        dock.setObjectName(f"panel-{p.id}")
        dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
        )
        body = make_panel(p.id, self.settings)
        if p.id == "editor":
            dock.setWidget(self.editor)
        elif p.id == "preview":
            dock.setWidget(self.preview)
        elif body is not None:
            self.panels[p.id] = body
            dock.setWidget(body)
            if p.id == "chat":
                # Its "no provider" notice opens the plugin manager there (booth#30).
                body.open_plugins = lambda: self.show_plugins("providers")
            if isinstance(body, TotalsPanel):
                # A goal's Overlay… opens the scene editor's picker on its bar (booth#27).
                body.goals.open_overlay = self.show_goal_overlay
        else:
            dock.setWidget(self._placeholder(p))
        self._follow_dock(dock)
        return dock

    def show_goal_overlay(self, goal_id: str) -> None:
        """The Overlay picker on the goal bar page for ``goal_id``. Add puts it in the scene
        open in the editor; with none open, Copy URL still works."""
        self.editor.show_overlay(select=("goal", {"id": goal_id}))

    def _follow_dock(self, dock: QDockWidget) -> None:
        """Saves the layout when ``dock`` moves."""
        dock.dockLocationChanged.connect(self._layout_changed)
        dock.topLevelChanged.connect(self._layout_changed)
        dock.visibilityChanged.connect(self._layout_changed)
        dock.installEventFilter(self)

    @staticmethod
    def _placeholder(p: Panel) -> QLabel:
        body = QLabel(f"{p.title}\n\nPlaceholder: the real panel is {p.issue}.")
        body.setObjectName(f"placeholder-{p.id}")
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setWordWrap(True)
        body.setMinimumSize(120, 80)
        return body

    def default_layout(self) -> None:
        """Program (with the scene editor in a tab behind it) gets the whole left column;
        scenes, the mixer and health stack down the right. Sized for the bench's small
        display (1280x800), where the editor needs the column's full height (booth#24)."""
        d = self.docks
        for dock in d.values():
            self.removeDockWidget(dock)
        for dock in d.values():
            dock.setFloating(False)
        self.addDockWidget(Area.LeftDockWidgetArea, d["preview"])
        self.addDockWidget(Area.RightDockWidgetArea, d["scenes"])
        self.splitDockWidget(d["scenes"], d["mixer"], Qt.Orientation.Vertical)
        self.splitDockWidget(d["mixer"], d["destinations"], Qt.Orientation.Vertical)
        self.tabifyDockWidget(d["preview"], d["editor"])
        self.tabifyDockWidget(d["destinations"], d["sources"])
        self.tabifyDockWidget(d["destinations"], d["stats"])
        self.tabifyDockWidget(d["destinations"], d["hitlist"])
        self.tabifyDockWidget(d["destinations"], d["totals"])
        self.tabifyDockWidget(d["destinations"], d["credits"])
        self.tabifyDockWidget(d["destinations"], d["polls"])
        self.tabifyDockWidget(d["destinations"], d["predictions"])
        self.tabifyDockWidget(d["destinations"], d["treats"])
        self.tabifyDockWidget(d["destinations"], d["accounts"])
        self.tabifyDockWidget(d["destinations"], d["chat"])
        self.tabifyDockWidget(d["destinations"], d["radio"])
        self.tabifyDockWidget(d["destinations"], d["uploads"])
        for dock in d.values():
            dock.show()
        d["preview"].raise_()
        d["destinations"].raise_()
        for u in self.url_docks.docks.values():
            self.removeDockWidget(u)
            self.url_docks.place(u)
            u.show()
        w, h = max(self.width(), 800), max(self.height(), 500)
        self.resizeDocks(
            [d["preview"], d["scenes"]], [int(w * 0.62), int(w * 0.38)], Qt.Orientation.Horizontal
        )
        self.resizeDocks(
            [d["scenes"], d["mixer"], d["destinations"]],
            [int(h * 0.28), int(h * 0.36), int(h * 0.36)],
            Qt.Orientation.Vertical,
        )
        self.fit_engine_docks()

    def fit_engine_docks(self) -> None:
        """The docks that come and go with what the engine has: Radio and Uploads."""
        self.fit_radio_dock()
        self.fit_uploads_dock()

    def fit_radio_dock(self) -> None:
        """Hides the Radio dock, and its Docks menu entry, for an engine with no radio outputs
        (or one from before them). It comes back for one that has some, if this did the
        hiding. Until the engine has answered, it stays as it is."""
        has = has_radios(self.engine.state) if self.engine is not None else None
        self._fit_dock("radio", has, RADIO_HIDDEN)

    def fit_uploads_dock(self) -> None:
        """The same for the Uploads dock: hidden for an engine that can't upload, or one with
        no ``[[upload]]`` destinations and no jobs."""
        has = has_uploads(self.engine.state) if self.engine is not None else None
        self._fit_dock("uploads", has, UPLOADS_HIDDEN)

    def _fit_dock(self, dock_id: str, has: bool | None, hidden_key: str) -> None:
        if has is None:
            return
        dock = self.docks[dock_id]
        dock.toggleViewAction().setVisible(has)
        self._quiet = True
        try:
            if not has and not dock.isHidden():
                dock.hide()
                self.settings.setValue(hidden_key, True)
            elif has and self.settings.value(hidden_key, False, type=bool):
                self.settings.remove(hidden_key)
                dock.show()
        finally:
            self._quiet = False

    # The Dock side of LayoutSync.

    def save_state(self) -> str:
        qt = bytes(self.saveState(LAYOUT_VERSION).toBase64().data()).decode("ascii")
        return encode_state(qt, self.url_docks.specs())

    def restore_state(self, state: str | None) -> None:
        # The layout's URL docks first, so the Qt state has them to place. Ones that stay
        # keep their page.
        state, specs = decode_state(state)
        for d in self.url_docks.keep(specs):
            d.show()
        if state:
            try:
                raw = QByteArray.fromBase64(state.encode("ascii"))
            except UnicodeEncodeError:
                raw = QByteArray()
            if not raw.isEmpty() and self.restoreState(raw, LAYOUT_VERSION):
                self.fit_engine_docks()
                return
        self.default_layout()

    def _layout_changed(self, *_args) -> None:
        if self.sync is not None and not self._quiet:
            self.sync.changed()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        t = event.type()
        # A separator dragged (the window's own mouse release) or a floating dock moved or
        # resized: QMainWindow has no signal for either.
        separator = t == QEvent.Type.MouseButtonRelease and obj is self
        floating = (
            t in (QEvent.Type.Move, QEvent.Type.Resize)
            and isinstance(obj, QDockWidget)
            and obj.isFloating()
        )
        if separator or floating:
            self._layout_changed()
        # Docks tabbed together later get a new tab bar: the same treatment.
        if t == QEvent.Type.ChildPolished and obj is self and isinstance(event.child(), QTabBar):
            _tidy_dock_tabs(event.child())
        return super().eventFilter(obj, event)

    def reset_layout(self) -> None:
        if self.sync is not None:
            self.sync.reset()
        else:
            self.default_layout()

    # ---- menu ----

    def _make_menu(self) -> QMenuBar:
        bar = QMenuBar()
        booth = bar.addMenu("&Booth")
        engine = QAction("&Engine…", self)
        engine.triggered.connect(lambda: self.ask_connection("Engine"))
        booth.addAction(engine)
        theme = QAction("&Theme…", self)
        theme.triggered.connect(self.pick_theme)
        booth.addAction(theme)
        obs = QAction("&Import from OBS…", self)
        obs.triggered.connect(self.import_from_obs)
        booth.addAction(obs)
        plugins = QAction("&Plugins…", self)
        plugins.triggered.connect(lambda: self.show_plugins())
        booth.addAction(plugins)
        tokens = QAction("API to&kens…", self)
        tokens.triggered.connect(self.show_tokens)
        booth.addAction(tokens)
        booth.addSeparator()
        quit_ = QAction("&Quit", self)
        quit_.setShortcut("Ctrl+Q")
        quit_.triggered.connect(self.close)
        booth.addAction(quit_)
        docks = bar.addMenu("Doc&ks")
        for p in PANELS:
            docks.addAction(self.docks[p.id].toggleViewAction())
        docks.addSeparator()
        self.plugin_docks_menu = docks.addMenu("&Plugin docks")
        self.plugin_docks_menu.setObjectName("plugin-docks-menu")
        self._fill_plugin_docks()
        self.url_docks.attach_menu(docks)
        reset = QAction("&Reset layout", self)
        reset.triggered.connect(self.reset_layout)
        docks.addAction(reset)
        return bar

    def import_from_obs(self) -> None:
        """Import from OBS… (booth#58), over the scene editor it lands in."""
        dock = self.docks["editor"]
        dock.show()
        dock.raise_()
        if self.editor.show_obs_import() is None:
            QMessageBox.information(
                self, "Import from OBS", "Connect to an engine first: the import runs there."
            )

    def show_plugins(self, tab: str = "plugins") -> PluginManager:
        """Booth → Plugins… (booth#30): one window, kept, following the current engine."""
        if self.plugin_manager is None:
            self.plugin_manager = PluginManager(self)
            self.plugin_manager.plugins.open_dock = self.open_plugin_dock
            self.plugin_manager.set_engine(self.engine)
        self.plugin_manager.show_tab(tab)
        self.plugin_manager.show()
        self.plugin_manager.raise_()
        self.plugin_manager.activateWindow()
        return self.plugin_manager

    def show_tokens(self) -> PluginManager:
        """Booth → API tokens… (booth#72): the plugin manager's API tokens tab."""
        return self.show_plugins("tokens")

    # ---- plugin docks ----

    def _plugins(self) -> dict | None:
        return self.engine.state.get("plugins") if self.engine is not None else None

    def _resolve_url(self, url: str) -> tuple[str | None, str | None]:
        return resolve_plugin_url(url, self._plugins())

    def _fill_plugin_docks(self) -> None:
        """Docks → Plugin docks: what the running plugins offer."""
        menu = self.plugin_docks_menu
        menu.clear()
        offered = plugin_docks(self._plugins())
        for pid, dock in offered:
            name = (self._plugins() or {}).get(pid, {}).get("name") or pid
            a = QAction(f"{name}: {dock['name']}", menu)
            a.triggered.connect(lambda _=False, i=pid, d=dock: self.open_plugin_dock(i, d))
            menu.addAction(a)
        if not offered:
            none = QAction("No running plugin offers a dock", menu)
            none.setEnabled(False)
            menu.addAction(none)
        menu.addSeparator()
        manage = QAction("Plugins…", menu)
        manage.triggered.connect(lambda: self.show_plugins())
        menu.addAction(manage)

    def open_plugin_dock(self, pid: str, dock: dict) -> UrlDock:
        """A plugin's dock as a URL dock holding its ``plugin://`` URL, so the layout keeps
        the plugin, not its port. Shown and raised if it's open already."""
        spec = DockSpec(plugin_dock_id(pid, dock["id"]), dock["url"], dock["name"])
        d = self.url_docks.docks.get(spec.id)
        if d is None:
            d = self.url_docks.add(spec)
        else:
            d.set_spec(spec)
        d.show()
        d.raise_()
        return d

    # ---- the engine ----

    def start(self, conn: Connection) -> None:
        """Talks to ``conn`` from now on."""
        if self.engine is not None:
            self.engine.stop()
            self.engine.deleteLater()
        if self.sync is not None:
            self.sync.dispose()
            self.sync.deleteLater()
        e = Engine(conn, fresh_token=_token_file_for(conn), parent=self)
        self.engine = e
        sync = self.sync = LayoutSync(self, e, self.local, conn.url, parent=self)
        e.changed.connect(self._engine_changed)
        self.topbar.set_engine(e)
        self.preview.set_engine(e)
        self.editor.set_engine(e)
        for panel in self.panels.values():
            panel.set_engine(e)
        if self.plugin_manager is not None:
            self.plugin_manager.set_engine(e)
        self._fill_plugin_docks()
        self.url_docks.plugins_changed()
        self.use_layouts(sync)
        e.start()

    def use_layouts(self, sync: LayoutSync) -> None:
        """Keeps layouts with ``sync`` from now on, starting with this booth's local copy.
        Its URL docks wait for the engine's layout before loading (booth#31)."""
        self.sync = sync
        sync.settled.connect(self._layout_settled)
        self.url_docks.hold()
        self._dock_hold.start(DOCK_HOLD_MS)
        sync.show_local()

    def _layout_settled(self) -> None:
        if self.sender() is self.sync and self.sync is not None and self.sync.answered:
            self._release_docks()

    def _release_docks(self) -> None:
        self._dock_hold.stop()
        self.url_docks.release()

    def _engine_changed(self, change: str) -> None:
        e, s = self.engine, self.sync
        if self.sender() is not e or e is None:
            return
        if change in ("all", "plugins", "phase"):
            self._fill_plugin_docks()
            self.url_docks.plugins_changed()
        if change == "radio":
            self.fit_radio_dock()
        elif change == "uploads":
            self.fit_uploads_dock()
        if s is None:
            return
        if self.themes is not None and change in ("all", "themes"):
            self.themes.refresh(e)
        if change in ("all", "profile"):
            s.load(e.state["profile"])
        elif change == "layout":
            s.changed_elsewhere(e.state["layout_changed"])

    def pick_theme(self) -> None:
        if self.themes is None:
            return
        ThemeDialog(self.themes, self.engine, self).exec()

    def _connection_wanted(self) -> None:
        e = self.engine
        if e is not None and e.phase == "unauthorized":
            self.ask_connection("That token didn't work")
        else:
            self.ask_connection("Engine")

    def ask_connection(self, heading: str) -> None:
        current = self.engine.conn if self.engine else None
        dialog = ConnectDialog(heading, current, self)
        if dialog.exec() != ConnectDialog.DialogCode.Accepted or not dialog.result_connection:
            return
        c = dialog.result_connection
        self.start(c)
        if self.store is not None:
            # Connect even if it can't be kept (a locked keyring, say): it's asked again next time.
            try:
                self.store.save(c)
            except SavedConnectionError as err:
                QMessageBox.warning(
                    self, "Engine", f"Connected, but couldn't save the engine for next time: {err}"
                )

    # ---- closing ----

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.sync is not None:
            self.sync.save()
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.url_docks.unload_all()
        if self.engine is not None:
            self.engine.stop()
        super().closeEvent(event)


def _token_file_for(conn: Connection):
    """For this machine's own engine (``127.0.0.1:4466``), a reader of its token file, so a
    refused token is checked against the file before the booth asks (castwright/booth#121).
    ``None`` for any other engine."""
    here = this_machines_engine()
    if here is None or here.url != conn.url:
        return None

    def fresh() -> str | None:
        again = this_machines_engine()
        return again.token if again else None

    return fresh
