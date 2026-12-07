"""Which engine the booth talks to, and its token.

The address goes in the booth's config folder and the token in the system keyring, under the
service ``castwright-desk`` keyed by the engine's URL. Those are the entries the Tauri desk
used, so a machine that ran it connects straight away. The service keeps that name after the
rename to booth, so nobody has to sign in again.

A booth started by a script (the bench's, a test) can skip the keyring: ``CASTWRIGHT_BOOTH_URL``
and ``CASTWRIGHT_BOOTH_TOKEN_FILE`` name the engine and a file holding its token, the way the
engine reads ``CASTWRIGHT_API_TOKEN_FILE``. The old ``CASTWRIGHT_DESK_URL`` and
``CASTWRIGHT_DESK_TOKEN_FILE`` still work when the booth's aren't set.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

KEYRING_SERVICE = "castwright-desk"
ENV_URL = "CASTWRIGHT_BOOTH_URL"
ENV_TOKEN_FILE = "CASTWRIGHT_BOOTH_TOKEN_FILE"
#: The names from before the rename, read when the booth's aren't set.
LEGACY_ENV_URL = "CASTWRIGHT_DESK_URL"
LEGACY_ENV_TOKEN_FILE = "CASTWRIGHT_DESK_TOKEN_FILE"


class SavedConnectionError(Exception):
    """The saved connection couldn't be read or written. The message says why, plainly."""


@dataclass(frozen=True)
class Connection:
    #: The engine's base URL, like ``http://192.168.7.112:4466``: no path, no trailing slash.
    url: str
    token: str

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc

    def ws_url(self) -> str:
        """``/ws`` on the engine, with the token as a query, the way the Tauri desk sends it."""
        parts = urlsplit(self.url)
        scheme = "wss" if parts.scheme == "https" else "ws"
        return f"{scheme}://{parts.netloc}/ws?token={quote(self.token, safe='')}"

    def http_url(self, path: str) -> str:
        return self.url + path


def parse_connection(text: str, token: str = "") -> Connection | None:
    """What the user typed or pasted: a bare ``host:port``, a URL, or the link
    ``castwright-engine control-url`` prints (``http://host:port/#token=…``)."""
    raw = text.strip()
    if not raw:
        return None
    if not re.match(r"^[a-z]+://", raw, re.IGNORECASE):
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        _ = parts.port  # raises on a port that isn't a number
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    from_link = parse_qs(parts.fragment).get("token", [""])[0]
    return Connection(
        url=f"{parts.scheme.lower()}://{parts.netloc}",
        token=(token.strip() or from_link).strip(),
    )


def from_env(env: Mapping[str, str]) -> Connection | None:
    """The connection the environment names, if it names one."""
    url_var, token_var = ENV_URL, ENV_TOKEN_FILE
    if not env.get(ENV_URL, "").strip():
        url_var, token_var = LEGACY_ENV_URL, LEGACY_ENV_TOKEN_FILE
    url = env.get(url_var, "").strip()
    if not url:
        return None
    token = ""
    path = env.get(token_var, "")
    if path:
        try:
            token = Path(path).read_text().strip()
        except OSError as e:
            raise SavedConnectionError(f"{path}: {e.strerror or e}") from e
    return Connection(url=url.rstrip("/"), token=token)


def tauri_config_dirs() -> tuple[Path, ...]:
    """Where the Tauri desk (``com.castwright.desk``) kept its config, on Linux and macOS."""
    home = Path.home()
    return (
        home / ".config" / "com.castwright.desk",
        home / "Library" / "Application Support" / "com.castwright.desk",
    )


class ConnectionStore:
    """The saved connection: ``connection.json`` (the URL) plus the keyring (the token)."""

    def __init__(
        self,
        config_dir: Path,
        keyring_module=None,
        legacy_dirs: tuple[Path, ...] = (),
    ) -> None:
        self.path = Path(config_dir) / "connection.json"
        #: Where the Tauri desk kept its ``connection.json``, read when this booth has none.
        self.legacy = tuple(Path(d) / "connection.json" for d in legacy_dirs)
        self._keyring = keyring_module

    @property
    def keyring(self):
        if self._keyring is None:
            import keyring

            self._keyring = keyring
        return self._keyring

    def load(self, env: Mapping[str, str] | None = None) -> Connection | None:
        c = from_env(os.environ if env is None else env)
        if c is not None:
            return c
        path = next((p for p in (self.path, *self.legacy) if p.exists()), None)
        if path is None:
            return None
        try:
            url = json.loads(path.read_text())["url"]
            if not isinstance(url, str) or not url:
                raise ValueError("no engine address in it")
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise SavedConnectionError(f"{path}: {e}") from e
        try:
            token = self.keyring.get_password(KEYRING_SERVICE, url) or ""
        except Exception as e:
            why = f"couldn't read the engine token from the keyring: {e}"
            raise SavedConnectionError(why) from e
        return Connection(url=url, token=token)

    def save(self, c: Connection) -> None:
        try:
            if c.token:
                self.keyring.set_password(KEYRING_SERVICE, c.url, c.token)
            else:
                try:
                    self.keyring.delete_password(KEYRING_SERVICE, c.url)
                except Exception as e:
                    if type(e).__name__ != "PasswordDeleteError":
                        raise
        except Exception as e:
            raise SavedConnectionError(f"couldn't save the engine token to the keyring: {e}") from e
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"url": c.url}, indent=2))
