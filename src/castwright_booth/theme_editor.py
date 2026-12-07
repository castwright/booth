"""The theme token editor (castwright/booth#7): colours, fonts, radii and spacing, previewed live
as they change and saved on the engine as a user theme.

A port of the Tauri desk's `themes/editor.ts`. Every preview goes through the engine's checker
(`themes.check`) first, so what the editor shows is exactly what the theme file will do, and a
value the checker refuses is explained rather than applied.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .theme import ON_STREAM, parse_color
from .themes_ui import BoothThemes, theme_id

PREVIEW_DELAY_MS = 250

COLOR_HINT = "#hex, rgb(), hsl() or transparent"
FONT_HINT = "Installed fonts, comma-separated, ending in a generic one such as sans-serif"
LENGTH_HINT = "px up to 64, or rem / em up to 4"

#: The editor's groups: (title, hint, which tokens). The booth's own tokens by table, then the
#: ones that style what goes on stream, together.
GROUPS: tuple[tuple[str, str, Callable[[str, str], bool]], ...] = (
    ("Colours", COLOR_HINT, lambda t, k: t == "colors" and (t, k) not in ON_STREAM),
    ("Fonts", FONT_HINT, lambda t, k: t == "fonts" and (t, k) not in ON_STREAM),
    ("Corners", LENGTH_HINT, lambda t, k: t == "radii"),
    ("Spacing", LENGTH_HINT, lambda t, k: t == "spacing"),
    (
        "On stream",
        "What overlays wear, and the Twitch and YouTube badges. Colours as above; "
        "leave the overlay font empty to use the ui font.",
        lambda t, k: (t, k) in ON_STREAM,
    ),
)


# ---- the editor's file ----


@dataclass
class Draft:
    id: str
    name: str
    author: str = ""
    version: str = "1.0.0"
    license: str = "CC-BY-4.0"
    description: str = ""
    base: str = "dark"
    css: str = ""
    #: Token values by table and key. Fonts as a comma-separated list.
    tokens: dict[str, dict[str, str]] = field(
        default_factory=lambda: {"colors": {}, "fonts": {}, "radii": {}, "spacing": {}}
    )


def toml_string(s: str) -> str:
    """A TOML basic string."""

    def esc(m: re.Match[str]) -> str:
        c = m.group(0)
        if c == "\\":
            return "\\\\"
        if c == '"':
            return '\\"'
        if c == "\n":
            return "\\n"
        if c == "\t":
            return "\\t"
        return f"\\u{ord(c):04x}"

    return '"' + re.sub(r'[\\"\x00-\x1f\x7f]', esc, s) + '"'


def font_list(stack: str) -> list[str]:
    """`"IBM Plex Sans", sans-serif` → `["IBM Plex Sans", "sans-serif"]`."""
    out = []
    for f in stack.split(","):
        f = re.sub(r"^[\"']|[\"']$", "", f.strip()).strip()
        if f:
            out.append(f)
    return out


def draft_to_toml(d: Draft) -> str:
    """The draft as a `.cwtheme.toml`. Empty token values are left out (the base supplies them).
    The same file the Tauri desk's `draftToToml` writes."""
    lines = [
        f"name = {toml_string(d.name)}",
        f"author = {toml_string(d.author)}",
        f"version = {toml_string(d.version)}",
        f"license = {toml_string(d.license)}",
    ]
    if d.description.strip():
        lines.append(f"description = {toml_string(d.description)}")
    lines.append(f"base = {toml_string(d.base)}")
    if d.css.strip():
        lines.append(f"css = {toml_string(d.css.strip())}")
    for table in ("colors", "fonts", "radii", "spacing"):
        entries = [(k, v) for k, v in d.tokens.get(table, {}).items() if v.strip()]
        if not entries:
            continue
        lines += ["", f"[{table}]"]
        for k, v in entries:
            if table == "fonts":
                value = "[" + ", ".join(toml_string(f) for f in font_list(v)) + "]"
            else:
                value = toml_string(v.strip())
            lines.append(f"{k} = {value}")
    return "\n".join(lines) + "\n"


def draft_from(t: dict[str, Any], copy: bool) -> Draft:
    """A draft to start the editor from (a `themes.get` answer): the theme's every value, under
    a new name unless it's a user theme being edited in place."""
    tokens: dict[str, dict[str, str]] = {"colors": {}, "fonts": {}, "radii": {}, "spacing": {}}
    vars_ = t.get("vars") or {}
    for k in t.get("tokens") or []:
        v = vars_.get(k["var"], "")
        tokens.setdefault(k["table"], {})[k["key"]] = (
            ", ".join(font_list(v)) if k["table"] == "fonts" else v
        )
    fonts = tokens.get("fonts", {})
    if "overlay" in fonts:
        # The engine fills the overlay font in from `ui` when a theme leaves it out. Written
        # out, it would stop following `ui`, so it stays empty unless the theme set its own.
        own = t.get("own")
        unset = isinstance(own, dict) and "--cw-font-overlay" not in own
        if unset or font_list(fonts["overlay"]) == font_list(fonts.get("ui", "")):
            fonts["overlay"] = ""
    name = f"{t.get('name') or t['id']} copy" if copy else (t.get("name") or t["id"])
    return Draft(
        id=theme_id(name) if copy else t["id"],
        name=name,
        author="" if copy else t.get("author") or "",
        version="1.0.0" if copy else t.get("version") or "1.0.0",
        license="CC-BY-4.0" if copy else t.get("license") or "CC-BY-4.0",
        description="" if copy else t.get("description") or "",
        base="light" if t.get("base") == "light" else "dark",
        css=t.get("css") or "",
        tokens=tokens,
    )


