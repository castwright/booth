"""The Overlay picker (booth#42): reading ``GET /overlays``, building each option type into the
URL, finding the overlay token without ever logging or showing it, and adding a page as a
browser source."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlsplit

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QCheckBox, QComboBox, QLabel, QLineEdit, QSpinBox, QWidget

from castwright_booth.connection import Connection
from castwright_booth.editor import overlays as ov
from castwright_booth.engine import Engine
from conftest import FakeKeyring, FakeSocket

API = "a" * 64
OVERLAY = "0123456789abcdef" * 4

INDEX = {
    "overlays": [
        {
            "name": "leaderboard",
            "path": "/overlays/leaderboard",
            "title": "Gifter leaderboard",
            "description": "Top gifters.",
            "options": [
                {"name": "limit", "type": "int", "min": 1, "max": 20, "default": "5",
                 "label": "Rows", "help": "How many."},
                {"name": "period", "type": "choice", "choices": ["session", "all"],
                 "default": "session", "label": "Period", "help": ""},
                {"name": "title", "type": "text", "max": 60, "default": "Top gifters",
                 "label": "Heading", "help": ""},
                {"name": "badges", "type": "flag", "default": "on", "label": "Platform badges"},
                {"name": "footnote", "type": "flag", "default": "on", "label": "YouTube footnote"},
            ],
        },
        # A later page the booth has never heard of: it shows up all the same.
        {
            "name": "ticker",
            "path": "/overlays/ticker",
            "title": "Ticker",
            "description": "Counts scrolling by.",
            "options": [
                {"name": "speed", "type": "int", "min": 10, "max": 400, "default": "80",
                 "label": "Speed"},
                {"name": "glow", "type": "colour", "default": "#fff", "label": "Not a type yet"},
            ],
        },
        # The prediction card (castwright/castwright#777), as the engine lists it.
        {
            "name": "predictions",
            "path": "/overlays/predictions",
            "title": "Prediction",
            "description": "\"Will it live?\" on the job on the bench.",
            "options": [
                {"name": "hold", "type": "int", "min": 0, "max": 120, "default": "15",
                 "label": "Hold result",
                 "help": "Seconds the result stays up after it's settled."},
                {"name": "numbers", "type": "choice", "choices": ["points", "percent", "both"],
                 "default": "both", "label": "Numbers",
                 "help": "Points on each side, a share of the pot, or both."},
                {"name": "bettors", "type": "flag", "default": "on", "label": "Bettors",
                 "help": "How many viewers bet each way."},
                {"name": "device", "type": "flag", "default": "on", "label": "Device",
                 "help": "The job's device under the question, when it was opened on one."},
            ],
        },
    ]
}  # fmt: skip


def leaderboard() -> ov.Page:
    return ov.parse_index(INDEX)[0]


def opts(url: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(url).query, keep_blank_values=True)


# ---- the index ----


def test_the_index_becomes_pages_and_options():
    pages = ov.parse_index(INDEX)
    assert [p.name for p in pages] == ["leaderboard", "ticker", "predictions"]
    lb = pages[0]
    assert lb.title == "Gifter leaderboard"
    assert [(o.name, o.type) for o in lb.options] == [
        ("limit", "int"),
        ("period", "choice"),
        ("title", "text"),
        ("badges", "flag"),
        ("footnote", "flag"),
    ]
    assert (lb.options[0].min, lb.options[0].max) == (1, 20)
    assert lb.options[1].choices == ("session", "all")
    # An option of a type this booth doesn't know is left to its default.
    assert [o.name for o in pages[1].options] == ["speed"]


def test_a_bad_index_reads_as_no_pages():
    assert ov.parse_index(None) == []
    assert ov.parse_index({"overlays": [1, {"title": "no name"}]}) == []
    # A page without a path gets the usual one.
    assert ov.parse_index({"overlays": [{"name": "credits"}]})[0].path == "/overlays/credits"


def test_the_prediction_card_comes_with_its_options():
    p = ov.parse_index(INDEX)[2]
    assert (p.path, p.title) == ("/overlays/predictions", "Prediction")
    assert [(o.name, o.type, o.default) for o in p.options] == [
        ("hold", "int", "15"),
        ("numbers", "choice", "both"),
        ("bettors", "flag", "on"),
        ("device", "flag", "on"),
    ]
    assert (p.options[0].min, p.options[0].max) == (0, 120)
    assert p.options[1].choices == ("points", "percent", "both")
    assert (
        ov.page_url("http://e", p, {}, OVERLAY) == f"http://e/overlays/predictions?token={OVERLAY}"
    )
    values = {"hold": 0, "numbers": "percent", "bettors": False, "device": True}
    assert ov.query(p, values) == [("hold", "0"), ("numbers", "percent"), ("bettors", "off")]
    assert ov.query(p, {"hold": 500}) == [("hold", "120")]


# ---- building the URL, one option type at a time ----


def test_defaults_leave_only_the_token():
    url = ov.page_url("http://e:4466", leaderboard(), {}, OVERLAY)
    assert url == f"http://e:4466/overlays/leaderboard?token={OVERLAY}"
    values = {"limit": 5, "period": "session", "title": "Top gifters", "badges": True}
    assert ov.page_url("http://e:4466/", leaderboard(), values, OVERLAY) == url


def test_int_options_are_clamped_to_their_range():
    lb = leaderboard()
    assert opts(ov.page_url("http://e", lb, {"limit": 10}, OVERLAY))[1:] == [("limit", "10")]
    assert ov.query(lb, {"limit": 99}) == [("limit", "20")]
    assert ov.query(lb, {"limit": 0}) == [("limit", "1")]
    assert ov.query(lb, {"limit": "seven"}) == []


def test_choice_options_must_be_one_of_them():
    lb = leaderboard()
    assert ov.query(lb, {"period": "all"}) == [("period", "all")]
    assert ov.query(lb, {"period": "forever"}) == []


def test_flag_options_are_on_or_off():
    lb = leaderboard()
    assert ov.query(lb, {"badges": False}) == [("badges", "off")]
    assert ov.query(lb, {"badges": "off", "footnote": "0"}) == [
        ("badges", "off"),
        ("footnote", "off"),
    ]
    assert ov.query(lb, {"badges": True}) == []


def test_text_options_are_encoded_and_cut_to_length():
    lb = leaderboard()
    url = ov.page_url("http://e", lb, {"title": "Gifts & thanks <3"}, OVERLAY)
    assert "title=Gifts+%26+thanks+%3C3" in url
    assert opts(url) == [("token", OVERLAY), ("title", "Gifts & thanks <3")]
    assert ov.query(lb, {"title": "x" * 80}) == [("title", "x" * 60)]
    # Empty is a real value (it hides the heading), not the default.
    assert ov.query(lb, {"title": ""}) == [("title", "")]


def test_every_option_at_once_keeps_the_pages_order():
    url = ov.page_url(
        "http://e",
        leaderboard(),
        {"footnote": False, "title": "Top", "badges": False, "period": "all", "limit": 3},
        OVERLAY,
    )
    assert opts(url) == [
        ("token", OVERLAY),
        ("limit", "3"),
        ("period", "all"),
        ("title", "Top"),
        ("badges", "off"),
        ("footnote", "off"),
    ]
    # The path the picker checks the page with leaves the token out.
    assert "token" not in ov.page_path(leaderboard(), {"limit": 3})


def test_redact():
    assert ov.redact(f"GET /x?token={OVERLAY} {API}", OVERLAY, API) == "GET /x?token=… …"
    assert ov.redact("nothing", "") == "nothing"


# ---- finding the token ----


def test_local_token_reads_where_the_engine_keeps_it(tmp_path):
    assert ov.local_token({"CASTWRIGHT_OVERLAY_TOKEN": " t1 "}) == "t1"
    f = tmp_path / "tok"
    f.write_text("t2\n")
    assert ov.local_token({"CASTWRIGHT_OVERLAY_TOKEN_FILE": str(f)}) == "t2"
    state = tmp_path / "state"
    (state / "castwright").mkdir(parents=True)
    (state / "castwright" / "overlay-token").write_text("t3")
    assert ov.local_token({"XDG_STATE_HOME": str(state)}) == "t3"
    home = tmp_path / "home"
    (home / ".local/state/castwright").mkdir(parents=True)
    (home / ".local/state/castwright/overlay-token").write_text("t4")
    assert ov.local_token({"HOME": str(home)}) == "t4"
    assert ov.local_token({}, home=tmp_path / "nobody") is None


def test_local_token_on_macos_reads_application_support_first(tmp_path):
    home = tmp_path / "home"
    new = home / "Library/Application Support/castwright"
    new.mkdir(parents=True)
    (new / "overlay-token").write_text("mac")
    assert ov.local_token({"HOME": str(home)}, platform="darwin") == "mac"
    # Not looked at elsewhere.
    assert ov.local_token({"HOME": str(home)}, platform="linux") is None
    # An older engine's folder still works.
    (new / "overlay-token").unlink()
    (home / ".local/state/castwright").mkdir(parents=True)
    (home / ".local/state/castwright/overlay-token").write_text("old")
    assert ov.local_token({"HOME": str(home)}, platform="darwin") == "old"


class FakeHttpEngine:
    """Answers ``http`` the way the engine does, synchronously."""

    def __init__(self, handout: str | None = None, overlay: str = OVERLAY) -> None:
        self.conn = Connection("http://e:4466", API)
        self.handout = handout
        self.overlay = overlay
        self.calls: list[tuple[str, str | None]] = []

    def http(self, verb, path, body=None, ok=None, err=None, bearer=None):
        self.calls.append((path, bearer))
        token = bearer or self.conn.token
        if path == "/overlay-token":
            if self.handout is None:
                err("Not Found")
            else:
                ok({"token": self.handout})
        elif path.startswith("/overlays"):
            if token in (self.conn.token, self.overlay):
                ok(INDEX)
            else:
                err("missing or wrong API token")


def find(tokens: ov.OverlayTokens) -> list[str | None]:
    got: list[str | None] = []
    tokens.find(got.append)
    return got


def test_the_engines_own_handout_comes_first(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    e = FakeHttpEngine(handout=OVERLAY)
    t = ov.OverlayTokens(e, FakeKeyring(), env={}, home=tmp_path)
    assert find(t) == [OVERLAY]
    assert t.source == "engine"
    assert e.calls == [("/overlay-token", None), ("/overlays", OVERLAY)]
    # Then it's remembered for this engine.
    assert find(t) == [OVERLAY]
    assert len(e.calls) == 2
    assert OVERLAY not in caplog.text and API not in caplog.text


def test_without_the_handout_it_reads_the_local_file(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    t = ov.OverlayTokens(FakeHttpEngine(), FakeKeyring(), env={"CASTWRIGHT_OVERLAY_TOKEN": OVERLAY})
    assert find(t) == [OVERLAY]
    assert t.source == "local"
    assert OVERLAY not in caplog.text


def test_a_local_token_from_another_engine_falls_through_to_the_keyring(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    kr = FakeKeyring()
    kr.set_password(ov.OVERLAY_KEYRING_SERVICE, "http://e:4466", OVERLAY)
    t = ov.OverlayTokens(FakeHttpEngine(), kr, env={"CASTWRIGHT_OVERLAY_TOKEN": "b" * 64})
    assert find(t) == [OVERLAY]
    assert t.source == "pasted"
    assert OVERLAY not in caplog.text and "b" * 64 not in caplog.text


def test_the_api_token_never_stands_in(tmp_path):
    # An engine that (wrongly) hands out the API token, and a local file holding it too.
    e = FakeHttpEngine(handout=API)
    t = ov.OverlayTokens(e, FakeKeyring(), env={"CASTWRIGHT_OVERLAY_TOKEN": API}, home=tmp_path)
    assert find(t) == [None]
    assert all(bearer != API for _p, bearer in e.calls)


def test_a_pasted_token_is_checked_and_kept(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    kr = FakeKeyring()
    t = ov.OverlayTokens(FakeHttpEngine(), kr, env={}, home=tmp_path)
    assert find(t) == [None]
    out: list[tuple[bool, str]] = []
    t.use_pasted("wrong", lambda ok, why: out.append((ok, why)))
    t.use_pasted(API, lambda ok, why: out.append((ok, why)))
    t.use_pasted(f" {OVERLAY}\n", lambda ok, why: out.append((ok, why)))
    assert [ok for ok, _ in out] == [False, False, True]
    assert "API token" in out[1][1]
    assert kr.get_password(ov.OVERLAY_KEYRING_SERVICE, "http://e:4466") == OVERLAY
    assert t.cached() == OVERLAY
    assert all(OVERLAY not in why and API not in why for _, why in out)
    assert OVERLAY not in caplog.text and API not in caplog.text


# ---- the dialog, against a real HTTP server ----


class Handler(BaseHTTPRequestHandler):
    handout: str | None = None
    seen: list[str]

    def log_message(self, *_a):  # quiet
        pass

    def _send(self, code: int, body: Any, kind: str = "application/json") -> None:
        data = (json.dumps(body) if kind == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.seen.append(self.path)
        auth = self.headers.get("Authorization", "").removeprefix("Bearer ")
        parts = urlsplit(self.path)
        q = dict(parse_qsl(parts.query))
        token = q.get("token") or auth
        if parts.path == "/overlay-token":
            if self.handout is None:
                return self._send(404, {"error": {"message": "Not Found"}})
            return self._send(200, {"token": self.handout})
        if token not in (API, OVERLAY):
            return self._send(401, {"error": {"message": "missing or wrong API token"}})
        if parts.path == "/overlays":
            return self._send(200, INDEX)
        if parts.path == "/overlays/leaderboard":
            limit = int(q.get("limit", "5"))
            if not 1 <= limit <= 20:
                return self._send(400, {"error": {"message": "limit must be 1 to 20"}})
            return self._send(200, "<!doctype html><title>lb</title>", "text/html")
        return self._send(404, {"error": {"message": "Not Found"}})


@pytest.fixture
def server():
    Handler.seen = []
    Handler.handout = OVERLAY
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def engine(server, owner):
    url = f"http://127.0.0.1:{server.server_address[1]}"
    return Engine(Connection(url, API), socket_factory=FakeSocket, parent=owner)


class FakePreview(QWidget):
    """Stands in for the Qt WebEngine view, so the tests start no Chromium."""

    made: ClassVar[list[FakePreview]] = []
    dropped: ClassVar[list[FakePreview]] = []

    def __init__(self, parent):
        super().__init__(parent)
        self.urls: list[str] = []
        FakePreview.made.append(self)

    def setUrl(self, url):
        self.urls.append(url.toString())


@pytest.fixture
def dialog(qtbot, engine, tmp_path):
    FakePreview.made, FakePreview.dropped = [], []
    tokens = ov.OverlayTokens(engine, FakeKeyring(), env={}, home=tmp_path)
    d = ov.OverlayDialog(
        engine, tokens, preview_factory=FakePreview, drop=FakePreview.dropped.append
    )
    qtbot.addWidget(d)
    qtbot.waitUntil(lambda: bool(d.pages and d.token))
    yield d
    # Before the engine goes: a pending check mustn't call into a deleted one.
    d.reject()


def every_text(w: QWidget) -> str:
    out = [w.windowTitle(), w.toolTip()]
    for c in w.findChildren(QWidget):
        out.append(c.toolTip())
        plain = isinstance(c, QLineEdit) and c.echoMode() == QLineEdit.EchoMode.Normal
        if isinstance(c, QLabel) or plain:
            out.append(c.text())
        elif isinstance(c, QComboBox):
            out.extend(c.itemText(i) for i in range(c.count()))
    return "\n".join(out)


def test_the_picker_lists_every_page_with_its_options(dialog):
    assert [dialog.page_box.itemText(i) for i in range(dialog.page_box.count())] == [
        "Gifter leaderboard",
        "Ticker",
        "Prediction",
    ]
    i = dialog.inputs
    assert isinstance(i["limit"], QSpinBox) and i["limit"].value() == 5
    assert (i["limit"].minimum(), i["limit"].maximum()) == (1, 20)
    assert isinstance(i["period"], QComboBox) and i["period"].currentData() == "session"
    assert isinstance(i["title"], QLineEdit) and i["title"].maxLength() == 60
    assert isinstance(i["badges"], QCheckBox) and i["badges"].isChecked()
    assert dialog.name.text() == "Gifter leaderboard"
    dialog.page_box.setCurrentIndex(1)
    assert list(dialog.inputs) == ["speed"]
    assert dialog.name.text() == "Ticker"
    dialog.page_box.setCurrentIndex(2)
    i = dialog.inputs
    assert list(i) == ["hold", "numbers", "bettors", "device"]
    assert isinstance(i["hold"], QSpinBox) and i["hold"].value() == 15
    assert (i["hold"].minimum(), i["hold"].maximum()) == (0, 120)
    assert isinstance(i["numbers"], QComboBox) and i["numbers"].currentData() == "both"
    assert all(isinstance(i[k], QCheckBox) and i[k].isChecked() for k in ("bettors", "device"))
    assert dialog.name.text() == "Prediction"


def test_the_form_builds_the_url_and_the_preview_follows(qtbot, dialog):
    i = dialog.inputs
    i["limit"].setValue(8)
    i["period"].setCurrentIndex(1)
    i["title"].setText("Thanks!")
    i["badges"].setChecked(False)
    want = dialog.url()
    assert opts(want) == [
        ("token", OVERLAY),
        ("limit", "8"),
        ("period", "all"),
        ("title", "Thanks!"),
        ("badges", "off"),
    ]
    qtbot.waitUntil(lambda: bool(FakePreview.made and FakePreview.made[0].urls[-1:] == [want]))
    assert len(FakePreview.made) == 1, "one preview, reloaded"
    assert dialog.add_btn.isEnabled() and dialog.copy_btn.isEnabled()


def test_the_engines_complaint_shows_and_blocks_add(qtbot, dialog, server):
    # Past what the form allows, as a later engine might narrow a range.
    dialog.pages[0] = ov.Page(
        dialog.pages[0].name,
        dialog.pages[0].path,
        dialog.pages[0].title,
        "",
        (ov.Option("limit", "int", "5", "Rows", min=1, max=99),),
    )
    dialog._draw_form()
    dialog.inputs["limit"].setValue(50)
    qtbot.waitUntil(lambda: bool(dialog.problem))
    assert "limit must be 1 to 20" in dialog.status.text()
    assert not dialog.add_btn.isEnabled()
    # The check sends the token as a header, never in the query.
    checks = [p for p in Handler.seen if p.startswith("/overlays/leaderboard")]
    assert checks and all("token=" not in p for p in checks)


def test_copy_url_carries_the_token_and_says_so(qtbot, dialog):
    qtbot.waitUntil(lambda: bool(dialog.copy_btn.isEnabled()))
    dialog.copy_btn.click()
    assert QGuiApplication.clipboard().text() == dialog.url()
    assert "carries the overlay token" in dialog.copy_note.text()
    assert "carries the overlay token" in dialog.copy_btn.toolTip()


def test_add_makes_a_browser_source_choice(qtbot, dialog):
    dialog.width_box.setValue(600)
    dialog.height_box.setValue(400)
    dialog.name.setText("Gifters")
    qtbot.waitUntil(lambda: bool(dialog.add_btn.isEnabled()))
    dialog.add_btn.click()
    assert dialog.result() == ov.QDialog.DialogCode.Accepted
    name, values = dialog.choice
    assert name == "Gifters"
    assert values == {"url": dialog.url(), "width": 600, "height": 400}


def test_no_preview_outlives_the_dialog(qtbot, dialog):
    qtbot.waitUntil(lambda: bool(FakePreview.made))
    dialog.reject()
    assert FakePreview.dropped == FakePreview.made
    assert dialog.preview is None


def test_the_token_is_never_shown_or_logged(qtbot, engine, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    FakePreview.made, FakePreview.dropped = [], []
    Handler.handout = None  # an engine before castwright#275: the paste field it is
    kr = FakeKeyring()
    tokens = ov.OverlayTokens(engine, kr, env={}, home=tmp_path)
    d = ov.OverlayDialog(engine, tokens, preview_factory=FakePreview, drop=lambda _v: None)
    qtbot.addWidget(d)
    d.show()
    qtbot.waitUntil(lambda: bool(d.pages and d.paste_box.isVisible()))
    assert not d.add_btn.isEnabled()
    assert d.paste.echoMode() == QLineEdit.EchoMode.Password
    d.paste.setText(OVERLAY)
    d.paste_btn.click()
    qtbot.waitUntil(lambda: bool(d.token == OVERLAY))
    assert d.paste.text() == "" and not d.paste_box.isVisible()
    assert kr.get_password(ov.OVERLAY_KEYRING_SERVICE, engine.conn.url) == OVERLAY
    qtbot.waitUntil(lambda: bool(d.add_btn.isEnabled()))
    d.inputs["limit"].setValue(7)
    qtbot.waitUntil(lambda: bool(FakePreview.made and "limit=7" in FakePreview.made[0].urls[-1]))
    d.copy_url()
    text = every_text(d)
    assert OVERLAY not in text and API not in text
    assert OVERLAY not in caplog.text and API not in caplog.text
    d.reject()


def test_no_token_anywhere_leaves_add_and_copy_off(qtbot, engine, tmp_path):
    Handler.handout = None
    tokens = ov.OverlayTokens(engine, FakeKeyring(), env={}, home=tmp_path)
    d = ov.OverlayDialog(engine, tokens, preview_factory=None)
    qtbot.addWidget(d)
    qtbot.waitUntil(lambda: bool(d.pages and not d.paste_box.isHidden()))
    assert d.url() is None
    assert not d.add_btn.isEnabled() and not d.copy_btn.isEnabled()
    assert "castwright-engine overlay-token" in every_text(d)


def test_it_can_open_on_a_page_with_values_and_copy_only(qtbot, engine, tmp_path):
    # The totals panel's goals (booth#27) open it on their bar, maybe with no scene to add to.
    FakePreview.made, FakePreview.dropped = [], []
    tokens = ov.OverlayTokens(engine, FakeKeyring(), env={}, home=tmp_path)
    d = ov.OverlayDialog(
        engine,
        tokens,
        preview_factory=FakePreview,
        drop=FakePreview.dropped.append,
        select=("ticker", {"speed": 120, "nope": 1}),
        can_add=False,
    )
    qtbot.addWidget(d)
    qtbot.waitUntil(lambda: bool(d.pages and d.token))
    assert d.page().name == "ticker"
    assert d.inputs["speed"].value() == 120
    assert ("speed", "120") in opts(d.url())
    d.check()
    qtbot.waitUntil(lambda: d.problem is not None)
    # The fake server has no ticker page: the check complains, so try Copy's state on its own.
    d.problem = ""
    d._refresh_buttons()
    assert d.copy_btn.isEnabled()
    assert not d.add_btn.isEnabled()
    assert "scene editor" in d.add_btn.toolTip()
    d.reject()
