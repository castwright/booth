import tomllib

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette

from castwright_booth.theme import COLORS, FONTS, ON_STREAM, builtin_vars, token_var
from castwright_booth.theme_editor import (
    Draft,
    ThemeEditor,
    css_hex,
    draft_from,
    draft_to_toml,
    font_list,
    toml_string,
)
from castwright_booth.themes_ui import BoothThemes, ThemeDialog

TOKENS = (
    [{"table": "colors", "key": k, "var": f"--cw-{k}"} for k in COLORS]
    + [{"table": "fonts", "key": k, "var": token_var("fonts", k)} for k in FONTS]
    + [{"table": "radii", "key": k, "var": token_var("radii", k)} for k in ("panel", "control")]
    + [{"table": "spacing", "key": k, "var": f"--cw-{k}"} for k in ("gap", "pad")]
)


def full(tid, name, *, builtin=False, base="dark", css=None, own=None):
    """A `themes.get` answer, like the engine's: every value, its base's where it's silent.
    `own` is what the file sets itself (the built-ins set everything)."""
    vars_ = builtin_vars(base)
    vars_.update(own or {})
    return {
        "id": tid,
        "name": name,
        "author": "Aaron",
        "version": "2.0.0",
        "license": "CC0-1.0",
        "base": base,
        "builtin": builtin,
        "valid": True,
        "problems": [],
        "source": f'name = "{name}"\n',
        "tokens": TOKENS,
        "vars": vars_,
        "own": builtin_vars(base) if builtin else dict(own or {}),
        "css": css,
        "stylesheet": ":root { color-scheme: dark; }",
    }


class FakeEngine:
    """Checks a theme the way the engine does, near enough: a colour that isn't a colour is
    refused, and a good file comes back as a stylesheet of its own colours."""

    is_open = True

    def __init__(self):
        self.calls = []
        self.installed = {}
        self.themes = {
            "dark": full("dark", "Dark", builtin=True),
            "mine": full("mine", "Mine", css="body { color: red }"),
        }

    def call(self, method, params=None, ok=None, err=None):
        self.calls.append((method, params))
        if method == "themes.list":
            ok({"themes": [dict(t) for t in self.themes.values()]})
        elif method == "themes.get":
            ok(self.themes[params["id"]])
        elif method == "themes.check":
            raw = tomllib.loads(params["text"])
            bad = [
                f"`{k}`: `{v}` isn't a colour"
                for k, v in raw.get("colors", {}).items()
                if not v.startswith(("#", "rgb", "hsl"))
            ]
            if not raw.get("author"):
                bad.append("`author` is empty")
            if bad:
                ok({"ok": False, "problems": bad})
                return
            body = "".join(f"--cw-{k}: {v};" for k, v in raw.get("colors", {}).items())
            ok(
                {
                    "ok": True,
                    "problems": [],
                    "name": raw.get("name"),
                    "exists": params["id"] in self.themes,
                    "stylesheet": f":root {{ color-scheme: {raw['base']}; {body} }}",
                }
            )
        elif method == "themes.install":
            self.installed[params["id"]] = params
            t = full(params["id"], tomllib.loads(params["text"])["name"])
            self.themes[params["id"]] = t
            ok({"id": params["id"]})


def window_bg(app):
    return app.palette().color(QPalette.ColorRole.Window).name()


def test_toml_strings_and_font_lists_match_the_tauri_desk():
    assert toml_string('say "hi"\\\n') == '"say \\"hi\\"\\\\\\n"'
    assert toml_string("\x01") == '"\\u0001"'
    assert font_list("\"IBM Plex Sans\", 'Avenir', sans-serif, ") == [
        "IBM Plex Sans",
        "Avenir",
        "sans-serif",
    ]


def test_a_draft_writes_a_theme_file_that_reads_back():
    d = Draft(id="neon", name="Neon", author="Aaron", description="Bright", css="a{}")
    d.tokens["colors"] = {"bg": "#000010", "accent": "", "fg": "rgba(255, 255, 255, .9)"}
    d.tokens["fonts"] = {"ui": '"IBM Plex Sans", sans-serif'}
    d.tokens["radii"] = {"panel": "4px"}
    raw = tomllib.loads(draft_to_toml(d))
    assert raw["name"] == "Neon" and raw["base"] == "dark" and raw["css"] == "a{}"
    assert raw["colors"] == {"bg": "#000010", "fg": "rgba(255, 255, 255, .9)"}
    assert raw["fonts"] == {"ui": ["IBM Plex Sans", "sans-serif"]}
    assert raw["radii"] == {"panel": "4px"}
    assert "spacing" not in raw


