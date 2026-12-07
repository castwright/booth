"""Where the booth's dock layout lives.

The engine keeps one layout document per profile (``GET``/``PUT /profiles/{profile}/layout``),
so any booth on that show opens the same way and a profile switch brings its own layout. A
stream type can name a layout of its own, which wins while that type is active.

The document is opaque JSON every client shares. The Tauri desk keeps its dockview layout at the
top level (``grid``, ``panels``); this booth keeps its own under :data:`QT_KEY`, and leaves
everything else in the document alone when it saves. A copy also goes on this machine, for an
engine that keeps no layouts and for the moment before the engine answers.

Mirrors the Tauri desk's ``layoutsync.ts``.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from PySide6.QtCore import QObject, QTimer, Signal

_log = logging.getLogger(__name__)

#: This booth's key in the shared layout document.
QT_KEY = "castwright-desk-qt"
#: Bumped when the panels change so much that an old layout no longer makes sense.
LAYOUT_VERSION = 1
#: Used when the engine names no profile (an engine without profiles).
NO_PROFILE = "default"

SAVE_AFTER_MS = 400
#: How long a freshly shown layout gets to settle before what's on screen counts as shown.
SETTLE_MS = 300


class Dock(Protocol):
    def save_state(self) -> str:
        """What's on screen, as text that :meth:`restore_state` takes back."""

    def restore_state(self, state: str | None) -> None:
        """Shows ``state``, or the default layout when it's None or doesn't fit."""


class Remote(Protocol):
    def get_layout(self, profile: str, ok, err) -> None: ...
    def put_layout(self, profile: str, layout: Any, ok, err) -> None: ...
    def layout_key(self) -> str | None: ...


class LocalStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str) -> None: ...


def qt_state(document: Any) -> str | None:
    """This booth's layout in a stored document, if it has one this version can show."""
    if not isinstance(document, dict):
        return None
    mine = document.get(QT_KEY)
    if not isinstance(mine, dict) or mine.get("version") != LAYOUT_VERSION:
        return None
    state = mine.get("state")
    return state if isinstance(state, str) and state else None


def with_qt_state(document: Any, state: str) -> dict[str, Any]:
    """``document`` with this booth's layout set, and everything else in it kept."""
    out = dict(document) if isinstance(document, dict) else {}
    out[QT_KEY] = {"version": LAYOUT_VERSION, "state": state}
    return out


class LayoutSync(QObject):
    #: A layout finished settling on screen. :attr:`answered` says whether the engine has
    #: answered for this profile yet (with a layout, or with an error).
    settled = Signal()

    def __init__(
        self,
        dock: Dock,
        remote: Remote,
        local: LocalStore,
        engine_url: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._dock = dock
        self._remote = remote
        self._local = local
        self._engine_url = engine_url
        self.profile: str | None = None
        #: Whether the engine keeps layouts; until it's asked, assume not.
        self.remote_ok = False
        #: Whether the engine has answered a :meth:`load`, so what's shown is no longer only
        #: this booth's local copy.
        self.answered = False
        #: What's on screen, as last shown or saved, so a save that changes nothing is skipped.
        self._shown = ""
        #: The layout the engine has, as last read or written, so our own saves coming back
        #: as `profile.layout` events are ignored.
        self._seen: str | None = None
        self._loading = 0
        self._settling = False
        self._saving = False
        self._save_again = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.save)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._settled)

    def _local_key(self, profile: str | None) -> str:
        return f"{self._engine_url}#{profile}" if profile else self._engine_url

    def _local_state(self, profile: str | None) -> str | None:
        return self._local.get(self._local_key(profile)) or self._local.get(self._local_key(None))

    def _show(self, state: str | None) -> None:
        self._timer.stop()
        self._settling = True
        self._dock.restore_state(state)
        self._settle.start(SETTLE_MS)

    def _settled(self) -> None:
        self._settling = False
        self._shown = self._dock.save_state()
        self.settled.emit()

    @property
    def settling(self) -> bool:
        return self._settling

    # ---- what the engine says ----

    def show_local(self) -> None:
        """Before the engine answers: whatever this booth had last time."""
        self._show(self._local_state(self.profile))

    def load(self, profile: str | None) -> None:
        """On connect, a profile switch or a stream type switch: the stream type's layout if
        it names one, else the profile's, from the engine, else the local copy."""
        key = self._remote.layout_key() or profile or NO_PROFILE
        self._loading += 1
        mine = self._loading
        self.profile = key

        def got(document: Any) -> None:
            if mine != self._loading:
                return  # a later switch won
            self.remote_ok = True
            self.answered = True
            state = qt_state(document)
            self._seen = state
            self._show(state or self._local_state(key))

        def failed(why: str) -> None:
            if mine != self._loading:
                return
            _log.info("no layout from the engine for %s: %s", key, why)
            self.remote_ok = False
            self.answered = True
            self._show(self._local_state(key))

        self._remote.get_layout(key, got, failed)

    def changed_elsewhere(self, profile: str | None) -> None:
        """Someone changed a profile's layout: follow it if it's ours, unless it's our own
        save coming back."""
        if not self.remote_ok or profile != self.profile:
            return
        mine = self._loading

        def got(document: Any) -> None:
            if mine != self._loading or profile != self.profile:
                return
            state = qt_state(document)
            if state is None or state == self._seen:
                return
            self._seen = state
            self._local.set(self._local_key(profile), state)
            self._show(state)

        self._remote.get_layout(profile, got, lambda _why: None)

    # ---- what the user does ----

    def changed(self) -> None:
        """The user moved something: save it, a moment after they stop."""
        if self._settling:
            return
        self._timer.start(SAVE_AFTER_MS)

    def save(self) -> None:
        self._timer.stop()
        if self._settling:
            return
        state = self._dock.save_state()
        if state == self._shown:
            return
        self._shown = state
        self._local.set(self._local_key(self.profile), state)
        if self.remote_ok and self.profile:
            self._push()

    def _push(self) -> None:
        """Writes what's on screen into the profile's document, keeping the rest of it.
        One write at a time, so an older one can't land after a newer one."""
        if self._saving:
            self._save_again = True
            return
        self._saving = True
        profile, state = self.profile, self._shown

        def done(_r: Any = None) -> None:
            self._saving = False
            if self._save_again:
                self._save_again = False
                if self.profile == profile and self._shown != state:
                    self._push()

        def got(document: Any) -> None:
            if profile != self.profile:
                return done()
            self._seen = state
            self._remote.put_layout(profile, with_qt_state(document, state), done, failed)

        def failed(why: str) -> None:
            _log.warning("couldn't save the layout for %s: %s", profile, why)
            done()

        self._remote.get_layout(profile, got, failed)

    def reset(self) -> None:
        """Back to the default layout, saved as this profile's."""
        self._dock.restore_state(None)
        self._settling = True
        self._settle.start(SETTLE_MS)
        QTimer.singleShot(SETTLE_MS + 1, self, self._save_reset)

    def _save_reset(self) -> None:
        if self._settling:
            self._settled()
        self._shown = ""
        self.save()

    def dispose(self) -> None:
        self._timer.stop()
        self._settle.stop()
        self._loading += 1
