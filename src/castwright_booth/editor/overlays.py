"""The Overlay picker (castwright/booth#42): the engine's overlay pages as browser sources.

The engine lists its pages at ``GET /overlays`` (castwright/castwright#222), each with a path
and options (``int``, ``choice``, ``flag``, ``text``). The picker draws a form from them, so a
new page shows up here with no booth change. Its URL is ``path?token=<overlay token>&<options>``,
leaving out options at their default.

**The overlay token** (castwright#215) is read-only: a leaked overlay URL can't switch scenes or
go live. The booth never types, shows or logs it. It comes from, in order:

1. ``GET /overlay-token`` (castwright#275), which hands it to API-token clients;
2. where the engine keeps it, when the booth runs on the engine's machine:
   ``CASTWRIGHT_OVERLAY_TOKEN``, ``CASTWRIGHT_OVERLAY_TOKEN_FILE``, or ``overlay-token`` beside
   the API token under ``$XDG_STATE_HOME/castwright``;
3. one pasted earlier into the picker's hidden field, kept in the keyring per engine.

Each candidate is checked against the engine (``GET /overlays`` with it as the bearer) before
it's used, and the API token itself is never used in its place.

The preview is a small Qt WebEngine view on an off-the-record profile, made when the dialog
opens and deleted with it, so no Chromium page outlives the picker (booth#33).
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..connection import KEYRING_SERVICE

_log = logging.getLogger(__name__)

#: The keyring service a pasted overlay token is kept under, keyed by the engine's URL.
OVERLAY_KEYRING_SERVICE = f"{KEYRING_SERVICE}-overlay"
#: How long the form waits after a change before it checks the page and reloads the preview.
CHECK_DELAY_MS = 400
#: The preview's width; the page is laid out at the browser source's size and zoomed to fit.
PREVIEW_WIDTH = 480
#: What the copied URL warns about.
COPY_NOTE = (
    "The copied URL carries the overlay token. Anyone with it can read your stream events "
    "(not change anything), so paste it only where you'd paste a password."
)


# ---- the index ----


@dataclass(frozen=True)
class Option:
    """One option of a page, as ``GET /overlays`` describes it. ``default`` is written the way
    it goes in the URL."""

    name: str
    #: ``int``, ``choice``, ``flag`` or ``text``.
    type: str
    default: str
    label: str
    help: str = ""
    #: ``int``: the range. ``text``: ``max`` is the most characters.
    min: int | None = None
    max: int | None = None
    #: ``choice``: what it may be.
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Page:
    name: str
    path: str
    title: str
    description: str
    options: tuple[Option, ...]


TYPES = ("int", "choice", "flag", "text")


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def parse_index(value: Any) -> list[Page]:
    """The pages in a ``GET /overlays`` answer. Anything it can't read is skipped, and an option
    of a type this booth doesn't know is left out (the engine fills in its default)."""
    pages: list[Page] = []
    raw = value.get("overlays") if isinstance(value, dict) else None
    for p in raw if isinstance(raw, list) else []:
        if not isinstance(p, dict) or not isinstance(p.get("name"), str):
            continue
        path = p.get("path")
        if not isinstance(path, str) or not path.startswith("/"):
            path = f"/overlays/{p['name']}"
        opts: list[Option] = []
        for o in p.get("options") or []:
            if not isinstance(o, dict) or not isinstance(o.get("name"), str):
                continue
            if o.get("type") not in TYPES:
                continue
            choices = tuple(str(c) for c in o.get("choices") or [] if isinstance(c, str))
            if o["type"] == "choice" and not choices:
                continue
            opts.append(
                Option(
                    name=o["name"],
                    type=o["type"],
                    default=str(o.get("default") if o.get("default") is not None else ""),
                    label=str(o.get("label") or o["name"]),
                    help=str(o.get("help") or ""),
                    min=_int(o.get("min")),
                    max=_int(o.get("max")),
                    choices=choices,
                )
            )
        pages.append(
            Page(
                name=p["name"],
                path=path,
                title=str(p.get("title") or p["name"]),
                description=str(p.get("description") or ""),
                options=tuple(opts),
            )
        )
    return pages


