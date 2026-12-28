"""Castwright themes on Qt: `.cwtheme.toml` tokens as a palette and a stylesheet.

A theme is the same file the engine and the control page use (castwright/castwright
`themes/README.md`): colour, font, radius and spacing tokens, each a `--cw-*` variable. The
engine checks every theme and serves it as CSS (`GET /themes/<id>.css`) with its base theme's
values filled in, so the booth reads the variables from that and maps them onto Qt. The built-in
dark and light themes ship with the booth too, so it's themed before it connects.

A theme's free-form `css` is for web pages and has no meaning in Qt: it's ignored here.

A theme packaged with its own fonts (a `.cwtheme`) starts its stylesheet with `@font-face`
rules pointing at the engine. Qt ignores those, so the booth loads each font's bytes itself
(`load_font`) and remembers the family the theme calls it by.
"""

from __future__ import annotations

import colorsys
import hashlib
import re
import tomllib
from dataclasses import dataclass
from importlib import resources

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

#: Colour tokens, as in castwright_core::theme::COLORS.
COLORS = (
    "bg",
    "panel",
    "border",
    "fg",
    "muted",
    "control-bg",
    "control-border",
    "control-hover",
    "accent",
    "accent-soft",
    "danger",
    "danger-soft",
    "warning",
    "warning-soft",
    "warning-border",
    "ok",
    "ok-soft",
    "backdrop",
    "shadow",
    "track",
    "live",
    "live-deep",
    "on-live",
    "meter-ok",
    "meter-warn",
    "meter-hot",
    # On stream (castwright/castwright#221): what overlays wear, and the platform badges.
    "overlay-bg",
    "overlay-fg",
    "overlay-accent",
    "twitch",
    "youtube",
)

#: Font tokens, as in castwright_core::theme::FONTS. `overlay` follows `ui` when a theme
#: leaves it out.
FONTS = ("ui", "mono", "overlay")

#: The tokens that style what goes on stream rather than the booth: (table, key).
ON_STREAM = frozenset(
    {
        ("colors", "overlay-bg"),
        ("colors", "overlay-fg"),
        ("colors", "overlay-accent"),
        ("colors", "twitch"),
        ("colors", "youtube"),
        ("fonts", "overlay"),
    }
)

#: The size `rem` and `em` lengths are measured against, in pixels (a browser's default).
REM_PX = 16.0

BUILTINS = ("dark", "light")

GENERIC_FONTS = {
    "serif": QFont.StyleHint.Serif,
    "sans-serif": QFont.StyleHint.SansSerif,
    "system-ui": QFont.StyleHint.SansSerif,
    "ui-sans-serif": QFont.StyleHint.SansSerif,
    "ui-serif": QFont.StyleHint.Serif,
    "ui-rounded": QFont.StyleHint.SansSerif,
    "monospace": QFont.StyleHint.Monospace,
    "ui-monospace": QFont.StyleHint.Monospace,
    "cursive": QFont.StyleHint.Cursive,
    "fantasy": QFont.StyleHint.Fantasy,
}


def token_var(table: str, key: str) -> str | None:
    """The CSS variable a token sets, or None for a token that doesn't exist."""
    if table == "colors" and key in COLORS:
        return f"--cw-{key}"
    if table == "fonts" and key in FONTS:
        return "--cw-font" if key == "ui" else f"--cw-font-{key}"
    if table == "radii" and key in ("panel", "control"):
        return "--cw-radius" if key == "panel" else f"--cw-radius-{key}"
    if table == "spacing" and key in ("gap", "pad"):
        return f"--cw-{key}"
    return None


# ---- values ----


