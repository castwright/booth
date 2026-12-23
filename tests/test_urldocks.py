"""URL docks: the layout they're kept in, loading only while shown, pop-out and re-dock."""

from __future__ import annotations

import http.server
import subprocess
import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel
from shiboken6 import Shiboken

from castwright_booth import urldocks
from castwright_booth import window as window_module
from castwright_booth.layouts import SETTLE_MS, LayoutSync, qt_state, with_qt_state
from castwright_booth.urldocks import (
    DockSpec,
    decode_state,
    default_title,
    dock_url,
    encode_state,
    new_dock_id,
)
from castwright_booth.window import MainWindow

CHAT = DockSpec("url-chat0001", "https://chat.example/popout?token=secret", "Chat")
POWER = DockSpec("url-power001", "http://192.168.1.20:8770/power", "Power")


def test_dock_urls():
    assert dock_url("https://a.example/x?y=1") == "https://a.example/x?y=1"
    assert dock_url("  chat.example/room ") == "https://chat.example/room"
    assert dock_url("http://127.0.0.1:8770/") == "http://127.0.0.1:8770/"
    for bad in ("", "   ", "file:///etc/passwd", "javascript:alert(1)", "ftp://x.example", "a b"):
        assert dock_url(bad) is None, bad
    assert default_title("https://chat.example:8443/x") == "chat.example:8443"
    assert new_dock_id().startswith("url-") and new_dock_id() != new_dock_id()


def test_the_layout_state_carries_the_docks():
    assert encode_state("QT", []) == "QT"  # what booths before URL docks read
    state = encode_state("QT", [CHAT, POWER])
    assert decode_state(state) == ("QT", [CHAT, POWER])
    assert decode_state("QT") == ("QT", [])
    assert decode_state(None) == (None, [])
    assert decode_state("{not json") == (None, [])
    # Bad entries are dropped, and a dock is never made twice.
    junk = (
        '{"qt":"QT","docks":[{"id":"url-a","url":"file:///x"},{"id":"nope","url":"https://a"},'
        '{"id":"url-b","url":"b.example"},{"id":"url-b","url":"https://c.example"},7]}'
    )
    assert decode_state(junk) == ("QT", [DockSpec("url-b", "https://b.example", "b.example")])


class FakeView(QLabel):
    """Stands in for the web view: counts what it was asked to show."""

    def __init__(self, parent, url):
        super().__init__(url, parent)
        self.urls = [url]

    def setUrl(self, url):
        self.urls.append(url.toString())


def make_window(qtbot, settings, *, show=True) -> MainWindow:
    w = MainWindow(settings=settings)
    w.url_docks._view_factory = lambda parent, url: FakeView(parent, url)
    qtbot.addWidget(w)
    if show:
        w.show()
        qtbot.waitExposed(w)
    return w


def settle(qtbot):
    qtbot.wait(20)


def test_a_layout_with_url_docks_round_trips_through_the_engine(qtbot, settings):
    a = make_window(qtbot, settings)
    chat = a.url_docks.add(CHAT)
    power = a.url_docks.add(POWER)
    a.tabifyDockWidget(chat, power)
    chat.raise_()
    settle(qtbot)
    assert chat.loaded and not power.loaded  # the one behind a tab never loaded
    doc = with_qt_state({"grid": {}}, a.save_state())

    b = make_window(qtbot, settings)
    b.restore_state(qt_state(doc))
    settle(qtbot)
    assert b.url_docks.specs() == [CHAT, POWER]
    bchat, bpower = b.url_docks.docks[CHAT.id], b.url_docks.docks[POWER.id]
    assert bchat.windowTitle() == "Chat"
    assert bchat.objectName() == "panel-url-chat0001"
    assert b.tabifiedDockWidgets(bchat) == [bpower]
    assert bchat.loaded and not bpower.loaded
    assert b.save_state() == a.save_state()
    # The token in a chat URL is kept in the layout but never shown on the booth.
    assert "secret" not in bchat.address.text()


def test_showing_a_layout_keeps_the_docks_it_still_has(qtbot, settings):
    w = make_window(qtbot, settings)
    chat = w.url_docks.add(CHAT)
    settle(qtbot)
    assert chat.loads == 1
    renamed = DockSpec(CHAT.id, CHAT.url, "Twitch chat")
    qt, _ = decode_state(w.save_state())
    w.restore_state(encode_state(qt, [renamed, POWER]))
    settle(qtbot)
    assert w.url_docks.docks[CHAT.id] is chat
    assert chat.loads == 1 and chat.view.urls == [CHAT.url]  # no reload
    assert chat.windowTitle() == "Twitch chat"
    assert POWER.id in w.url_docks.docks
    # A layout without them (another profile's, or the default) closes them.
    w.restore_state(None)
    settle(qtbot)
    assert w.url_docks.docks == {}
    assert not any(a.text() in ("Twitch chat", "Power") for a in w.menu.actions())