def css_hex(c: QColor) -> str:
    """A QColor as CSS hex: `#rrggbb`, or `#rrggbbaa` (alpha last, unlike Qt) if it isn't
    opaque."""
    s = f"#{c.red():02x}{c.green():02x}{c.blue():02x}"
    return s if c.alpha() == 255 else s + f"{c.alpha():02x}"


# ---- the dialog ----


class ColorField(QWidget):
    """A swatch that opens a colour picker, next to the value as text."""

    def __init__(self, key: str, value: str, changed: Callable[[str], None]):
        super().__init__()
        self.key = key
        self._changed = changed
        self.swatch = QToolButton()
        self.swatch.setFixedSize(26, 22)
        self.swatch.setToolTip(f"Pick {key}")
        self.swatch.clicked.connect(self.pick)
        self.text = QLineEdit(value)
        self.text.setPlaceholderText("from the base theme")
        self.text.textEdited.connect(self._typed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.swatch)
        row.addWidget(self.text, 1)
        self._show(value)

    def color(self) -> QColor | None:
        try:
            return parse_color(self.text.text())
        except ValueError:
            return None

    def _show(self, value: str) -> None:
        c = self.color()
        if c is None:
            self.swatch.setStyleSheet("")
            return
        rgba = f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()})"
        self.swatch.setStyleSheet(f"QToolButton {{ background: {rgba}; }}")

    def _typed(self, v: str) -> None:
        self._show(v)
        self._changed(v)

    def pick(self) -> None:
        c = QColorDialog.getColor(
            self.color() or QColor("#000000"),
            self,
            f"Pick {self.key}",
            QColorDialog.ColorDialogOption.ShowAlphaChannel,
        )
        if c.isValid():
            self.set_color(c)

    def set_color(self, c: QColor) -> None:
        v = css_hex(c)
        self.text.setText(v)
        self._typed(v)


