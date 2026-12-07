"""Reading the program from the engine's shared-memory file (castwright/castwright#201).

A booth on the same machine as the engine leases the program with ``POST /program/shm`` and
gets a file path back. The file is a 64-byte header and two BGRA frame slots, written as a
seqlock. The protocol is in the engine's ``castwright_api::shm`` module docs; in short:

======  ====  ==========================================================
offset  type  field
======  ====  ==========================================================
0       u32   magic ``CWBF``
4       u32   version, 1
8       u32   width
12      u32   height
16      u64   seq: frames published so far, 0 = none yet
24      u64   heartbeat: Unix time in ms the writer last touched the file
64            slot 0, then slot 1, each ``width * height * 4`` bytes
======  ====  ==========================================================

Frame ``seq`` is in slot ``seq % 2``. Read seq, copy the slot, read seq again: if it moved on
by more than one, the writer started on the slot mid-copy, so the copy is thrown away.

Nothing here copies pixels in Python. :meth:`ShmReader.read` hands a ``memoryview`` of the slot
to a ``copy`` function, and the booth's copies it into a ``QImage`` in C++.
"""

from __future__ import annotations

import contextlib
import mmap
import os
import struct
import time
from collections.abc import Callable
from typing import TypeVar

MAGIC = b"CWBF"
VERSION = 1
HEADER = 64
SEQ_AT = 16
HEARTBEAT_AT = 24
#: A heartbeat older than this means the engine stopped writing, or the lease lapsed.
STALE_MS = 2000
#: How many times a torn copy is tried again before giving up until the next poll.
TORN_RETRIES = 3

T = TypeVar("T")


class ShmError(Exception):
    """The file isn't there, or isn't a frame file this booth can read."""


def now_ms() -> int:
    return int(time.time() * 1000)


class ShmReader:
    """One mapped frame file. ``open`` it, ``read`` new frames, ``close`` it.

    ``clock`` gives the time in Unix ms, for the heartbeat (tests pass their own).
    """

    def __init__(self, path: str, clock: Callable[[], int] = now_ms) -> None:
        self.path = path
        self.clock = clock
        self.width = 0
        self.height = 0
        #: The last frame :meth:`read` returned, 0 before the first.
        self.seq = 0
        #: Copies thrown away because the writer caught up with them.
        self.torn = 0
        self._mm: mmap.mmap | None = None
        self._view: memoryview | None = None

    @property
    def is_open(self) -> bool:
        return self._mm is not None

    @property
    def frame_bytes(self) -> int:
        return self.width * self.height * 4

    def open(self) -> None:
        """Maps the file. Raises :class:`ShmError` if it's missing, short, or not a v1 frame
        file."""
        self.close()
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except OSError as e:
            raise ShmError(f"can't open {self.path}: {e.strerror}") from e
        try:
            size = os.fstat(fd).st_size
            if size < HEADER:
                raise ShmError(f"{self.path} is too short for a frame file")
            mm = mmap.mmap(fd, 0, access=mmap.ACCESS_READ)
        except (OSError, ValueError) as e:
            raise ShmError(f"can't map {self.path}: {e}") from e
        finally:
            os.close(fd)
        magic, version, w, h = struct.unpack_from("<4sIII", mm, 0)
        if magic != MAGIC or version != VERSION:
            mm.close()
            raise ShmError(f"{self.path} isn't a version {VERSION} frame file")
        if w == 0 or h == 0 or size < HEADER + 2 * w * h * 4:
            mm.close()
            raise ShmError(f"{self.path} is shorter than its {w}x{h} frames")
        self._mm, self.width, self.height, self.seq = mm, w, h, 0
        self._view = memoryview(mm)

    def close(self) -> None:
        view, self._view = self._view, None
        mm, self._mm = self._mm, None
        # A copy function that kept a view of a slot keeps the map alive; it's freed with
        # that view instead.
        with contextlib.suppress(BufferError):
            if view is not None:
                view.release()
            if mm is not None:
                mm.close()

    def _u64(self, at: int) -> int:
        assert self._mm is not None
        return struct.unpack_from("<Q", self._mm, at)[0]

    def latest_seq(self) -> int:
        return self._u64(SEQ_AT)

    def heartbeat_age_ms(self) -> int:
        """How long ago the writer last touched the file."""
        return self.clock() - self._u64(HEARTBEAT_AT)

    def stale(self) -> bool:
        """Whether the engine has stopped writing: an old heartbeat, or the file gone."""
        if self._mm is None:
            return True
        if not os.path.exists(self.path):
            return True
        return self.heartbeat_age_ms() > STALE_MS

    def read(self, copy: Callable[[memoryview, int, int], T]) -> T | None:
        """The newest frame, if there's one since the last ``read``.

        ``copy(slot, width, height)`` must copy the BGRA bytes out of ``slot`` before it
        returns; the view is released afterwards. Returns what it returned, or None when
        there's no new frame or every try was torn.
        """
        if self._view is None:
            return None
        size = self.frame_bytes
        for _ in range(TORN_RETRIES):
            s = self.latest_seq()
            if s == 0 or s == self.seq:
                return None
            at = HEADER + (s % 2) * size
            with self._view[at : at + size] as slot:
                out = copy(slot, self.width, self.height)
            if self.latest_seq() <= s + 1:
                self.seq = s
                return out
            self.torn += 1
        return None