# ---- building the URL ----


def option_text(opt: Option, value: Any) -> str:
    """A form value as it goes in the URL: an int clamped to its range, a flag as ``on`` or
    ``off``, a choice that must be one of them (else the default), text cut to its length."""
    if opt.type == "int":
        try:
            n = int(value)
        except (TypeError, ValueError):
            return opt.default
        if opt.min is not None:
            n = max(opt.min, n)
        if opt.max is not None:
            n = min(opt.max, n)
        return str(n)
    if opt.type == "flag":
        if isinstance(value, str):
            return "on" if value.lower() in ("on", "1", "true", "yes") else "off"
        return "on" if value else "off"
    if opt.type == "choice":
        return str(value) if str(value) in opt.choices else opt.default
    text = "" if value is None else str(value)
    return text[: opt.max] if opt.max is not None else text


def query(page: Page, values: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The options that differ from their defaults, in the page's order."""
    out = []
    for opt in page.options:
        if opt.name not in values:
            continue
        text = option_text(opt, values[opt.name])
        if text != opt.default:
            out.append((opt.name, text))
    return out


def page_path(page: Page, values: Mapping[str, Any]) -> str:
    """The page's path and options, without the token."""
    q = urlencode(query(page, values))
    return f"{page.path}?{q}" if q else page.path


def page_url(base: str, page: Page, values: Mapping[str, Any], token: str) -> str:
    """The URL a browser source loads: the engine, the page, the token first, then options."""
    q = urlencode([("token", token), *query(page, values)])
    return f"{base.rstrip('/')}{page.path}?{q}"


def redact(text: str, *tokens: str) -> str:
    """``text`` with each token replaced, for anything that might be logged or shown."""
    for t in tokens:
        if t:
            text = text.replace(t, "…")
    return text


# ---- the overlay token ----


def local_token(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> str | None:
    """The overlay token where an engine on this machine keeps it, as the engine reads it
    (``castwright_engine::api_token`` and ``castwright_core::paths``), or None. Never makes
    one. On macOS a new engine keeps it in ``~/Library/Application Support/castwright``; an
    older one in ``~/.local/state/castwright``, which it keeps using while it exists."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    t = (env.get("CASTWRIGHT_OVERLAY_TOKEN") or "").strip()
    if t:
        return t
    paths: list[Path] = []
    if env.get("CASTWRIGHT_OVERLAY_TOKEN_FILE"):
        paths.append(Path(env["CASTWRIGHT_OVERLAY_TOKEN_FILE"]))
    if os.name == "nt":
        if env.get("LOCALAPPDATA"):
            paths.append(Path(env["LOCALAPPDATA"]) / "castwright" / "overlay-token")
    else:
        state = env.get("XDG_STATE_HOME")
        if state:
            paths.append(Path(state) / "castwright" / "overlay-token")
        h = home if home is not None else (Path(env["HOME"]) if env.get("HOME") else None)
        if h is not None:
            if platform == "darwin":
                paths.append(h / "Library" / "Application Support" / "castwright" / "overlay-token")
            paths.append(h / ".local" / "state" / "castwright" / "overlay-token")
    for p in paths:
        try:
            t = p.read_text().strip()
        except OSError:
            continue
        if t:
            return t
    return None


class OverlayTokens:
    """Finds the engine's overlay token and remembers it while the booth runs."""

    def __init__(
        self,
        engine: Any,
        keyring_module: Any = None,
        env: Mapping[str, str] | None = None,
        home: Path | None = None,
    ) -> None:
        self.engine = engine
        self._keyring = keyring_module
        self._env = env
        self._home = home
        self._cache: dict[str, str] = {}
        #: Where the token came from: ``engine``, ``local`` or ``pasted``. None until found.
        self.source: str | None = None

    @property
    def keyring(self) -> Any:
        if self._keyring is None:
            import keyring

            self._keyring = keyring
        return self._keyring

    @property
    def _url(self) -> str:
        return self.engine.conn.url

    def cached(self) -> str | None:
        return self._cache.get(self._url)

    def find(self, done: Callable[[str | None], None]) -> None:
        """Calls ``done`` with the overlay token, or None when no way to get it worked."""
        if self.cached():
            done(self.cached())
            return

        def from_engine(result: Any) -> None:
            t = result.get("token") if isinstance(result, dict) else None
            if isinstance(t, str) and t.strip():
                self._check(t.strip(), "engine", done, after_local)
            else:
                after_engine()

        def after_engine(_why: str = "") -> None:
            t = local_token(self._env, self._home)
            if t:
                self._check(t, "local", done, after_local)
            else:
                after_local()

        def after_local() -> None:
            t = self._stored()
            if t:
                self._check(t, "pasted", done, lambda: done(None))
            else:
                done(None)

        self.engine.http("GET", "/overlay-token", ok=from_engine, err=after_engine)

    def _stored(self) -> str | None:
        try:
            return self.keyring.get_password(OVERLAY_KEYRING_SERVICE, self._url) or None
        except Exception as e:
            _log.info("couldn't read the overlay token from the keyring: %s", type(e).__name__)
            return None

    def _check(
        self,
        token: str,
        source: str,
        found: Callable[[str | None], None],
        refused: Callable[[], None],
    ) -> None:
        """Uses ``token`` if the engine takes it, else moves on. The API token never stands in
        for it: that would put full control in a browser source's URL."""
        if token == self.engine.conn.token:
            refused()
            return

        def ok(_r: Any) -> None:
            self._cache[self._url] = token
            self.source = source
            _log.info("overlay token found (%s)", source)
            found(token)

        def err(_why: str) -> None:
            _log.info("an overlay token from %s didn't work on this engine", source)
            refused()

        self.engine.http("GET", "/overlays", ok=ok, err=err, bearer=token)

    def use_pasted(self, token: str, done: Callable[[bool, str], None]) -> None:
        """Checks a pasted token and keeps it in the keyring if the engine takes it.
        ``done(ok, why)``; ``why`` never holds the token."""
        token = token.strip()
        if not token:
            done(False, "Paste the token first.")
            return
        if token == self.engine.conn.token:
            done(False, "That's the API token, which controls everything. Use the overlay token.")
            return

        def found(t: str | None) -> None:
            try:
                self.keyring.set_password(OVERLAY_KEYRING_SERVICE, self._url, token)
            except Exception as e:
                done(True, f"It works, but the keyring couldn't keep it ({type(e).__name__}).")
                return
            done(True, "")

        self._check(token, "pasted", found, lambda: done(False, "The engine didn't take it."))


# ---- the preview ----


def web_preview(parent: QWidget) -> QWidget:
    """A Qt WebEngine view on an off-the-record profile of its own: nothing it loads (the
    token in its URL included) is written to disk. :func:`drop_preview` frees both."""
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
    from PySide6.QtWebEngineWidgets import QWebEngineView

    profile = QWebEngineProfile(parent)  # no name: off the record
    view = QWebEngineView(parent)
    page = QWebEnginePage(profile, view)
    page.setBackgroundColor(QColor("#1b1b1b"))
    view.setPage(page)
    view._cw_profile = profile  # type: ignore[attr-defined]
    return view


def drop_preview(view: QWidget) -> None:
    """Deletes the preview now: its page before its profile, as Qt WebEngine needs."""
    from shiboken6 import Shiboken

    profile = getattr(view, "_cw_profile", None)
    view.setParent(None)
    if Shiboken.isValid(view):
        Shiboken.delete(view)
    if profile is not None and Shiboken.isValid(profile):
        Shiboken.delete(profile)


PreviewFactory = Callable[[QWidget], QWidget]


# ---- the dialog ----


class OverlayDialog(QDialog):
    """Pick an overlay page, set its options, preview it, and add it or copy its URL.

    When accepted, :attr:`choice` is ``(name, values)`` for a new browser source.
    """

    def __init__(
        self,
        engine: Any,
        tokens: OverlayTokens,
        parent: QWidget | None = None,
        preview_factory: PreviewFactory | None = web_preview,
        drop: Callable[[QWidget], None] = drop_preview,
        select: tuple[str, Mapping[str, Any]] | None = None,
        can_add: bool = True,
    ) -> None:
        """``select`` opens on that page (by name) with those option values filled in, as the
        totals panel's goals do. Without ``can_add`` (no scene open to add it to), only Copy
        URL is offered."""
        super().__init__(parent)
        self.setWindowTitle("Add an overlay")
        self.setMinimumWidth(820)
        self.engine = engine
        self.tokens = tokens
        self.pages: list[Page] = []
        self.inputs: dict[str, QWidget] = {}
        self.token: str | None = None
        self.choice: tuple[str, dict[str, Any]] | None = None
        #: The last check of the page: None while it runs or before, else the engine's error
        #: ("" when the page loaded).
        self.problem: str | None = None
        self._preview_factory = preview_factory
        self._drop = drop
        self.preview: QWidget | None = None
        self._select = select
        self._can_add = can_add

        row = QHBoxLayout(self)
        left = QVBoxLayout()
        row.addLayout(left, 3)

        self.page_box = QComboBox()
        self.page_box.setAccessibleName("Overlay page")
        self.page_box.currentIndexChanged.connect(self._draw_form)
        left.addWidget(self.page_box)
        self.about = QLabel()
        self.about.setWordWrap(True)
        self.about.setProperty("cwRole", "muted")
        left.addWidget(self.about)

        self.form_box = QWidget()
        self.form = QFormLayout(self.form_box)
        self.form.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.form_box)

        size = QFormLayout()
        self.name = QLineEdit()
        self.name.setAccessibleName("Source name")
        self.width_box = QSpinBox()
        self.width_box.setRange(16, 7680)
        self.width_box.setValue(1920)
        self.width_box.setAccessibleName("Width")
        self.height_box = QSpinBox()
        self.height_box.setRange(16, 4320)
        self.height_box.setValue(1080)
        self.height_box.setAccessibleName("Height")
        size.addRow("Source name", self.name)
        wh = QHBoxLayout()
        wh.addWidget(self.width_box)
        wh.addWidget(QLabel("by"))
        wh.addWidget(self.height_box)
        size.addRow("Size", wh)
        left.addLayout(size)
        self.width_box.valueChanged.connect(self._changed)
        self.height_box.valueChanged.connect(self._changed)

        # Only when no way to get the token worked: a hidden field to paste it into once.
        self.paste_box = QWidget()
        pb = QVBoxLayout(self.paste_box)
        pb.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(
            "The booth couldn't get this engine's overlay token (castwright#275). On the "
            "engine's machine, <code>castwright-engine overlay-token</code> prints it. "
            "Paste it here once; it's kept in the keyring and never shown."
        )
        hint.setWordWrap(True)
        pb.addWidget(hint)
        pr = QHBoxLayout()
        self.paste = QLineEdit()
        self.paste.setEchoMode(QLineEdit.EchoMode.Password)
        self.paste.setPlaceholderText("Overlay token")
        self.paste.setAccessibleName("Overlay token")
        self.paste_btn = QPushButton("Use it")
        self.paste_btn.clicked.connect(self._use_pasted)
        pr.addWidget(self.paste, 1)
        pr.addWidget(self.paste_btn)
        pb.addLayout(pr)
        self.paste_box.hide()
        left.addWidget(self.paste_box)

        self.status = QLabel("Reading the engine's overlay pages…")
        self.status.setWordWrap(True)
        left.addWidget(self.status)
        left.addStretch(1)

        self.copy_note = QLabel(COPY_NOTE)
        self.copy_note.setWordWrap(True)
        self.copy_note.setProperty("cwRole", "muted")
        left.addWidget(self.copy_note)
        buttons = QHBoxLayout()
        self.copy_btn = QPushButton("Copy URL")
        self.copy_btn.setToolTip(COPY_NOTE)
        self.copy_btn.clicked.connect(self.copy_url)
        self.add_btn = QPushButton("Add")
        self.add_btn.setProperty("cwRole", "accent")
        self.add_btn.setToolTip("Make a browser source showing this page, on top of the scene")
        self.add_btn.clicked.connect(self._add)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.copy_btn)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.add_btn)
        left.addLayout(buttons)
        if not can_add:
            self.add_btn.setToolTip("Open a scene in the scene editor to add this to it")

        right = QVBoxLayout()
        row.addLayout(right, 2)
        right.addWidget(QLabel("<b>Preview</b>"))
        self.preview_host = QVBoxLayout()
        right.addLayout(self.preview_host)
        self.preview_idle = QLabel("No preview")
        self.preview_idle.setProperty("cwRole", "muted")
        self.preview_host.addWidget(self.preview_idle)
        right.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(CHECK_DELAY_MS)
        self._timer.timeout.connect(self.check)
        self.finished.connect(self._closed)

        self._refresh_buttons()
        self.engine.http("GET", "/overlays", ok=self._got_index, err=self._index_failed)
        self.tokens.find(self._got_token)

    # ---- loading ----

    def _got_index(self, value: Any) -> None:
        self.pages = parse_index(value)
        self.page_box.blockSignals(True)
        self.page_box.clear()
        for p in self.pages:
            self.page_box.addItem(p.title, p.name)
        self.page_box.blockSignals(False)
        if not self.pages:
            self.status.setText("This engine serves no overlay pages.")
        if self._select is not None:
            i = self.page_box.findData(self._select[0])
            if i >= 0:
                self.page_box.setCurrentIndex(i)
        self._draw_form()
        if self._select is not None:
            p = self.page()
            if p is not None and p.name == self._select[0]:
                self.set_values(self._select[1])
            self._select = None

    def _index_failed(self, why: str) -> None:
        self.status.setText(f"Couldn't read the engine's overlay pages: {why}")

    def _got_token(self, token: str | None) -> None:
        self.token = token
        self.paste_box.setVisible(token is None)
        self._changed()

    def _use_pasted(self) -> None:
        self.paste_btn.setEnabled(False)

        def done(ok: bool, why: str) -> None:
            self.paste_btn.setEnabled(True)
            self.paste.clear()
            if ok:
                self.paste_box.hide()
                self.token = self.tokens.cached()
                self._changed()
            if why:
                self.status.setText(why)

        self.tokens.use_pasted(self.paste.text(), done)

    # ---- the form ----

    def page(self) -> Page | None:
        i = self.page_box.currentIndex()
        return self.pages[i] if 0 <= i < len(self.pages) else None

    def _draw_form(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)
        self.inputs = {}
        p = self.page()
        self.about.setText(p.description if p else "")
        if p is None:
            self._changed()
            return
        self.name.setText(p.title)
        for opt in p.options:
            w = self._input(opt)
            w.setAccessibleName(opt.label)
            if opt.help:
                w.setToolTip(opt.help)
            self.form.addRow(opt.label, w)
            self.inputs[opt.name] = w
        self._changed()

    def _input(self, opt: Option) -> QWidget:
        if opt.type == "int":
            w = QSpinBox()
            w.setRange(
                opt.min if opt.min is not None else 0,
                opt.max if opt.max is not None else 1_000_000,
            )
            w.setValue(int(option_text(opt, opt.default)))
            w.valueChanged.connect(self._changed)
            return w
        if opt.type == "choice":
            c = QComboBox()
            for v in opt.choices:
                c.addItem(v, v)
            i = c.findData(opt.default)
            c.setCurrentIndex(max(0, i))
            c.currentIndexChanged.connect(self._changed)
            return c
        if opt.type == "flag":
            b = QCheckBox()
            b.setChecked(option_text(opt, opt.default) == "on")
            b.toggled.connect(self._changed)
            return b
        e = QLineEdit(opt.default)
        if opt.max is not None:
            e.setMaxLength(opt.max)
        e.textChanged.connect(self._changed)
        return e

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, w in self.inputs.items():
            if isinstance(w, QSpinBox):
                out[k] = w.value()
            elif isinstance(w, QComboBox):
                out[k] = w.currentData()
            elif isinstance(w, QCheckBox):
                out[k] = w.isChecked()
            elif isinstance(w, QLineEdit):
                out[k] = w.text()
        return out

    def set_values(self, values: Mapping[str, Any]) -> None:
        """Fills the form's options from ``values``; unknown names are skipped."""
        for k, v in values.items():
            w = self.inputs.get(k)
            if isinstance(w, QSpinBox):
                w.setValue(int(v))
            elif isinstance(w, QComboBox):
                i = w.findData(v)
                if i >= 0:
                    w.setCurrentIndex(i)
            elif isinstance(w, QCheckBox):
                w.setChecked(bool(v))
            elif isinstance(w, QLineEdit):
                w.setText(str(v))

    def url(self) -> str | None:
        """The page's URL with the token, or None until there's a page and a token."""
        p = self.page()
        if p is None or not self.token:
            return None
        return page_url(self.engine.conn.url, p, self.values(), self.token)

    def _changed(self, *_args: Any) -> None:
        self.problem = None
        self._refresh_buttons()
        if self.page() is not None and self.token:
            self._timer.start()

    def _refresh_buttons(self) -> None:
        ready = self.url() is not None and self.problem in (None, "")
        self.add_btn.setEnabled(ready and self._can_add)
        self.copy_btn.setEnabled(ready)

    # ---- checking and the preview ----

    def check(self) -> None:
        """Asks the engine for the page as it stands (the token as a header, not in the
        query), shows its complaint if it has one, and loads the preview if not."""
        p = self.page()
        if p is None or not self.token:
            return
        path = page_path(p, self.values())
        want = self.url()

        def ok(_r: Any) -> None:
            if self.url() != want:
                return
            self.problem = ""
            self.status.setText("")
            self._refresh_buttons()
            self._show_preview(want)

        def err(why: str) -> None:
            if self.url() != want:
                return
            self.problem = redact(why, self.token or "", self.engine.conn.token)
            self.status.setText(f"The engine won't serve it: {self.problem}")
            self._refresh_buttons()

        self.engine.http("GET", path, ok=ok, err=err, bearer=self.token)

    def _show_preview(self, url: str | None) -> None:
        if url is None or self._preview_factory is None:
            return
        if self.preview is None:
            try:
                self.preview = self._preview_factory(self)
            except Exception as e:  # a broken Qt WebEngine (a missing library on Linux)
                self._preview_factory = None
                self.preview_idle.setText(f"No preview: Qt WebEngine didn't load ({e})")
                return
            self.preview_host.removeWidget(self.preview_idle)
            self.preview_idle.hide()
            self.preview_host.addWidget(self.preview)
        w, h = self.width_box.value(), self.height_box.value()
        zoom = max(0.25, min(1.0, PREVIEW_WIDTH / w))
        self.preview.setFixedSize(round(w * zoom), round(h * zoom))
        page = getattr(self.preview, "page", None)
        if callable(page) and hasattr(page(), "setZoomFactor"):
            page().setZoomFactor(zoom)
        self.preview.setUrl(QUrl(url))

    def _closed(self, *_args: Any) -> None:
        """No Chromium page outlives the dialog."""
        self._timer.stop()
        view, self.preview = self.preview, None
        if view is not None:
            self.preview_host.removeWidget(view)
            self._drop(view)

    # ---- the buttons ----

    def copy_url(self) -> None:
        url = self.url()
        if url is None:
            return
        QGuiApplication.clipboard().setText(url)
        self.status.setText("Copied. " + COPY_NOTE)

    def _add(self) -> None:
        url, p = self.url(), self.page()
        if url is None or p is None:
            return
        name = self.name.text().strip() or p.title
        values = {"url": url, "width": self.width_box.value(), "height": self.height_box.value()}
        self.choice = (name, values)
        self.accept()
