from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette

from castwright_booth.theme import QtTheme
from castwright_booth.themes_ui import BoothThemes, ThemeDialog, free_path, theme_id

MIDNIGHT_CSS = """/* Castwright theme `midnight` (dark) */
:root {
  color-scheme: dark;
  --cw-bg: #000010;
  --cw-accent: #ff00aa;
}
"""


class FakeEngine:
    """Answers the themes.* calls the picker makes."""

    is_open = True

    def __init__(self, active="dark"):
        self.calls = []
        self.active = active
        self.themes = [
            {"id": "dark", "name": "Dark", "author": "Castwright", "builtin": True, "valid": True},
            {"id": "light", "name": "Light", "builtin": True, "valid": True},
            {"id": "midnight", "name": "Midnight", "author": "Aaron", "valid": True},
            {"id": "sneaky", "name": "Sneaky", "valid": False, "problems": ["a", "b"]},
        ]
        self.check = {
            "ok": True,
            "problems": [],
            "name": "Fresh",
            "exists": False,
            "stylesheet": MIDNIGHT_CSS,
        }

    def call(self, method, params=None, ok=None, err=None):
        self.calls.append((method, params))
        if method == "themes.list":
            listing = {"themes": self.themes}
            if self.active is not None:
                listing["active"] = self.active
            ok(listing)
        elif method == "themes.use":
            self.active = params["id"]
            ok({"id": params["id"]})
        elif method == "themes.get":
            tid = params["id"]
            css = MIDNIGHT_CSS if tid == "midnight" else None
            ok(
                {
                    "id": tid,
                    "valid": css is not None,
                    "stylesheet": css,
                    "source": f'name = "{tid}"\n',
                }
            )
        elif method == "themes.check":
            ok(self.check)
        elif method == "themes.install":
            self.themes.append({"id": params["id"], "name": "Fresh", "valid": True})
            ok({"id": params["id"]})


def window_bg(app):
    return app.palette().color(QPalette.ColorRole.Window)


def test_ids_follow_the_tauri_desk():
    assert theme_id("My Theme.cwtheme.toml") == "my-theme"
    assert theme_id("https://example.com/t/Neon_Night.cwtheme.toml") == "neon-night"
    assert theme_id("plain.toml") == "plain"


def test_an_export_never_overwrites(tmp_path):
    (tmp_path / "dark.cwtheme.toml").write_text("x")
    (tmp_path / "dark-2.cwtheme.toml").write_text("x")
    assert free_path(tmp_path, "dark.cwtheme.toml").name == "dark-3.cwtheme.toml"


def test_the_booth_starts_dark_and_keeps_what_it_is_given(qapp, settings):
    t = BoothThemes(qapp, settings)
    t.apply_kept()
    assert window_bg(qapp) == QtTheme.builtin("dark").colors["bg"]
    t.keep("midnight", MIDNIGHT_CSS)
    again = BoothThemes(qapp, settings)
    assert again.kept_id == "midnight"
    again.apply_kept()
    assert window_bg(qapp).name() == "#000010"


def test_connecting_picks_up_the_kept_themes_latest_version(qapp, settings):
    t = BoothThemes(qapp, settings)
    t.keep("midnight", None)
    t.refresh(FakeEngine())
    assert t.kept_stylesheet() == MIDNIGHT_CSS
    # A theme the engine calls broken leaves the kept one alone.
    t.keep("sneaky", MIDNIGHT_CSS)
    t.refresh(FakeEngine())
    assert t.kept_stylesheet() == MIDNIGHT_CSS


def test_offline_the_picker_has_the_built_ins_and_cancel_restores(qtbot, qapp, settings):
    t = BoothThemes(qapp, settings)
    t.apply_kept()
    d = ThemeDialog(t, None)
    qtbot.addWidget(d)
    assert [d.list.item(i).text() for i in range(d.list.count())] == ["Dark", "Light"]
    assert not d.import_file.isEnabled()
    d.list.setCurrentRow(1)
    assert window_bg(qapp) == QtTheme.builtin("light").colors["bg"]
    d.reject()
    assert window_bg(qapp) == QtTheme.builtin("dark").colors["bg"]
    assert t.kept_id == "dark"


def test_picking_previews_and_use_keeps(qtbot, qapp, settings):
    t = BoothThemes(qapp, settings)
    d = ThemeDialog(t, FakeEngine())
    qtbot.addWidget(d)
    assert d.list.currentItem().text() == "Dark — Castwright · on stream"
    broken = d.list.item(3)
    assert "can't be used: 2 problems" in broken.text()
    assert not broken.flags() & Qt.ItemFlag.ItemIsEnabled
    d.list.setCurrentRow(2)
    assert window_bg(qapp).name() == "#000010"
    d.accept()
    assert (t.kept_id, t.kept_stylesheet()) == ("midnight", MIDNIGHT_CSS)


