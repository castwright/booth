"""Layouts: the shared document, the sync with the engine, and the window's docks."""

from PySide6.QtCore import Qt

from castwright_booth.layouts import LAYOUT_VERSION, QT_KEY, LayoutSync, qt_state, with_qt_state
from castwright_booth.window import MainWindow, SettingsStore

DOCKVIEW = {"grid": {"root": {}}, "panels": {"preview": {}}, "activeGroup": "1"}


def test_the_qt_layout_sits_beside_the_tauri_desks():
    doc = with_qt_state(DOCKVIEW, "AAAA")
    # The dockview layout is untouched, so the Tauri desk still reads it.
    assert {k: doc[k] for k in DOCKVIEW} == DOCKVIEW
    assert doc[QT_KEY] == {"version": LAYOUT_VERSION, "state": "AAAA"}
    assert qt_state(doc) == "AAAA"
    assert DOCKVIEW.get(QT_KEY) is None  # the original isn't changed


def test_no_qt_layout_in_a_document():
    assert qt_state(None) is None
    assert qt_state(DOCKVIEW) is None
    assert qt_state([1, 2]) is None
    assert qt_state({QT_KEY: {"version": LAYOUT_VERSION + 1, "state": "x"}}) is None
    assert with_qt_state(None, "s") == {QT_KEY: {"version": LAYOUT_VERSION, "state": "s"}}


class FakeDock:
    def __init__(self) -> None:
        self.state = "default"
        self.shown: list[str | None] = []

    def save_state(self) -> str:
        return self.state

    def restore_state(self, state):
        self.shown.append(state)
        self.state = state or "default"


class FakeRemote:
    """The engine's layout routes, in memory. Answers straight away, or not at all."""

    def __init__(self) -> None:
        self.docs: dict[str, object] = {}
        self.puts: list[tuple[str, object]] = []
        self.key = None
        self.down = False

    def get_layout(self, profile, ok, err):
        if self.down:
            err("this engine keeps no layouts")
        else:
            ok(self.docs.get(profile))

    def put_layout(self, profile, layout, ok, err):
        self.puts.append((profile, layout))
        self.docs[profile] = layout
        ok(layout)

    def layout_key(self):
        return self.key


class DictStore(dict):
    def set(self, k, v):
        self[k] = v


def make_sync(owner):
    dock, remote, local = FakeDock(), FakeRemote(), DictStore()
    sync = LayoutSync(dock, remote, local, "http://e:1", parent=owner)
    return sync, dock, remote, local


def settle(qtbot, sync):
    qtbot.waitUntil(lambda: not sync.settling, timeout=2000)


def test_load_shows_the_profiles_layout_from_the_engine(qtbot, owner):
    sync, dock, remote, _ = make_sync(owner)
    remote.docs["show"] = with_qt_state(DOCKVIEW, "S1")
    sync.load("show")
    assert dock.shown == ["S1"]
    assert sync.remote_ok


def test_a_stream_types_layout_wins(qtbot, owner):
    sync, dock, remote, _ = make_sync(owner)
    remote.docs["show"] = with_qt_state(None, "S1")
    remote.docs["chat"] = with_qt_state(None, "C1")
    remote.key = "chat"
    sync.load("show")
    assert dock.shown == ["C1"]


def test_no_layout_anywhere_means_the_default(qtbot, owner):
    sync, dock, _, _ = make_sync(owner)
    sync.load("show")
    assert dock.shown == [None]


def test_saving_writes_into_the_shared_document(qtbot, owner):
    sync, dock, remote, local = make_sync(owner)
    remote.docs["show"] = DOCKVIEW
    sync.load("show")
    settle(qtbot, sync)
    dock.state = "MOVED"
    sync.changed()
    qtbot.waitUntil(lambda: bool(remote.puts), timeout=2000)
    profile, doc = remote.puts[-1]
    assert profile == "show"
    # The bare document, the dockview layout kept and ours beside it.
    assert doc == with_qt_state(DOCKVIEW, "MOVED")
    assert local["http://e:1#show"] == "MOVED"


def test_nothing_moved_means_nothing_saved(qtbot, owner):
    sync, _dock, remote, _ = make_sync(owner)
    sync.load("show")
    settle(qtbot, sync)
    sync.save()
    sync.save()
    assert remote.puts == []


def test_showing_a_layout_doesnt_save_it_back(qtbot, owner):
    """A restore that settles differently on this screen mustn't be written back, or two booths
    of different sizes would bounce a layout between them."""
    sync, dock, remote, _ = make_sync(owner)
    remote.docs["show"] = with_qt_state(None, "S1")
    sync.load("show")
    dock.state = "S1-as-it-settled-here"  # the dock adjusts to this window
    sync.changed()  # the restore's own signals
    settle(qtbot, sync)
    qtbot.wait(500)
    assert remote.puts == []


def test_it_follows_a_layout_changed_on_another_booth(qtbot, owner):
    sync, dock, remote, local = make_sync(owner)
    remote.docs["show"] = with_qt_state(DOCKVIEW, "S1")
    sync.load("show")
    settle(qtbot, sync)
    remote.docs["show"] = with_qt_state(DOCKVIEW, "S2")
    sync.changed_elsewhere("show")
    assert dock.shown == ["S1", "S2"]
    assert local["http://e:1#show"] == "S2"
    # Another profile's change, or a change that isn't to our part, is left alone.
    sync.changed_elsewhere("alt")
    remote.docs["show"] = dict(with_qt_state(DOCKVIEW, "S2"), grid={"other": 1})
    sync.changed_elsewhere("show")
    assert dock.shown == ["S1", "S2"]