def parse_color(value: str) -> QColor:
    """A checked theme colour (#hex, rgb(), rgba(), hsl(), hsla(), transparent) as a QColor.

    CSS writes alpha last (#RRGGBBAA) and Qt reads it first (#AARRGGBB), so hex with alpha is
    taken apart here rather than handed to QColor.
    """
    v = value.strip().lower()
    if v == "transparent":
        return QColor(0, 0, 0, 0)
    if v.startswith("#"):
        h = v[1:]
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) not in (6, 8) or not re.fullmatch(r"[0-9a-f]+", h):
            raise ValueError(f"not a colour: {value!r}")
        r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
        a = int(h[6:8], 16) if len(h) == 8 else 255
        return QColor(r, g, b, a)
    m = re.fullmatch(r"(rgba?|hsla?)\((.*)\)", v)
    if not m:
        raise ValueError(f"not a colour: {value!r}")
    parts = [p for p in re.split(r"[\s,/]+", m.group(2)) if p]
    if len(parts) not in (3, 4):
        raise ValueError(f"not a colour: {value!r}")

    def alpha(p: str) -> float:
        return float(p[:-1]) / 100 if p.endswith("%") else float(p)

    a = alpha(parts[3]) if len(parts) == 4 else 1.0
    if m.group(1).startswith("rgb"):

        def channel(p: str) -> float:
            return float(p[:-1]) * 2.55 if p.endswith("%") else float(p)

        r, g, b = (channel(p) for p in parts[:3])
        color = QColor.fromRgbF(*(min(max(c / 255, 0.0), 1.0) for c in (r, g, b)))
    else:
        hue = float(parts[0].removesuffix("deg")) % 360 / 360
        s, li = (float(p.removesuffix("%")) / 100 for p in parts[1:3])
        r, g, b = colorsys.hls_to_rgb(hue, li, s)
        color = QColor.fromRgbF(r, g, b)
    color.setAlphaF(min(max(a, 0.0), 1.0))
    return color


def parse_length(value: str, rem_px: float = REM_PX) -> int:
    """A checked theme length (0, px, rem, em) in whole pixels."""
    v = value.strip()
    if v == "0":
        return 0
    for unit, scale in (("px", 1.0), ("rem", rem_px), ("em", rem_px)):
        if v.endswith(unit):
            return round(float(v[: -len(unit)]) * scale)
    raise ValueError(f"not a length: {value!r}")


def parse_font_stack(value: str) -> list[str]:
    """`"Inter", "Avenir", sans-serif` → ["Inter", "Avenir", "sans-serif"]."""
    return [f.strip().strip('"').strip("'") for f in value.split(",") if f.strip()]


#: A theme font's family as the theme names it (lowercased) → the family Qt knows it by. A
#: theme may call `IBM Plex Sans` "Plex"; its `@font-face` makes that work on the web.
FONT_ALIASES: dict[str, str] = {}

#: Fonts already loaded, by their bytes' hash → the families in them.
_LOADED: dict[str, list[str]] = {}


def font_faces(css: str) -> list[tuple[str, str]]:
    """The `@font-face` rules the engine writes for a theme's fonts, as (family, url):
    `@font-face { font-family: "Plex"; src: url("/themes/grain/fonts/plex.woff2") …`."""
    out = []
    for block in re.findall(r"@font-face\s*\{([^}]*)\}", css):
        family = re.search(r'font-family:\s*"([^"]+)"', block)
        src = re.search(r'src:\s*url\("([^"]+)"\)', block)
        if family and src:
            out.append((family.group(1), src.group(1)))
    return out


def load_font(family: str, data: bytes) -> bool:
    """Loads a theme font's bytes into the app, so `family` (the theme's name for it) picks it.
    False if Qt can't read it."""
    key = hashlib.sha256(data).hexdigest()
    families = _LOADED.get(key)
    if families is None:
        font_id = QFontDatabase.addApplicationFontFromData(data)
        if font_id < 0:
            return False
        families = QFontDatabase.applicationFontFamilies(font_id)
        _LOADED[key] = families
    if not families:
        return False
    if family.lower() not in {f.lower() for f in families}:
        FONT_ALIASES[family.lower()] = families[0]
    return True


def pick_font(stack: list[str], families: set[str] | None = None) -> QFont:
    """The first family in `stack` that's installed, else the first generic family's kind."""
    if families is None:
        families = set(QFontDatabase.families())
    lower = {f.lower(): f for f in families}
    for name in stack:
        if name.lower() in FONT_ALIASES:
            return QFont(FONT_ALIASES[name.lower()])
        if name.lower() in GENERIC_FONTS:
            hint = GENERIC_FONTS[name.lower()]
            if hint == QFont.StyleHint.Monospace:
                font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
                font.setStyleHint(QFont.StyleHint.Monospace)
                font.setFixedPitch(True)
                return font
            font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
            font.setStyleHint(hint)
            return font
        if name.lower() in lower:
            return QFont(lower[name.lower()])
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)


# ---- sources ----