class ThemeEditor(QDialog):
    """Edits a draft. Each change is checked by the engine and previewed on the whole booth;
    Save installs it. The caller puts the old look back if it's cancelled."""

    def __init__(
        self,
        themes: BoothThemes,
        engine: Any,
        draft: Draft,
        in_place: bool,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.themes = themes
        self.engine = engine
        self.draft = draft
        self.in_place = in_place
        self.saved_id: str | None = None
        self._id_touched = in_place
        self._seq = 0
        self.fields: dict[tuple[str, str], QWidget] = {}
        self.setWindowTitle(f"Edit {draft.name}" if in_place else "New theme")

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(PREVIEW_DELAY_MS)
        self._timer.timeout.connect(self.preview)

        # The file's own details.
        self.name = QLineEdit(draft.name)
        self.name.textEdited.connect(self._named)
        self.id = QLineEdit(draft.id)
        self.id.setReadOnly(in_place)
        self.id.textEdited.connect(self._id_edited)
        self.author = self._meta(draft.author, "author", "Your name")
        self.version = self._meta(draft.version, "version")
        self.license = self._meta(draft.license, "license", "CC-BY-4.0")
        self.description = self._meta(draft.description, "description", "Optional")
        self.base = QComboBox()
        self.base.addItem("Dark", "dark")
        self.base.addItem("Light", "light")
        self.base.setCurrentIndex(1 if draft.base == "light" else 0)
        self.base.currentIndexChanged.connect(self._based)
        meta = QFormLayout()
        meta.addRow("Name", self.name)
        meta.addRow("File name", self.id)
        meta.addRow("Author", self.author)
        meta.addRow("Version", self.version)
        meta.addRow("Licence", self.license)
        meta.addRow("Base", self.base)
        meta.addRow("Description", self.description)

        body = QWidget()
        col = QVBoxLayout(body)
        col.addLayout(meta)
        self.groups: dict[str, QGroupBox] = {}
        every = [(t, k, v) for t, keys in draft.tokens.items() for k, v in keys.items()]
        for title, hint, wanted in GROUPS:
            mine = [(t, k, v) for t, k, v in every if wanted(t, k)]
            if not mine:
                continue
            box = QGroupBox(title)
            self.groups[title] = box
            grid = QGridLayout(box)
            tip = QLabel(hint)
            tip.setProperty("cwRole", "muted")
            tip.setWordWrap(True)
            grid.addWidget(tip, 0, 0, 1, 4)
            for i, (table, key, value) in enumerate(mine):
                w = self._token(table, key, value)
                self.fields[(table, key)] = w
                r, c = divmod(i, 2)
                # Among the on-stream colours, the font says it's one.
                label = f"{key} font" if table == "fonts" and title == "On stream" else key
                grid.addWidget(QLabel(label), r + 1, c * 2)
                grid.addWidget(w, r + 1, c * 2 + 1)
            col.addWidget(box)
        if draft.css.strip():
            # Kept as written so the file still works on web pages; it has no meaning in Qt.
            css_box = QGroupBox("Extra CSS (web pages only; the booth ignores it)")
            self.css = QPlainTextEdit(draft.css)
            self.css.textChanged.connect(self._css)
            QVBoxLayout(css_box).addWidget(self.css)
            col.addWidget(css_box)
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)

        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setProperty("cwRole", "muted")
        self.save = QPushButton("Save" if in_place else "Save as a new theme")
        self.save.setProperty("cwRole", "accent")
        self.save.setDefault(True)
        self.save.clicked.connect(self.save_theme)
        back = QPushButton("Cancel")
        back.clicked.connect(self.reject)
        foot = QHBoxLayout()
        foot.addStretch(1)
        foot.addWidget(back)
        foot.addWidget(self.save)

        outer = QVBoxLayout(self)
        outer.addWidget(scroll, 1)
        outer.addWidget(self.problems)
        outer.addLayout(foot)
        self.resize(640, 720)
        self.preview()

    # ---- fields ----

    def _meta(self, value: str, attr: str, placeholder: str = "") -> QLineEdit:
        e = QLineEdit(value)
        e.setPlaceholderText(placeholder)

        def set_value(v: str) -> None:
            setattr(self.draft, attr, v)
            self.changed()

        e.textEdited.connect(set_value)
        return e

    def _token(self, table: str, key: str, value: str) -> QWidget:
        def set_value(v: str) -> None:
            self.draft.tokens[table][key] = v
            self.changed()

        if table == "colors":
            return ColorField(key, value, set_value)
        e = QLineEdit(value)
        if (table, key) == ("fonts", "overlay"):
            e.setPlaceholderText("the ui font")
        e.textEdited.connect(set_value)
        return e

    def _named(self, v: str) -> None:
        self.draft.name = v
        if not self._id_touched:
            self.draft.id = theme_id(v)
            self.id.setText(self.draft.id)
        self.changed()

    def _id_edited(self, v: str) -> None:
        self.draft.id = v.strip()
        self._id_touched = True

    def _based(self, _i: int) -> None:
        self.draft.base = self.base.currentData()
        self.changed()

    def _css(self) -> None:
        self.draft.css = self.css.toPlainText()
        self.changed()

    def changed(self) -> None:
        self._timer.start()

    # ---- the engine ----

    def text(self) -> str:
        return draft_to_toml(self.draft)

    def preview(self) -> None:
        """Checks the draft and, if it's good, shows it on the whole booth."""
        self._timer.stop()
        self._seq += 1
        mine = self._seq

        def checked(r: Any) -> None:
            if mine != self._seq:
                return
            if isinstance(r, dict) and r.get("ok"):
                self.problems.setText("")
                self.themes.preview(self.draft.id, r.get("stylesheet"))
                self.save.setEnabled(True)
            else:
                problems = (r or {}).get("problems") or ["the engine refused it"]
                self.problems.setText(
                    "Not previewed until this is fixed:\n• " + "\n• ".join(problems)
                )
                self.save.setEnabled(False)

        def failed(e: Any) -> None:
            if mine == self._seq:
                self.problems.setText(str(e))

        self.engine.call(
            "themes.check", {"id": self.draft.id, "text": self.text()}, ok=checked, err=failed
        )

    def confirm(self, question: str) -> bool:
        """Asks yes or no. Its own method so tests can answer."""
        return QMessageBox.question(self, "Theme", question) == QMessageBox.StandardButton.Yes

    def save_theme(self) -> None:
        """Installs the draft. A new theme never quietly replaces one that's there."""
        self._timer.stop()
        tid = self.draft.id
        if not tid:
            self.problems.setText("Give it a file name.")
            return
        text = self.text()

        def install(replace: bool) -> None:
            self.save.setEnabled(False)

            def done(_r: Any) -> None:
                self.saved_id = tid
                self.accept()

            def failed(e: Any) -> None:
                self.save.setEnabled(True)
                self.problems.setText(str(e))

            self.engine.call(
                "themes.install",
                {"id": tid, "text": text, "replace": replace},
                ok=done,
                err=failed,
            )

        def checked(r: Any) -> None:
            if not isinstance(r, dict) or not r.get("ok"):
                problems = (r or {}).get("problems") or ["the engine refused it"]
                self.problems.setText("Can't save it yet:\n• " + "\n• ".join(problems))
                return
            if (
                r.get("exists")
                and not self.in_place
                and not self.confirm(f"There's already a theme “{tid}”. Replace it?")
            ):
                return
            install(bool(r.get("exists")))

        self.engine.call(
            "themes.check",
            {"id": tid, "text": text},
            ok=checked,
            err=lambda e: self.problems.setText(str(e)),
        )
