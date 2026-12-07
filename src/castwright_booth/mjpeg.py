"""Splitting the engine's ``GET /preview`` stream into JPEGs, for a booth on another machine.

The stream is ``multipart/x-mixed-replace; boundary=cwframe``. Each part is::

    --cwframe\\r\\n
    Content-Type: image/jpeg\\r\\n
    Content-Length: 12345\\r\\n
    \\r\\n
    <the JPEG>\\r\\n

The engine always sends ``Content-Length``. A part without one is cut at the next boundary,
the way browsers read these streams.
"""

from __future__ import annotations

import re

DEFAULT_BOUNDARY = "cwframe"
#: A part's headers longer than this mean the stream isn't what it claims to be.
MAX_HEADERS = 8192
#: Bytes held while looking for a part's end: anything bigger is dropped.
MAX_PART = 16 * 1024 * 1024


def boundary_of(content_type: str) -> str:
    """The boundary in a ``multipart/x-mixed-replace`` content type."""
    m = re.search(r'boundary="?([^";]+)"?', content_type or "", re.IGNORECASE)
    b = m.group(1).strip() if m else DEFAULT_BOUNDARY
    return b[2:] if b.startswith("--") else b


class MjpegParser:
    """Feed it the bytes as they come; it hands back each whole JPEG."""

    def __init__(self, boundary: str = DEFAULT_BOUNDARY) -> None:
        self._delim = b"--" + boundary.encode("latin-1")
        self._buf = bytearray()
        #: The current part's body length, once its headers are read; -1 if it gave none.
        self._length: int | None = None
        self.dropped = 0

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        frames: list[bytes] = []
        while True:
            if self._length is None:
                if not self._read_headers():
                    break
            elif self._length >= 0:
                if len(self._buf) < self._length:
                    break
                frames.append(bytes(self._buf[: self._length]))
                del self._buf[: self._length]
                self._length = None
            else:
                end = self._buf.find(b"\r\n" + self._delim)
                if end < 0:
                    if len(self._buf) > MAX_PART:
                        self._buf.clear()
                        self._length = None
                        self.dropped += 1
                    break
                frames.append(bytes(self._buf[:end]))
                del self._buf[:end]
                self._length = None
        return frames

    def _read_headers(self) -> bool:
        """Finds the next boundary and reads the part's headers. False until they're all in."""
        start = self._buf.find(self._delim)
        if start < 0:
            # Keep a tail that might be the start of a boundary split across reads.
            keep = len(self._delim) - 1
            if len(self._buf) > keep:
                del self._buf[: len(self._buf) - keep]
            return False
        end = self._buf.find(b"\r\n\r\n", start)
        if end < 0:
            if len(self._buf) - start > MAX_HEADERS:
                del self._buf[: start + len(self._delim)]
                self.dropped += 1
            return False
        head = bytes(self._buf[start + len(self._delim) : end]).decode("latin-1")
        del self._buf[: end + 4]
        length = -1
        for line in head.split("\r\n"):
            name, _, value = line.partition(":")
            if name.strip().lower() == "content-length":
                try:
                    length = int(value.strip())
                except ValueError:
                    length = -1
        self._length = length if 0 <= length <= MAX_PART else -1
        return True