def test_a_hidden_dock_drops_its_page_after_a_while(qtbot, settings):
    w = make_window(qtbot, settings)
    chat = w.url_docks.add(CHAT)
    power = w.url_docks.add(POWER)
    for d in (chat, power):
        d.unload_after_ms = 60
    w.tabifyDockWidget(chat, power)
    chat.raise_()
    settle(qtbot)
    assert chat.loaded
    power.raise_()
    settle(qtbot)
    assert chat.loaded  # not straight away: a quick look at another tab costs nothing
    qtbot.waitUntil(lambda: not chat.loaded, timeout=2000)
    assert power.loaded
    chat.raise_()
    qtbot.waitUntil(lambda: chat.loaded, timeout=1000)
    assert chat.loads == 2
    # Closed from the Docks menu: dropped too.
    chat.toggleViewAction().trigger()
    qtbot.waitUntil(lambda: not chat.loaded, timeout=2000)


def test_pop_out_and_back_keeps_the_view(qtbot, settings):
    w = make_window(qtbot, settings)
    chat = w.url_docks.add(CHAT)
    settle(qtbot)
    view = chat.view
    chat.pop_button.click()
    settle(qtbot)
    assert chat.isFloating() and chat.pop_button.text() == "Dock back"
    # Closing the popped-out window docks it back.
    chat.close()
    settle(qtbot)
    assert not chat.isFloating() and chat.isVisible()
    assert chat.view is view and chat.loads == 1


def test_add_and_remove(qtbot, settings):
    w = make_window(qtbot, settings)
    changes = []
    w.url_docks.changed.connect(lambda: changes.append(1))
    chat = w.url_docks.add(CHAT)
    docks_menu = next(a.menu() for a in w.menu.actions() if a.text() == "Doc&ks")
    assert chat.toggleViewAction() in docks_menu.actions()
    assert w.dockWidgetArea(chat) == Qt.DockWidgetArea.RightDockWidgetArea
    remove = next(b for b in chat.findChildren(type(chat.pop_button)) if b.text() == "Remove")
    remove.click()
    assert w.url_docks.docks == {}
    assert chat.toggleViewAction() not in docks_menu.actions()
    assert len(changes) == 2
    assert decode_state(w.save_state())[1] == []


# ---- the real thing: Qt WebEngine and a page that counts its loads ----


class Probe(http.server.BaseHTTPRequestHandler):
    hits = 0
    PAGE = (
        b"<!doctype html><title>probe</title><script>"
        b"window.loadId = Math.random();"
        b"window.alive = 0; setInterval(() => window.alive++, 20);"
        b"</script>"
    )

    def do_GET(self):
        if self.path == "/":
            type(self).hits += 1
            body = self.PAGE
        else:
            body = b""
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.fixture
def probe():
    Probe.hits = 0
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Probe)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()
    server.server_close()


def js(qtbot, view, code):
    out = []
    view.page().runJavaScript(code, 0, out.append)
    qtbot.waitUntil(lambda: bool(out), timeout=5000)
    return out[0]


def test_pop_out_and_re_dock_never_reloads_the_page(qtbot, settings, probe):
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    dock = w.url_docks.add(DockSpec("url-probe001", probe, "Probe"))
    qtbot.waitUntil(lambda: dock.loaded, timeout=2000)
    qtbot.waitUntil(lambda: js(qtbot, dock.view, "window.loadId || 0") != 0, timeout=20000)
    load_id = js(qtbot, dock.view, "window.loadId")
    assert Probe.hits == 1

    dock.pop_button.click()
    qtbot.waitUntil(dock.isFloating)
    qtbot.wait(300)
    dock.close()  # docks it back
    qtbot.waitUntil(lambda: not dock.isFloating())
    qtbot.wait(300)
    dock.toggle_popped()
    qtbot.wait(300)
    dock.toggle_popped()
    qtbot.wait(300)

    assert Probe.hits == 1
    assert js(qtbot, dock.view, "window.loadId") == load_id
    alive = js(qtbot, dock.view, "window.alive")
    qtbot.wait(200)
    assert js(qtbot, dock.view, "window.alive") > alive  # and it kept running
    assert dock.loads == 1
    w.url_docks.unload_all()


# ---- Chromium only when a page is wanted (booth#31) ----


class Remote:
    """The engine's layout routes, in memory: answers when told to."""

    def __init__(self) -> None:
        self.docs: dict[str, object] = {}
        self.waiting: list = []

    def get_layout(self, profile, ok, err):
        self.waiting.append(lambda: ok(self.docs.get(profile)))

    def put_layout(self, profile, layout, ok, err):
        self.docs[profile] = layout
        ok(layout)

    def layout_key(self):
        return None

    def answer(self):
        waiting, self.waiting = self.waiting, []
        for f in waiting:
            f()


