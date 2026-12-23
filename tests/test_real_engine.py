"""Against a real engine on loopback, with a throwaway token and layouts folder.

Skipped unless ``CASTWRIGHT_TEST_ENGINE`` names a ``castwright-engine`` binary (CI has none):

    CASTWRIGHT_TEST_ENGINE=~/.cache/cargo-target/release/castwright-engine uv run pytest

The engine gets a config of colour cards only: no cameras, no outputs, nothing on air. It
binds free ports, or the two in ``CASTWRIGHT_TEST_PORTS`` (``api,obs``) on a shared machine.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from castwright_booth.connection import Connection
from castwright_booth.engine import OPEN, RECONNECTING, UNAUTHORIZED, Engine
from castwright_booth.layouts import QT_KEY, qt_state
from castwright_booth.panels import TreatsPanel
from castwright_booth.window import MainWindow

BINARY = os.environ.get("CASTWRIGHT_TEST_ENGINE", "")
pytestmark = pytest.mark.skipif(
    not BINARY or not Path(BINARY).expanduser().exists(),
    reason="set CASTWRIGHT_TEST_ENGINE to a castwright-engine binary",
)

CONFIG = """
schema_version = 1
active_profile = "show"

[[profile]]
id = "show"
name = "Show"
program_scene = "blue"

[[profile]]
id = "alt"
name = "Alt"
program_scene = "red"

[[source]]
id = "blue"
name = "Blue card"
kind = "color"
color = "#3050a0"

[[source]]
id = "red"
name = "Red card"
kind = "color"
color = "#a03030"

[[scene]]
id = "blue"
name = "Blue"
  [[scene.items]]
  source = "blue"