def vars_from_css(css: str) -> dict[str, str]:
    """The `--cw-*` variables from the engine's `/themes/<id>.css` (its first `:root` block)."""
    m = re.search(r":root\s*\{(.*?)\}", css, re.S)
    if not m:
        raise ValueError("no :root block in the theme's stylesheet")
    out = {}
    for name, value in re.findall(r"(--cw-[a-z0-9-]+)\s*:\s*([^;]+);", m.group(1)):
        out[name] = value.strip()
    return out


def vars_from_toml(text: str) -> dict[str, str]:
    """The variables a theme file sets itself (no base filled in). For the built-ins."""
    raw = tomllib.loads(text)
    out = {}
    for table in ("colors", "radii", "spacing"):
        for key, value in raw.get(table, {}).items():
            var = token_var(table, key)
            if var:
                out[var] = str(value)
    for key, stack in raw.get("fonts", {}).items():
        var = token_var("fonts", key)
        if var:
            out[var] = ", ".join(f'"{f}"' if f not in GENERIC_FONTS else f for f in stack)
    return out


def builtin_vars(theme_id: str) -> dict[str, str]:
    """A built-in theme's variables, from the copy shipped with the booth."""
    if theme_id not in BUILTINS:
        raise KeyError(theme_id)
    text = resources.files("castwright_booth.themes").joinpath(f"{theme_id}.cwtheme.toml")
    return vars_from_toml(text.read_text(encoding="utf-8"))


def builtin_base(theme_id: str) -> str:
    text = resources.files("castwright_booth.themes").joinpath(f"{theme_id}.cwtheme.toml")
    return tomllib.loads(text.read_text(encoding="utf-8"))["base"]


# ---- the theme on Qt ----


