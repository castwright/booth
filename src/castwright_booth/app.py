"""Entry point: the application object and the main window."""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QCoreApplication, QSettings, QStandardPaths, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from . import __version__
from .connection import ConnectionStore, SavedConnectionError, tauri_config_dirs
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
    try:
        conn = store.load()
    except SavedConnectionError as err:
        QMessageBox.warning(window, "Engine", str(err))
        conn = None
    if conn is not None:
        window.start(conn)
    else:
        window.ask_connection("Connect to an engine")
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