def test_a_refused_import_says_why(qtbot, qapp, settings, monkeypatch):
    e = FakeEngine()
    e.check = {"ok": False, "problems": ["`red` isn't a colour", "unknown token `glow`"]}
    d = ThemeDialog(BoothThemes(qapp, settings), e)
    qtbot.addWidget(d)
    said = []
    monkeypatch.setattr(d, "refuse", said.append)
    d.bring_in("bad", "name = 'x'")
    assert said == [["`red` isn't a colour", "unknown token `glow`"]]
    assert not any(m == "themes.install" for m, _ in e.calls)


def test_an_import_is_checked_previewed_then_installed(
    qtbot, qapp, settings, monkeypatch, tmp_path
):
    e = FakeEngine()
    d = ThemeDialog(BoothThemes(qapp, settings), e)
    qtbot.addWidget(d)
    monkeypatch.setattr(d, "confirm", lambda q: True)
    f = tmp_path / "Fresh Look.cwtheme.toml"
    f.write_text('name = "Fresh"\n')
    d.import_path(f)
    assert ("themes.check", {"id": "fresh-look", "text": 'name = "Fresh"\n'}) in e.calls
    assert (
        "themes.install",
        {"id": "fresh-look", "text": 'name = "Fresh"\n', "replace": False},
    ) in e.calls
    assert d.list.currentItem().data(Qt.ItemDataRole.UserRole)["id"] == "fresh-look"


def test_too_big_a_file_is_turned_away(qtbot, qapp, settings, tmp_path):
    e = FakeEngine()
    d = ThemeDialog(BoothThemes(qapp, settings), e)
    qtbot.addWidget(d)
    f = tmp_path / "huge.cwtheme.toml"
    f.write_bytes(b"x" * (64 * 1024 + 1))
    d.import_path(f)
    assert "too big" in d.note.text()
    assert not any(m == "themes.check" for m, _ in e.calls)


def test_export_saves_the_file_as_written(qtbot, qapp, settings, tmp_path):
    d = ThemeDialog(BoothThemes(qapp, settings), FakeEngine())
    qtbot.addWidget(d)
    d.list.setCurrentRow(2)
    d.export_current(tmp_path)
    d.export_current(tmp_path)
    assert (tmp_path / "midnight.cwtheme.toml").read_text() == 'name = "midnight"\n'
    assert (tmp_path / "midnight-2.cwtheme.toml").exists()


def test_the_booth_menu_has_theme(qtbot, qapp, settings):
    from castwright_booth.window import MainWindow

    w = MainWindow(settings=settings, themes=BoothThemes(qapp, settings))
    qtbot.addWidget(w)
    labels = [a.text() for a in w.menu.actions()[0].menu().actions()]
    assert "&Theme…" in labels


def labels(d):
    return [d.list.item(i).text() for i in range(d.list.count())]


def test_use_on_stream_sets_the_active_theme_and_not_the_booths(qtbot, qapp, settings):
    e = FakeEngine()
    t = BoothThemes(qapp, settings)
    d = ThemeDialog(t, e)
    qtbot.addWidget(d)
    assert labels(d)[0].endswith("· on stream")
    assert not d.on_stream.isEnabled(), "dark is already on stream"
    d.list.setCurrentRow(3)  # broken: can't be picked
    d.list.setCurrentRow(2)
    assert d.on_stream.isEnabled()
    d.on_stream.click()
    assert ("themes.use", {"id": "midnight"}) in e.calls
    assert labels(d)[2] == "Midnight — Aaron · on stream"
    assert labels(d)[0] == "Dark — Castwright"
    assert not d.on_stream.isEnabled()
    d.reject()
    assert t.kept_id == "dark", "the booth keeps its own theme"


def test_the_picker_follows_the_active_theme_from_elsewhere(qtbot, qapp, settings):
    from PySide6.QtCore import QObject, Signal

    class Changes(QObject):
        changed = Signal(str)

    e = FakeEngine()
    hub = Changes()
    e.changed = hub.changed
    e.state = {"active_theme": "dark"}
    d = ThemeDialog(BoothThemes(qapp, settings), e)
    qtbot.addWidget(d)
    e.state["active_theme"] = "light"
    hub.changed.emit("active_theme")
    assert labels(d)[1] == "Light · on stream"
    assert not labels(d)[0].endswith("on stream")


def test_an_engine_without_an_active_theme_offers_no_on_stream_pick(qtbot, qapp, settings):
    d = ThemeDialog(BoothThemes(qapp, settings), FakeEngine(active=None))
    qtbot.addWidget(d)
    d.list.setCurrentRow(2)
    assert not d.on_stream.isEnabled()
    assert not any("on stream" in label for label in labels(d))


def test_offline_there_is_no_on_stream_pick(qtbot, qapp, settings):
    d = ThemeDialog(BoothThemes(qapp, settings), None)
    qtbot.addWidget(d)
    d.list.setCurrentRow(1)
    assert not d.on_stream.isEnabled()