def test_a_copy_starts_fresh_and_an_edit_keeps_the_file():
    t = full("mine", "Mine", css="x{}")
    copy = draft_from(t, copy=True)
    assert (copy.id, copy.name, copy.author, copy.version) == (
        "mine-copy",
        "Mine copy",
        "",
        "1.0.0",
    )
    assert copy.tokens["colors"]["bg"] == builtin_vars("dark")["--cw-bg"]
    assert copy.tokens["fonts"]["ui"].startswith("Inter, Avenir")
    own = draft_from(t, copy=False)
    assert (own.id, own.author, own.version, own.css) == ("mine", "Aaron", "2.0.0", "x{}")


def test_css_hex_puts_alpha_last():
    assert css_hex(QColor(255, 0, 170)) == "#ff00aa"
    assert css_hex(QColor(0, 0, 0, 128)) == "#00000080"


def editor_for(qtbot, qapp, settings, engine, tid="dark", copy=True):
    themes = BoothThemes(qapp, settings)
    themes.apply_kept()
    ed = ThemeEditor(themes, engine, draft_from(engine.themes[tid], copy), not copy)
    qtbot.addWidget(ed)
    if copy:
        sign(ed)
    return themes, ed


def sign(ed, who="Tester"):
    ed.author.setText(who)
    ed.author.textEdited.emit(who)


def test_a_copy_needs_an_author_before_it_previews(qtbot, qapp, settings):
    themes = BoothThemes(qapp, settings)
    e = FakeEngine()
    ed = ThemeEditor(themes, e, draft_from(e.themes["dark"], True), False)
    qtbot.addWidget(ed)
    assert "`author` is empty" in ed.problems.text()
    assert not ed.save.isEnabled()
    sign(ed)
    qtbot.waitUntil(lambda: ed.save.isEnabled() and not ed.problems.text(), timeout=2000)


def test_a_colour_change_previews_on_the_whole_booth(qtbot, qapp, settings):
    e = FakeEngine()
    _themes, ed = editor_for(qtbot, qapp, settings, e)
    assert ed.save.text() == "Save as a new theme"
    ed.fields[("colors", "bg")].set_color(QColor("#102030"))
    qtbot.waitUntil(lambda: window_bg(qapp) == "#102030", timeout=2000)
    assert ed.save.isEnabled()


def test_a_bad_value_is_explained_not_applied(qtbot, qapp, settings):
    e = FakeEngine()
    _themes, ed = editor_for(qtbot, qapp, settings, e)
    before = window_bg(qapp)
    field = ed.fields[("colors", "accent")]
    field.text.setText("red-ish")
    field.text.textEdited.emit("red-ish")
    qtbot.waitUntil(lambda: "isn't a colour" in ed.problems.text(), timeout=2000)
    assert "Not previewed" in ed.problems.text()
    assert not ed.save.isEnabled()
    assert window_bg(qapp) == before


def test_naming_a_copy_sets_its_file_name_until_its_edited(qtbot, qapp, settings):
    _themes, ed = editor_for(qtbot, qapp, settings, FakeEngine())
    ed.name.textEdited.emit("Late Night")
    assert ed.id.text() == "late-night"
    ed.id.textEdited.emit("my-own")
    ed.name.textEdited.emit("Later")
    assert ed.draft.id == "my-own"


def test_save_installs_a_new_theme(qtbot, qapp, settings):
    e = FakeEngine()
    _themes, ed = editor_for(qtbot, qapp, settings, e)
    ed.fields[("colors", "bg")].set_color(QColor("#102030"))
    ed.save_theme()
    sent = e.installed["dark-copy"]
    assert sent["replace"] is False
    assert tomllib.loads(sent["text"])["colors"]["bg"] == "#102030"
    assert ed.saved_id == "dark-copy"


def test_a_new_theme_asks_before_replacing_one(qtbot, qapp, settings, monkeypatch):
    e = FakeEngine()
    _themes, ed = editor_for(qtbot, qapp, settings, e)
    ed.id.textEdited.emit("mine")
    asked = []
    monkeypatch.setattr(ed, "confirm", lambda q: asked.append(q) or False)
    ed.save_theme()
    assert "already a theme “mine”" in asked[0]
    assert "mine" not in e.installed
    monkeypatch.setattr(ed, "confirm", lambda q: True)
    ed.save_theme()
    assert e.installed["mine"]["replace"] is True


