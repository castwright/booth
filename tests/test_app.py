from castwright_desk import __version__
from castwright_desk.app import APP_ID, make_app
from castwright_desk.window import MainWindow


def test_the_app_identifies_itself_for_window_rules(qapp):
    app = make_app([])
    assert app.desktopFileName() == APP_ID
    assert app.applicationVersion() == __version__


def test_the_main_window_opens_disconnected(qtbot, settings):
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    assert window.windowTitle() == "Castwright"
    assert window.topbar.conn.text() == "not set up"
    assert not window.topbar.hold.isEnabled()
