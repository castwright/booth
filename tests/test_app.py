from castwright_booth import __version__
from castwright_booth.app import APP_ID, make_app
from castwright_booth.window import MainWindow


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


def test_the_app_id_is_the_desktop_file_the_deb_installs():
    import tomllib
    from pathlib import Path

    meta = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    briefcase = meta["tool"]["briefcase"]
    assert f"{briefcase['bundle']}.{next(iter(briefcase['app']))}" == APP_ID
    # The bench's KWin rule matches window classes containing "castwright".
    assert "castwright" in APP_ID