[[scene]]
id = "red"
name = "Red"
  [[scene.items]]
  source = "red"
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RealEngine:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.token = secrets.token_hex(16)
        (tmp / "token").write_text(self.token)
        (tmp / "config.toml").write_text(CONFIG)
        (tmp / "layouts").mkdir()
        (tmp / "themes").mkdir()
        fixed = os.environ.get("CASTWRIGHT_TEST_PORTS", "")
        if fixed:
            self.port, self.obs_port = (int(p) for p in fixed.split(","))
        else:
            self.port, self.obs_port = free_port(), free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        env = dict(
            os.environ,
            CASTWRIGHT_CONFIG=str(self.tmp / "config.toml"),
            CASTWRIGHT_BIND=f"127.0.0.1:{self.port}",
            CASTWRIGHT_OBS_BIND=f"127.0.0.1:{self.obs_port}",
            CASTWRIGHT_API_TOKEN_FILE=str(self.tmp / "token"),
            CASTWRIGHT_LAYOUTS_DIR=str(self.tmp / "layouts"),
            CASTWRIGHT_THEMES_DIR=str(self.tmp / "themes"),
            # The treat queue and menu sit beside this one.
            CASTWRIGHT_TOKENS_FILE=str(self.tmp / "tokens.json"),
            # Nothing of this machine's own: not its settings, events or sign-ins.
            HOME=str(self.tmp),
            CASTWRIGHT_PLATFORMS="off",
        )
        for k in ("CASTWRIGHT_VA_JPEG", "CASTWRIGHT_VA_DMABUF", "CASTWRIGHT_API_TOKEN"):
            env.pop(k, None)
        log = (self.tmp / "engine.log").open("a")
        self.proc = subprocess.Popen(
            [str(Path(BINARY).expanduser())], env=env, stdout=log, stderr=log
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(self.url + "/health", timeout=1).close()
                return
            except OSError:
                if self.proc.poll() is not None:
                    raise RuntimeError((self.tmp / "engine.log").read_text()[-2000:]) from None
                time.sleep(0.1)
        raise RuntimeError("the engine didn't come up")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None

    def http(self, verb: str, path: str, body=None):
        req = urllib.request.Request(
            self.url + path,
            method=verb,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read() or b"null")

    @property
    def conn(self) -> Connection:
        return Connection(self.url, self.token)


@pytest.fixture
def engine(tmp_path):
    e = RealEngine(tmp_path)
    e.start()
    yield e
    e.stop()


def connected(qtbot, owner, conn: Connection) -> tuple[Engine, list[str]]:
    e = Engine(conn, parent=owner)
    changes: list[str] = []
    e.changed.connect(changes.append)
    e.start()
    qtbot.waitUntil(lambda: e.phase == OPEN and "all" in changes, timeout=10_000)
    return e, changes


def test_it_connects_and_reads_the_engine(qtbot, owner, engine):
    e, _ = connected(qtbot, owner, engine.conn)
    assert e.state["profile"] == "show"
    assert [p["id"] for p in e.state["profiles"]] == ["show", "alt"]
    got = []
    e.call("program.get", ok=got.append)
    qtbot.waitUntil(lambda: bool(got), timeout=5000)
    assert got[0]["scene"] == "blue"


def test_a_wrong_token_is_told_apart_from_a_down_engine(qtbot, owner, engine):
    e = Engine(Connection(engine.url, "not-the-token"), parent=owner)
    e.start()
    qtbot.waitUntil(lambda: e.phase == UNAUTHORIZED, timeout=10_000)


def test_the_layout_round_trips_bare_and_beside_the_tauri_desks(qtbot, owner, engine):
    tauri = {"grid": {"root": {"type": "branch"}}, "panels": {"preview": {}}}
    engine.http("PUT", "/profiles/show/layout", tauri)
    e, _ = connected(qtbot, owner, engine.conn)

    got = []
    e.get_layout("show", got.append, pytest.fail)
    qtbot.waitUntil(lambda: bool(got), timeout=5000)
    assert got[0] == tauri

    doc = dict(tauri, **{QT_KEY: {"version": 1, "state": "QUJD"}})
    put = []
    e.put_layout("show", doc, put.append, pytest.fail)
    qtbot.waitUntil(lambda: bool(put), timeout=5000)
    # Stored as sent: not wrapped in another {"layout": …}.
    assert json.loads((engine.tmp / "layouts" / "show.json").read_text()) == doc
    assert engine.http("GET", "/profiles/show/layout") == {"profile": "show", "layout": doc}


def test_a_window_saves_restores_and_follows(qtbot, owner, engine, settings):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.show()
    w.start(engine.conn)
    qtbot.waitUntil(lambda: w.engine.phase == OPEN and w.sync.remote_ok, timeout=10_000)
    qtbot.waitUntil(lambda: not w.sync.settling, timeout=3000)

    # Move the mixer: it's saved to the engine, beside whatever else is in the document.
    engine.http("PUT", "/profiles/show/layout", {"grid": {"x": 1}, "panels": {}})
    w.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, w.docks["mixer"])
    w.sync.changed()

    def stored():
        return engine.http("GET", "/profiles/show/layout")["layout"]

    qtbot.waitUntil(lambda: qt_state(stored()) == w.save_state(), timeout=5000)
    assert stored()["grid"] == {"x": 1}

    # A fresh booth opens the same way.
    w2 = MainWindow(settings=settings)
    qtbot.addWidget(w2)
    w2.show()
    w2.start(engine.conn)
    qtbot.waitUntil(
        lambda: w2.dockWidgetArea(w2.docks["mixer"]) == Qt.DockWidgetArea.RightDockWidgetArea,
        timeout=10_000,
    )

    # Another booth (curl, here) changes the layout: both follow it.
    other = MainWindow(settings=settings)
    qtbot.addWidget(other)
    other.docks["mixer"].setFloating(True)
    doc = stored()
    doc[QT_KEY]["state"] = other.save_state()
    engine.http("PUT", "/profiles/show/layout", doc)
    qtbot.waitUntil(lambda: w.docks["mixer"].isFloating(), timeout=5000)
    qtbot.waitUntil(lambda: w2.docks["mixer"].isFloating(), timeout=5000)


def test_it_survives_an_engine_restart(qtbot, owner, engine):
    e, changes = connected(qtbot, owner, engine.conn)
    engine.stop()
    qtbot.waitUntil(lambda: e.phase == RECONNECTING, timeout=10_000)
    qtbot.wait(1500)  # a try or two while it's down
    changes.clear()
    engine.start()
    qtbot.waitUntil(lambda: e.phase == OPEN and "all" in changes, timeout=20_000)
    assert e.state["profile"] == "show"


