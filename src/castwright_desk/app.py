"""Entry point: the application object and the main window."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QLabel, QMainWindow

from . import __version__

#: The window class (X11) and app id (Wayland). Window rules match on it, such as
#: the bench's KWin rule that keeps Castwright windows on the small display.
APP_ID = "castwright-desk"


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Castwright")
        self.setCentralWidget(QLabel("Not connected"))
        self.resize(1280, 800)


def make_app(argv: list[str]) -> QApplication:
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("Castwright")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("Castwright")
    app.setDesktopFileName(APP_ID)
    return app


def main() -> int:
    app = make_app(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
