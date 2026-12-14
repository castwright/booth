"""Entry point: the application object and the main window."""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QCoreApplication, QSettings, QStandardPaths, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from . import __version__
from .connection import Connection, ConnectionStore, SavedConnectionError, tauri_config_dirs
from .local_engine import LocalEngine, LocalEngineError, bundled_engine, this_machines_engine
from .themes_ui import BoothThemes
from .window import MainWindow

#: The window class (X11) and app id (Wayland): the name of the desktop file the .deb
#: installs (Briefcase's bundle id plus the app name), so the window gets its icon. Window
#: rules match on it too, such as the bench's KWin rule that keeps Castwright windows on the
#: small display (it matches any class containing "castwright").
APP_ID = "com.castwright.castwright-desk"


def make_app(argv: list[str]) -> QApplication:
    # Qt WebEngine (the URL docks) needs this set before the QApplication exists, even though
    # it only starts when a dock first shows a page.
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("Castwright")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("Castwright")
    app.setDesktopFileName(APP_ID)
    return app


def connection_store() -> ConnectionStore:
    config = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    return ConnectionStore(config, legacy_dirs=tauri_config_dirs())


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = make_app(sys.argv)
    store = connection_store()
    themes = BoothThemes(app, QSettings())
    themes.apply_kept()
    window = MainWindow(store, themes=themes)
    window.show()
    configured = True
    try:
        conn = store.load()
        configured = conn is not None
    except SavedConnectionError as err:
        QMessageBox.warning(window, "Engine", str(err))
        conn = None
    if not configured:
        conn = start_bundled_engine(app, window)
    if not configured and conn is None:
        # The engine this user already runs here (the bench's, a .deb install): its own
        # token file says one is set up. Connect to it rather than asking for an address.
        conn = this_machines_engine()
    if conn is not None:
        window.start(conn)
    else:
        window.ask_connection("Connect to an engine")
    return app.exec()


def start_bundled_engine(app: QApplication, window: MainWindow) -> Connection | None:
    """No engine set up: start the one inside the app, if there is one, and stop it on quit."""
    program = bundled_engine()
    if program is None:
        return None
    engine = LocalEngine(program)
    app.aboutToQuit.connect(engine.stop)
    try:
        engine.start()
        return engine.connection()
    except LocalEngineError as err:
        engine.stop()
        QMessageBox.warning(window, "Engine", str(err))
        return None


if __name__ == "__main__":
    sys.exit(main())