def test_the_panels_read_switch_and_come_back(qtbot, settings, engine):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.show()
    w.start(engine.conn)
    scenes, sources, stats = w.panels["scenes"], w.panels["sources"], w.panels["stats"]
    qtbot.waitUntil(lambda: list(scenes.buttons) == ["blue", "red"], timeout=10_000)
    assert scenes.buttons["blue"].shown_name() == "PGM Blue"
    qtbot.waitUntil(
        lambda: [r.name.text() for r in sources.rows] == ["Blue card", "Red card"], timeout=10_000
    )
    qtbot.waitUntil(lambda: stats.values["FPS"].text().endswith("fps"), timeout=10_000)
    # The Stats dock's own numbers (castwright/castwright#266), and its reset.
    qtbot.waitUntil(lambda: w.engine.state["stats"] is not None, timeout=10_000)
    qtbot.waitUntil(lambda: stats.values["Render time"].text().endswith("ms"), timeout=10_000)
    assert stats.reset.isVisibleTo(stats)
    # Colour cards only: nothing to mix, nowhere to send it.
    assert w.panels["mixer"].empty.isVisibleTo(w.panels["mixer"])
    assert w.panels["destinations"].empty.isVisibleTo(w.panels["destinations"])

    scenes.set_transition("fade")
    scenes.buttons["red"].click()
    qtbot.waitUntil(lambda: scenes.buttons["red"].shown_name() == "PGM Red", timeout=5000)
    assert engine.http("GET", "/program")["scene"] == "red"

    engine.stop()
    qtbot.waitUntil(lambda: w.engine.phase == RECONNECTING, timeout=10_000)
    engine.start()
    qtbot.waitUntil(lambda: w.engine.phase == OPEN, timeout=20_000)
    # A fresh engine starts on the profile's scene again, and the panels show it.
    qtbot.waitUntil(lambda: scenes.buttons["blue"].shown_name() == "PGM Blue", timeout=10_000)
    qtbot.waitUntil(lambda: len(sources.rows) == 2, timeout=10_000)


def test_themes_list_check_install_and_keep_on_a_real_engine(
    qtbot, owner, engine, settings, qapp, monkeypatch
):
    from castwright_booth.themes_ui import BoothThemes, ThemeDialog

    e, _ = connected(qtbot, owner, engine.conn)
    themes = BoothThemes(qapp, settings)
    d = ThemeDialog(themes, e)
    qtbot.addWidget(d)
    qtbot.waitUntil(lambda: d.list.count() >= 2, timeout=5000)

    refused = []
    monkeypatch.setattr(d, "refuse", refused.append)
    d.bring_in("bad", 'name = "Bad"\n')
    qtbot.waitUntil(lambda: bool(refused), timeout=5000)

    monkeypatch.setattr(d, "confirm", lambda q: True)
    text = (
        'name = "Neon"author = "Test"version = "1.0.0"license = "CC0-1.0"\n'
        'base = "dark"\n\n[colors]\naccent = "#ff00aa"\n'
    )
    d.bring_in("neon", text)
    qtbot.waitUntil(lambda: (engine.tmp / "themes" / "neon.cwtheme.toml").exists(), timeout=5000)
    qtbot.waitUntil(
        lambda: (
            d.list.currentItem() is not None
            and d.list.currentItem().data(Qt.ItemDataRole.UserRole)["id"] == "neon"
        ),
        timeout=5000,
    )
    qtbot.waitUntil(lambda: d._choice is not None and d._choice[0] == "neon", timeout=5000)
    d.accept()
    assert themes.kept_id == "neon"
    assert "#ff00aa" in themes.kept_stylesheet()
    qapp.setStyleSheet("")


def test_the_token_editor_saves_a_copy_on_a_real_engine(qtbot, owner, engine, settings, qapp):
    import tomllib

    from PySide6.QtGui import QColor

    from castwright_booth.themes_ui import BoothThemes, ThemeDialog

    e, _ = connected(qtbot, owner, engine.conn)
    themes = BoothThemes(qapp, settings)
    d = ThemeDialog(themes, e)
    qtbot.addWidget(d)
    qtbot.waitUntil(lambda: d.list.currentItem() is not None, timeout=5000)
    d.edit(copy=True)
    qtbot.waitUntil(lambda: d.editor is not None, timeout=5000)
    ed = d.editor
    # A copy has no author yet, and the engine wants one.
    qtbot.waitUntil(lambda: "author" in ed.problems.text(), timeout=5000)
    ed.author.setText("Tester")
    ed.author.textEdited.emit("Tester")
    # Every one of the engine's tokens is there to edit.
    from castwright_booth.theme import COLORS, FONTS

    assert len(ed.fields) == len(COLORS) + len(FONTS) + 2 + 2
    assert ed.groups["On stream"].isAncestorOf(ed.fields[("colors", "twitch")])
    ed.fields[("colors", "accent")].set_color(QColor("#12ab34"))
    ed.preview()
    qtbot.waitUntil(lambda: ed.save.isEnabled() and not ed.problems.text(), timeout=5000)
    ed.save_theme()
    path = engine.tmp / "themes" / "dark-copy.cwtheme.toml"
    qtbot.waitUntil(path.exists, timeout=5000)
    saved = tomllib.loads(path.read_text())
    assert saved["colors"]["accent"] == "#12ab34"
    assert saved["colors"]["twitch"] == "#9146ff"
    # The overlay font isn't written out, so it keeps following `ui`.
    assert "overlay" not in saved["fonts"]
    qtbot.waitUntil(
        lambda: (
            d.list.currentItem() is not None
            and d.list.currentItem().data(Qt.ItemDataRole.UserRole)["id"] == "dark-copy"
        ),
        timeout=5000,
    )
    qapp.setStyleSheet("")