@dataclass(frozen=True)
class QtTheme:
    """A theme resolved for Qt: every token as a Qt value. The on-stream colours are here too
    (the booth's own badges can wear `twitch` and `youtube`); the overlay font isn't, as no
    booth widget uses it."""

    colors: dict[str, QColor]
    font: QFont
    mono_font: QFont
    radius: int
    radius_control: int
    gap: int
    pad: int
    dark: bool

    @classmethod
    def from_vars(cls, vars: dict[str, str], *, base: str | None = None) -> QtTheme:
        """From `--cw-*` variables. Any the theme leaves out come from its base built-in."""
        if base is None:
            base = "light" if _is_light(vars.get("--cw-bg")) else "dark"
        full = builtin_vars(base)
        full.update(vars)
        colors = {k: parse_color(full[f"--cw-{k}"]) for k in COLORS}
        return cls(
            colors=colors,
            font=pick_font(parse_font_stack(full["--cw-font"])),
            mono_font=pick_font(parse_font_stack(full["--cw-font-mono"])),
            radius=parse_length(full["--cw-radius"]),
            radius_control=parse_length(full["--cw-radius-control"]),
            gap=parse_length(full["--cw-gap"]),
            pad=parse_length(full["--cw-pad"]),
            dark=base == "dark",
        )

    @classmethod
    def builtin(cls, theme_id: str) -> QtTheme:
        return cls.from_vars(builtin_vars(theme_id), base=builtin_base(theme_id))

    @classmethod
    def from_css(cls, css: str) -> QtTheme:
        """From the engine's `/themes/<id>.css`, which names its base in `color-scheme`."""
        m = re.search(r"color-scheme:\s*(dark|light)", css)
        return cls.from_vars(vars_from_css(css), base=m.group(1) if m else None)

    def palette(self) -> QPalette:
        c = self.colors
        p = QPalette()
        role = QPalette.ColorRole
        for r, key in (
            (role.Window, "bg"),
            (role.WindowText, "fg"),
            (role.Base, "panel"),
            (role.AlternateBase, "control-bg"),
            (role.Text, "fg"),
            (role.Button, "control-bg"),
            (role.ButtonText, "fg"),
            (role.Highlight, "accent"),
            (role.HighlightedText, "bg"),
            (role.PlaceholderText, "muted"),
            (role.ToolTipBase, "panel"),
            (role.ToolTipText, "fg"),
            (role.Link, "accent"),
            (role.Mid, "border"),
            (role.Dark, "border"),
            (role.Light, "control-hover"),
            (role.BrightText, "on-live"),
        ):
            p.setColor(r, c[key])
        muted = c["muted"]
        for r in (role.WindowText, role.Text, role.ButtonText):
            p.setColor(QPalette.ColorGroup.Disabled, r, muted)
        return p

    def stylesheet(self) -> str:
        """Qt style sheet for the booth's widgets. Widgets opt into roles with the dynamic
        property `cwRole` (`live`, `danger`, `accent`, `muted`, `panel`)."""

        def q(key: str) -> str:
            c = self.colors[key]
            return f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()})"

        rc, r = self.radius_control, self.radius
        return f"""
QWidget {{ color: {q("fg")}; }}
QMainWindow, QDialog {{ background: {q("bg")}; }}
QMainWindow::separator {{ background: {q("bg")}; width: {self.gap}px; height: {self.gap}px; }}
QDockWidget {{ titlebar-close-icon: none; }}
QDockWidget::title {{ background: {q("panel")}; color: {q("muted")}; padding: 4px {self.pad}px;
  border-top-left-radius: {r}px; border-top-right-radius: {r}px; }}
QDockWidget > QWidget, [cwRole="panel"] {{ background: {q("panel")}; }}
QTabBar::tab {{ background: {q("bg")}; color: {q("muted")}; padding: 4px 10px;
  border: 1px solid {q("border")}; border-bottom: none;
  border-top-left-radius: {rc}px; border-top-right-radius: {rc}px; }}
QTabBar::tab:selected {{ background: {q("panel")}; color: {q("fg")}; }}
QPushButton, QToolButton, QComboBox {{ background: {q("control-bg")}; color: {q("fg")};
  border: 1px solid {q("control-border")}; border-radius: {rc}px; padding: 4px 10px;
  min-height: 22px; }}
QPushButton:hover, QToolButton:hover, QComboBox:hover {{ background: {q("control-hover")}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {q("muted")}; }}
QPushButton:checked, QToolButton:checked {{ background: {q("accent-soft")};
  border-color: {q("accent")}; }}
QPushButton[cwRole="accent"], QToolButton[cwRole="accent"] {{ background: {q("accent-soft")};
  border-color: {q("accent")}; }}
QPushButton[cwRole="danger"], QToolButton[cwRole="danger"] {{ background: {q("danger-soft")};
  border-color: {q("danger")}; color: {q("danger")}; }}
QPushButton[cwRole="live"] {{ background: {q("live")}; border-color: {q("live-deep")};
  color: {q("on-live")}; font-weight: bold; }}
QPushButton[cwRole="live"]:hover {{ background: {q("live-deep")}; }}
QLabel[cwRole="muted"] {{ color: {q("muted")}; }}
QLabel[cwRole="danger"] {{ color: {q("danger")}; }}
QLabel[cwRole="warning"] {{ color: {q("warning")}; }}
QFrame[cwRole="ads"], QWidget[cwRole="ads"] {{ background: {q("warning-soft")};
  border: 2px solid {q("warning-border")}; border-radius: {r}px; }}
QFrame[cwRole="ads"] QLabel, QWidget[cwRole="ads"] QLabel {{ border: none;
  background: transparent; }}
QFrame[cwRole="lost"], QWidget[cwRole="lost"],
QWidget[cwRole="muted-talking"] {{ background: {q("danger-soft")};
  border: 2px solid {q("danger")}; border-radius: {r}px; }}
QFrame[cwRole="lost"] QLabel, QWidget[cwRole="lost"] QLabel,
QWidget[cwRole="muted-talking"] QLabel {{ border: none; background: transparent; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
  background: {q("bg")}; color: {q("fg")}; border: 1px solid {q("control-border")};
  border-radius: {rc}px; padding: 3px 6px;
  selection-background-color: {q("accent")}; selection-color: {q("bg")}; }}
QSlider::groove:horizontal {{ background: {q("track")}; height: 6px; border-radius: 3px; }}
QSlider::handle:horizontal {{ background: {q("accent")}; width: 14px; margin: -5px 0;
  border-radius: 7px; }}
QToolTip {{ background: {q("panel")}; color: {q("fg")}; border: 1px solid {q("border")}; }}
QMenu {{ background: {q("panel")}; border: 1px solid {q("border")}; }}
QMenu::item:selected {{ background: {q("accent-soft")}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: {q("control-border")}; border-radius: 4px;
  min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
""".strip()

    def apply(self, app) -> None:
        """Theme a whole QApplication."""
        app.setPalette(self.palette())
        app.setFont(self.font)
        app.setStyleSheet(self.stylesheet())
        # For what the palette has no slot for: the panels' meters and health pills.
        app.setProperty("cwTheme", self)


def _is_light(bg: str | None) -> bool:
    if not bg:
        return False
    try:
        return parse_color(bg).lightnessF() > 0.5
    except ValueError:
        return False
