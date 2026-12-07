import pytest
from PySide6.QtGui import QFont, QPalette

from castwright_booth.theme import (
    COLORS,
    ON_STREAM,
    QtTheme,
    builtin_vars,
    parse_color,
    parse_font_stack,
    parse_length,
    pick_font,
    token_var,
    vars_from_css,
)

# The shape castwright_core::theme::Theme::to_css serves at /themes/<id>.css.
ENGINE_CSS = """/* Castwright theme `midnight` (dark) */
:root {
  color-scheme: dark;
  --cw-accent: #ff00aa;
  --cw-bg: #000010;
  --cw-font: "Nope Sans", sans-serif;
  --cw-radius: 12px;
}
.panel { --cw-bg: #ffffff; }
"""


def rgba(c):
    return (c.red(), c.green(), c.blue(), c.alpha())


def test_hex_alpha_comes_last_in_css_and_is_read_that_way():
    assert rgba(parse_color("#11223380")) == (0x11, 0x22, 0x33, 0x80)
    assert rgba(parse_color("#1238")) == (0x11, 0x22, 0x33, 0x88)
    assert rgba(parse_color("#abc")) == (0xAA, 0xBB, 0xCC, 255)


def test_functional_colours_parse():
    assert rgba(parse_color("rgba(0, 0, 0, .45)")) == (0, 0, 0, 115)
    assert rgba(parse_color("rgb(255 0 0 / 50%)")) == (255, 0, 0, 128)
    assert rgba(parse_color("hsl(120, 100%, 50%)")) == (0, 255, 0, 255)
    assert rgba(parse_color("hsla(0deg 0% 100% / 1)")) == (255, 255, 255, 255)
    assert parse_color("transparent").alpha() == 0
    with pytest.raises(ValueError):
        parse_color("red")


def test_lengths_come_out_in_pixels():
    assert parse_length("8px") == 8
    assert parse_length(".75rem") == 12
    assert parse_length("0") == 0
    with pytest.raises(ValueError):
        parse_length("1vw")


def test_font_stacks_unquote():
    assert parse_font_stack('"Inter", "Avenir", sans-serif') == ["Inter", "Avenir", "sans-serif"]


def test_the_first_installed_font_wins(qapp):
    assert pick_font(["Nope", "avenir"], {"Avenir"}).family() == "Avenir"
    mono = pick_font(["Nope", "ui-monospace"], set())
    assert mono.fixedPitch() or mono.styleHint() == QFont.StyleHint.Monospace


def test_engine_css_gives_only_the_root_variables():
    v = vars_from_css(ENGINE_CSS)
    assert v["--cw-bg"] == "#000010"
    assert v["--cw-accent"] == "#ff00aa"
    assert "color-scheme" not in v


def test_built_ins_set_every_colour():
    for theme_id in ("dark", "light"):
        v = builtin_vars(theme_id)
        assert all(f"--cw-{k}" in v for k in COLORS), theme_id


def test_a_partial_theme_takes_the_rest_from_its_base(qapp):
    t = QtTheme.from_css(ENGINE_CSS)
    dark = QtTheme.builtin("dark")
    assert rgba(t.colors["accent"]) == (0xFF, 0x00, 0xAA, 255)
    assert rgba(t.colors["panel"]) == rgba(dark.colors["panel"])
    assert t.radius == 12
    assert t.dark


def test_light_is_light_and_dark_is_dark(qapp):
    assert not QtTheme.builtin("light").dark
    assert QtTheme.builtin("dark").dark
    assert QtTheme.from_vars({"--cw-bg": "#ffffff"}).dark is False


def test_palette_and_stylesheet_carry_the_tokens(qapp):
    t = QtTheme.builtin("dark")
    p = t.palette()
    assert p.color(QPalette.ColorRole.Window) == t.colors["bg"]
    assert p.color(QPalette.ColorRole.Highlight) == t.colors["accent"]
    live = t.colors["live"]
    qss = t.stylesheet()
    assert f"rgba({live.red()}, {live.green()}, {live.blue()}, 255)" in qss
    assert '[cwRole="live"]' in qss


def test_apply_themes_the_app(qapp):
    t = QtTheme.builtin("light")
    t.apply(qapp)
    assert qapp.palette().color(QPalette.ColorRole.Window) == t.colors["bg"]
    assert "QPushButton" in qapp.styleSheet()
    qapp.setStyleSheet("")


def test_the_on_stream_tokens_are_known_and_the_built_ins_set_them():
    for key in ("overlay-bg", "overlay-fg", "overlay-accent", "twitch", "youtube"):
        assert key in COLORS
        assert ("colors", key) in ON_STREAM
        assert token_var("colors", key) == f"--cw-{key}"
    assert token_var("fonts", "overlay") == "--cw-font-overlay"
    assert token_var("fonts", "glow") is None
    for theme_id in ("dark", "light"):
        v = builtin_vars(theme_id)
        assert v["--cw-twitch"] == "#9146ff"
        assert v["--cw-font-overlay"] == v["--cw-font"]


def test_a_theme_from_before_the_overlay_tokens_gets_them_from_its_base(qapp):
    t = QtTheme.from_css(ENGINE_CSS)
    assert t.colors["youtube"].name() == "#ff0000"
    assert t.colors["overlay-bg"].alpha() < 255