def test_our_own_save_coming_back_is_ignored(qtbot, owner):
    sync, dock, _remote, _ = make_sync(owner)
    sync.load("show")
    settle(qtbot, sync)
    dock.state = "MINE"
    sync.save()
    sync.changed_elsewhere("show")  # the engine's profile.layout event for our own put
    assert dock.shown == [None]


def test_an_engine_without_layouts_falls_back_to_this_machine(qtbot, owner):
    sync, dock, remote, local = make_sync(owner)
    remote.down = True
    local["http://e:1#show"] = "LOCAL"
    sync.load("show")
    assert dock.shown == ["LOCAL"]
    assert not sync.remote_ok
    settle(qtbot, sync)
    dock.state = "MOVED"
    sync.save()
    assert remote.puts == []
    assert local["http://e:1#show"] == "MOVED"


def test_a_slow_answer_for_an_old_profile_loses(qtbot, owner):
    sync, dock, remote, _ = make_sync(owner)
    held = []
    remote.get_layout = lambda p, ok, err: held.append((p, ok))
    sync.load("show")
    sync.load("alt")
    held[1][1](with_qt_state(None, "ALT"))
    held[0][1](with_qt_state(None, "SHOW"))
    assert dock.shown == ["ALT"]
    assert sync.profile == "alt"


def test_reset_saves_the_default(qtbot, owner):
    sync, _dock, remote, _ = make_sync(owner)
    remote.docs["show"] = with_qt_state(DOCKVIEW, "S1")
    sync.load("show")
    settle(qtbot, sync)
    sync.reset()
    qtbot.waitUntil(lambda: bool(remote.puts), timeout=2000)
    assert qt_state(remote.puts[-1][1]) == "default"
    assert remote.puts[-1][1]["grid"] == DOCKVIEW["grid"]


# ---- the real window ----


def test_a_window_layout_round_trips(qtbot, settings):
    first = MainWindow(settings=settings)
    qtbot.addWidget(first)
    first.show()
    # Move the mixer to the left and float the stats.
    first.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, first.docks["mixer"])
    first.docks["stats"].setFloating(True)
    state = first.save_state()

    second = MainWindow(settings=settings)
    qtbot.addWidget(second)
    second.show()
    assert second.dockWidgetArea(second.docks["mixer"]) == Qt.DockWidgetArea.RightDockWidgetArea
    second.restore_state(state)
    assert second.dockWidgetArea(second.docks["mixer"]) == Qt.DockWidgetArea.LeftDockWidgetArea
    assert second.docks["stats"].isFloating()


def test_a_bad_layout_shows_the_default(qtbot, settings):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, w.docks["mixer"])
    w.restore_state("not base64 at all ☃")
    assert w.dockWidgetArea(w.docks["mixer"]) == Qt.DockWidgetArea.RightDockWidgetArea
    w.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, w.docks["mixer"])
    w.restore_state(None)
    assert w.dockWidgetArea(w.docks["mixer"]) == Qt.DockWidgetArea.RightDockWidgetArea


def test_the_default_layout_tabs_and_splits(qtbot, settings):
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.show()
    d = w.docks
    assert d["editor"] in w.tabifiedDockWidgets(d["preview"])
    assert {d["sources"], d["stats"]} <= set(w.tabifiedDockWidgets(d["destinations"]))
    assert w.dockWidgetArea(d["scenes"]) == Qt.DockWidgetArea.RightDockWidgetArea


def test_the_default_layout_gives_program_and_the_editor_the_whole_left_column(qtbot, settings):
    # The bench's small display (booth#24): the editor needs the column's full height.
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.resize(1280, 800)
    w.show()
    w.default_layout()
    qtbot.wait(50)
    d = w.docks
    left = [
        k for k, dock in d.items() if w.dockWidgetArea(dock) == Qt.DockWidgetArea.LeftDockWidgetArea
    ]
    assert sorted(left) == ["editor", "preview"]
    for k in ("scenes", "mixer", "destinations"):
        assert w.dockWidgetArea(d[k]) == Qt.DockWidgetArea.RightDockWidgetArea
    d["editor"].raise_()
    qtbot.wait(50)
    assert d["editor"].height() > d["scenes"].height() + d["mixer"].height()
    assert d["editor"].width() > d["scenes"].width()


def test_the_local_store_keeps_layouts_per_engine_and_profile(settings):
    store = SettingsStore(settings)
    store.set("http://e:1#show", "A")
    store.set("http://e:1", "B")
    assert store.get("http://e:1#show") == "A"
    assert store.get("http://e:1") == "B"
    assert store.get("http://other:1#show") is None


def _dock_tab_bars(w):
    from PySide6.QtWidgets import QTabBar

    return [b for b in w.findChildren(QTabBar) if b.parent() is w]


def test_dock_tabs_say_their_whole_name_and_scroll(qtbot, settings):
    # Ten panels tabbed in one column squeezed their names to "Ch…" and "Sou…" on the bench.
    w = MainWindow(settings=settings)
    qtbot.addWidget(w)
    w.resize(1280, 800)
    w.show()
    bars = _dock_tab_bars(w)
    assert bars, "the default layout tabs docks together"
    for bar in bars:
        assert bar.elideMode() == Qt.TextElideMode.ElideNone
        assert bar.usesScrollButtons()
    # A tab group made later (a dock moved onto another) gets the same.
    w.tabifyDockWidget(w.docks["scenes"], w.docks["mixer"])
    qtbot.wait(50)
    for bar in _dock_tab_bars(w):
        assert bar.elideMode() == Qt.TextElideMode.ElideNone
        assert bar.usesScrollButtons()
