"""Shared fixtures."""

from __future__ import annotations

import os

# Before anything imports Qt: draw offscreen, so a test run opens no windows.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Chromium's sandbox needs user namespaces, which CI runners may not allow.
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")

import pytest
from PySide6.QtCore import QCoreApplication, QObject, QSettings, QStandardPaths, Qt, Signal

# Qt WebEngine (the URL docks) needs this before the QApplication exists.
QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
# Keep the docks' web profile, and anything else written there, out of the real config.
QStandardPaths.setTestModeEnabled(True)


class FakeSocket(QObject):
    """The bits of a QWebSocket the engine client uses."""

    connected = Signal()
    disconnected = Signal()
    textMessageReceived = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.url = None
        self.sent: list[str] = []
        self.closed = False

    def open(self, url) -> None:
        self.url = url.toString()

    def sendTextMessage(self, text: str) -> int:
        self.sent.append(text)
        return len(text)

    def close(self) -> None:
        self.closed = True

    def deleteLater(self) -> None:
        # The tests keep looking at old sockets; the engine that parents them frees them.
        self.deleted = True


class FakeKeyring:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, user: str) -> str | None:
        return self.entries.get((service, user))

    def set_password(self, service: str, user: str, password: str) -> None:
        self.entries[(service, user)] = password

    def delete_password(self, service: str, user: str) -> None:
        if (service, user) not in self.entries:
            raise type("PasswordDeleteError", (Exception,), {})("no such entry")
        del self.entries[(service, user)]


@pytest.fixture
def owner():
    """A parent for the QObjects a test makes. Deleted at teardown, so no timer of one test's
    objects fires into the next (or after Python's collector has half-freed them)."""
    from shiboken6 import Shiboken

    o = QObject()
    yield o
    for child in o.children():
        for stop in ("stop", "dispose"):
            if hasattr(child, stop):
                getattr(child, stop)()
    Shiboken.delete(o)


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "desk.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def keyring_fake():
    return FakeKeyring()


class ShmWriter:
    """A stand-in for the engine's frame-file writer (castwright_api::shm): the same header
    and two slots, written the same way, so the booth's reader is tested against the format
    rather than against itself."""

    def __init__(self, path, width: int, height: int) -> None:
        import mmap
        import struct

        self.path, self.width, self.height = str(path), width, height
        self.size = width * height * 4
        self.seq = 0
        with open(self.path, "wb") as f:
            f.truncate(64 + 2 * self.size)
        self._f = open(self.path, "r+b")  # noqa: SIM115
        self.mm = mmap.mmap(self._f.fileno(), 0)
        struct.pack_into("<4sIII", self.mm, 0, b"CWBF", 1, width, height)
        self.beat()

    def beat(self, at_ms: int | None = None) -> None:
        import struct
        import time

        struct.pack_into("<Q", self.mm, 24, at_ms if at_ms is not None else int(time.time() * 1000))

    def fill(self, slot: int, bgra: bytes) -> None:
        at = 64 + slot * self.size
        self.mm[at : at + self.size] = bgra * (self.size // len(bgra))

    def set_seq(self, seq: int) -> None:
        import struct

        self.seq = seq
        struct.pack_into("<Q", self.mm, 16, seq)

    def publish(self, bgra: bytes) -> int:
        """Fills the slot the next frame goes in with one colour, then publishes it."""
        n = self.seq + 1
        self.fill(n % 2, bgra)
        self.set_seq(n)
        self.beat()
        return n

    def close(self) -> None:
        self.mm.close()
        self._f.close()