def test_editing_in_place_saves_over_itself_and_keeps_its_css(qtbot, qapp, settings):
    e = FakeEngine()
    _themes, ed = editor_for(qtbot, qapp, settings, e, tid="mine", copy=False)
    assert ed.id.isReadOnly() and ed.save.text() == "Save"
    ed.save_theme()
    sent = e.installed["mine"]
    assert sent["replace"] is True
    assert tomllib.loads(sent["text"])["css"] == "body { color: red }"


def test_the_picker_opens_the_editor_and_shows_what_it_saved(qtbot, qapp, settings):
    e = FakeEngine()
    themes = BoothThemes(qapp, settings)
    d = ThemeDialog(themes, e)
    qtbot.addWidget(d)
    assert d.list.currentItem().data(Qt.ItemDataRole.UserRole)["id"] == "dark"
    assert d.edit_copy.isEnabled() and not d.edit_own.isEnabled()
    d.edit(copy=True)
    assert d.editor is not None and not d.editor.in_place
    sign(d.editor)
    d.editor.save_theme()
    assert d.editor is None
    assert d.list.currentItem().data(Qt.ItemDataRole.UserRole)["id"] == "dark-copy"
    assert d.edit_own.isEnabled()


def test_cancelling_the_editor_puts_the_picked_theme_back(qtbot, qapp, settings):
    e = FakeEngine()
    d = ThemeDialog(BoothThemes(qapp, settings), e)
    qtbot.addWidget(d)
    d.edit(copy=True)
    ed = d.editor
    sign(ed)
    ed.fields[("colors", "bg")].set_color(QColor("#102030"))
    ed.preview()
    assert window_bg(qapp) == "#102030"
    ed.reject()
    assert d.editor is None
    assert window_bg(qapp) != "#102030"


def test_the_picker_notes_that_extra_css_is_ignored(qtbot, qapp, settings):
    d = ThemeDialog(BoothThemes(qapp, settings), FakeEngine())
    qtbot.addWidget(d)
    d.list.setCurrentRow(1)
    assert "booth ignores it" in d.note.text()


def test_the_on_stream_tokens_have_their_own_group_with_colour_wells(qtbot, qapp, settings):
    from castwright_booth.theme_editor import ColorField

    _, ed = editor_for(qtbot, qapp, settings, FakeEngine())
    assert list(ed.groups) == ["Colours", "Fonts", "Corners", "Spacing", "On stream"]
    on_stream = ed.groups["On stream"]
    for table, key in ON_STREAM:
        w = ed.fields[(table, key)]
        assert on_stream.isAncestorOf(w), key
        assert isinstance(w, ColorField) == (table == "colors"), key
    assert not ed.groups["Colours"].isAncestorOf(ed.fields[("colors", "twitch")])
    twitch = ed.fields[("colors", "twitch")]
    assert twitch.color().name() == "#9146ff"
    twitch.set_color(QColor("#00ff00"))
    assert ed.draft.tokens["colors"]["twitch"] == "#00ff00"
    assert 'twitch = "#00ff00"' in ed.text()


def test_a_copy_leaves_the_overlay_font_following_ui(qtbot, qapp, settings):
    e = FakeEngine()
    _, ed = editor_for(qtbot, qapp, settings, e)
    raw = tomllib.loads(ed.text())
    assert "overlay" not in raw["fonts"]
    assert raw["colors"]["overlay-bg"] == builtin_vars("dark")["--cw-overlay-bg"]
    assert ed.fields[("fonts", "overlay")].placeholderText() == "the ui font"
    # A user theme that never set it leaves it out too, even where it differs from `ui`.
    t = full("old", "Old", own={"--cw-font": '"Comic Neue", cursive'})
    t["vars"]["--cw-font-overlay"] = '"Comic Neue", cursive'
    assert draft_from(t, copy=True).tokens["fonts"]["overlay"] == ""


def test_an_overlay_font_of_its_own_is_kept_and_a_typed_one_saved(qtbot, qapp, settings):
    t = full("bold", "Bold", own={"--cw-font-overlay": '"Bebas Neue", sans-serif'})
    assert draft_from(t, copy=True).tokens["fonts"]["overlay"] == "Bebas Neue, sans-serif"
    _, ed = editor_for(qtbot, qapp, settings, FakeEngine())
    f = ed.fields[("fonts", "overlay")]
    f.setText("Oswald, sans-serif")
    f.textEdited.emit("Oswald, sans-serif")
    assert tomllib.loads(ed.text())["fonts"]["overlay"] == ["Oswald", "sans-serif"]