def test_use_on_stream_sets_the_engines_active_theme(qtbot, owner, engine, settings, qapp):
    from castwright_booth.themes_ui import ON_STREAM_MARK, BoothThemes, ThemeDialog

    e, changes = connected(qtbot, owner, engine.conn)
    qtbot.waitUntil(lambda: e.state["active_theme"] == "dark", timeout=5000)
    themes = BoothThemes(qapp, settings)
    d = ThemeDialog(themes, e)
    qtbot.addWidget(d)
    qtbot.waitUntil(lambda: d.list.count() >= 2, timeout=5000)
    rows = {d.list.item(i).data(Qt.ItemDataRole.UserRole)["id"]: i for i in range(d.list.count())}
    assert d.list.item(rows["dark"]).text().endswith(ON_STREAM_MARK)
    d.list.setCurrentRow(rows["light"])
    qtbot.waitUntil(d.on_stream.isEnabled, timeout=5000)
    d.on_stream.click()
    qtbot.waitUntil(lambda: e.state["active_theme"] == "light", timeout=5000)
    assert engine.http("GET", "/themes/active")["id"] == "light"
    assert d.list.item(rows["light"]).text().endswith(ON_STREAM_MARK)
    assert "active_theme" in changes
    # Another client picking one is heard here too.
    engine.http("POST", "/themes/active", {"id": "dark"})
    qtbot.waitUntil(lambda: e.state["active_theme"] == "dark", timeout=5000)
    qtbot.waitUntil(lambda: d.list.item(rows["dark"]).text().endswith(ON_STREAM_MARK), timeout=5000)
    d.reject()
    assert themes.kept_id == "dark"
    qapp.setStyleSheet("")


def test_the_treat_queue_survives_an_engine_that_is_killed(qtbot, owner, engine):
    try:
        engine.http("GET", "/treats/queue")
    except urllib.error.HTTPError:
        pytest.skip("this engine has no treat queue")
    e, _ = connected(qtbot, owner, engine.conn)
    panel = TreatsPanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.set_engine(e)
    q = panel.queue
    qtbot.waitUntil(lambda: q.add.isEnabled(), timeout=5000)

    def add(who: str, price: float) -> None:
        q.add.click()
        q.form.who.setText(who)
        q.form.restaurant.setText("Taco Spot")
        q.form.name.setText("Burrito")
        q.form.price.setValue(price)
        q.form.done.click()
        qtbot.waitUntil(lambda: not q.form.isVisible(), timeout=5000)

    add("Pat", 9)
    q.ask_amount = lambda *_a: 15.0
    q.buttons["amount-0"].click()
    qtbot.waitUntil(lambda: bool(q.data()["thresholds"]), timeout=5000)
    assert q.data()["pools"][0]["short_cents"] == 600

    engine.proc.kill()
    engine.proc.wait(10)
    qtbot.waitUntil(lambda: e.phase == RECONNECTING, timeout=10_000)
    engine.start()
    qtbot.waitUntil(lambda: e.phase == OPEN and q.add.isEnabled(), timeout=20_000)
    assert [t["from"] for t in q.treats("waiting")] == ["Pat"]

    # Another client's change shows here too.
    item = {"app": "doordash", "restaurant": "taco spot", "name": "Taco", "price_cents": 700}
    engine.http("POST", "/treats/queue", {"from": "know1", "item": item})
    qtbot.waitUntil(lambda: q.data()["pools"][0]["reason"] == "reached", timeout=5000)
    engine.http("POST", "/treats/queue/food-run", {"at_ms": int(time.time() * 1000) + 1500})
    qtbot.waitUntil(lambda: q.data()["food_run_ms"] is not None, timeout=5000)
    qtbot.waitUntil(lambda: q.data()["now_ms"] > q.data()["food_run_ms"], timeout=5000)

    q.buttons["ordered-0"].click()
    qtbot.waitUntil(lambda: not q.data()["pools"], timeout=5000)
    assert len(q.treats("ordered")) == 2
    engine.http("DELETE", "/treats/queue/1")
    qtbot.waitUntil(lambda: len(q.treats("ordered")) == 1, timeout=5000)