class Store(dict):
    def set(self, k, v):
        self[k] = v


def counting_window(qtbot, settings, made):
    w = make_window(qtbot, settings)

    def factory(parent, url):
        made.append(url)
        return FakeView(parent, url)

    w.url_docks._view_factory = factory
    return w


def local_layout_with_chat(qtbot, settings) -> str:
    a = make_window(qtbot, settings)
    a.url_docks.add(CHAT)
    settle(qtbot)
    return a.save_state()


def test_a_dock_the_engines_layout_drops_never_loads(qtbot, settings):
    local = Store({"http://e:1#show": local_layout_with_chat(qtbot, settings)})
    made: list[str] = []
    w = counting_window(qtbot, settings, made)
    remote = Remote()
    sync = LayoutSync(w, remote, local, "http://e:1", parent=w)
    sync.profile = "show"
    w.use_layouts(sync)
    qtbot.wait(SETTLE_MS + 100)
    chat = w.url_docks.docks[CHAT.id]
    assert chat.showing and not chat.loaded  # the local layout's dock waits

    remote.docs["show"] = with_qt_state({}, w._default_state)
    sync.load("show")
    remote.answer()
    qtbot.wait(SETTLE_MS + 100)
    assert w.url_docks.docks == {}
    assert made == []


def test_a_dock_the_engines_layout_keeps_loads_once_it_settles(qtbot, settings):
    state = local_layout_with_chat(qtbot, settings)
    local = Store({"http://e:1#show": state})
    made: list[str] = []
    w = counting_window(qtbot, settings, made)
    remote = Remote()
    remote.docs["show"] = with_qt_state({}, state)
    sync = LayoutSync(w, remote, local, "http://e:1", parent=w)
    sync.profile = "show"
    w.use_layouts(sync)
    sync.load("show")
    qtbot.wait(SETTLE_MS + 100)
    assert made == []
    remote.answer()
    qtbot.waitUntil(lambda: made == [CHAT.url], timeout=2000)
    assert w.url_docks.docks[CHAT.id].loaded


def test_docks_load_anyway_if_the_engine_never_answers(qtbot, settings, monkeypatch):
    monkeypatch.setattr(window_module, "DOCK_HOLD_MS", 200)
    local = Store({"http://e:1": local_layout_with_chat(qtbot, settings)})
    made: list[str] = []
    w = counting_window(qtbot, settings, made)
    w.use_layouts(LayoutSync(w, Remote(), local, "http://e:1", parent=w))
    qtbot.waitUntil(lambda: made == [CHAT.url], timeout=2000)


def alive(pid: int) -> bool:
    """Whether process ``pid`` is running (a zombie waiting to be reaped counts as gone)."""
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    stat = out.stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def test_removing_the_last_dock_ends_its_renderer_and_frees_the_profile(qtbot, settings, probe):
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    a = w.url_docks.add(DockSpec("url-probe001", probe, "Probe"))
    b = w.url_docks.add(DockSpec("url-probe002", probe, "Probe B"))
    qtbot.waitUntil(lambda: a.loaded and b.loaded, timeout=2000)
    for d in (a, b):
        qtbot.waitUntil(lambda d=d: js(qtbot, d.view, "window.loadId || 0") != 0, timeout=20000)
    # The renderers by PID: without Chromium's sandbox (CI) they needn't sit under this
    # process in the process tree.
    renderers = {d.view.page().renderProcessPid() for d in (a, b)}
    assert renderers and 0 not in renderers
    assert all(alive(p) for p in renderers)
    assert urldocks.has_web_profile()
    # Each dock's view and page, to check they're freed at once, not left to deleteLater.
    held = [obj for d in (a, b) for obj in (d.view, d.view.page())]

    w.url_docks.remove(a.spec.id)
    assert urldocks.has_web_profile()  # B still has a page
    assert not any(Shiboken.isValid(o) for o in held[:2])
    w.url_docks.remove(b.spec.id)
    assert not any(Shiboken.isValid(o) for o in held)
    assert not urldocks.has_web_profile()
    qtbot.waitUntil(lambda: not any(alive(p) for p in renderers), timeout=10000)

    # A dock added later gets a new profile and a working page.
    c = w.url_docks.add(DockSpec("url-probe003", probe, "Probe C"))
    qtbot.waitUntil(lambda: c.loaded, timeout=2000)
    qtbot.waitUntil(lambda: js(qtbot, c.view, "window.loadId || 0") != 0, timeout=20000)
    w.url_docks.remove(c.spec.id)
    assert not urldocks.has_web_profile()
