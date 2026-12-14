"""The engine that ships inside the booth's macOS app, started when no engine is set up.

The macOS build puts a universal engine bundle at ``Castwright Booth.app/Contents/Resources/
engine/`` when the castwright release has one (``scripts/fetch-macos-engine.sh``). When the
booth starts with no saved connection and no ``CASTWRIGHT_BOOTH_URL``, and that engine is
there, the booth starts it on ``127.0.0.1:4466`` with the user's config
(``~/.config/castwright/castwright.toml``, if it exists), connects to it, and stops it on
quit. The engine is the booth's child: it never outlives the app.

``CASTWRIGHT_BOOTH_ENGINE`` names another engine binary to start the same way (a test, a
build from source). Without a bundled engine nothing changes: the booth asks for an address.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, Any

from .connection import Connection

_log = logging.getLogger(__name__)

ENV_ENGINE = "CASTWRIGHT_BOOTH_ENGINE"
#: Loopback only: the bundled engine is for this Mac's booth.
HOST = "127.0.0.1"
PORT = 4466
ENGINE_NAME = "castwright-engine"


class LocalEngineError(Exception):
    """The bundled engine didn't start. The message says why, plainly."""


def bundled_engine(
    executable: str | None = None, env: Mapping[str, str] | None = None
) -> Path | None:
    """The engine to start: ``CASTWRIGHT_BOOTH_ENGINE``, or the one in the app bundle."""
    env = os.environ if env is None else env
    override = env.get(ENV_ENGINE, "").strip()
    if override:
        p = Path(override)
        return p if _runnable(p) else None
    exe = Path(executable or sys.executable).resolve()
    for parent in exe.parents:
        if parent.name == "Contents":
            p = parent / "Resources" / "engine" / ENGINE_NAME
            return p if _runnable(p) else None
    return None


def _runnable(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def config_path(home: Path) -> Path:
    return home / ".config" / "castwright" / "castwright.toml"


def token_path(home: Path) -> Path:
    """The engine's own default token file, so ``castwright-engine control-url`` agrees."""
    return home / ".local" / "state" / "castwright" / "api-token"


def this_machines_engine(home: Path | None = None) -> Connection | None:
    """The engine already set up on this machine: ``127.0.0.1:4466`` with the token the
    engine keeps in its default token file. ``None`` when there's no token file (no engine
    has run here as this user). The booth falls back to it when nothing else is set up, so a
    plain launcher connects without a wrapper script; if the engine is down, the booth keeps
    retrying until it's back."""
    token_file = token_path(home or Path.home())
    try:
        token = token_file.read_text().strip()
    except OSError:
        return None
    if not token:
        return None
    return Connection(url=f"http://{HOST}:{PORT}", token=token)


def log_path(home: Path) -> Path:
    if sys.platform == "darwin":
        return home / "Library" / "Logs" / "Castwright" / "engine.log"
    return home / ".local" / "state" / "castwright" / "engine.log"


def port_open(host: str, port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class LocalEngine:
    """One bundled engine process: start, the connection to it, stop."""

    def __init__(
        self,
        program: Path,
        home: Path | None = None,
        port: int = PORT,
        popen: Callable[..., Any] = subprocess.Popen,
        is_open: Callable[[str, int], bool] = port_open,
    ) -> None:
        self.program = program
        self.home = home or Path.home()
        self.port = port
        self._popen = popen
        self._is_open = is_open
        self._proc: Any = None
        self._log: IO[bytes] | None = None

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}"

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def environment(self, base: Mapping[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ if base is None else base)
        env["CASTWRIGHT_BIND"] = f"{HOST}:{self.port}"
        env["CASTWRIGHT_API_TOKEN_FILE"] = str(token_path(self.home))
        config = config_path(self.home)
        if config.is_file():
            env["CASTWRIGHT_CONFIG"] = str(config)
        else:
            env.pop("CASTWRIGHT_CONFIG", None)
        return env

    def start(self) -> None:
        """Start the engine, unless one already answers on the port (the user's own)."""
        if self._is_open(HOST, self.port):
            _log.info("an engine already answers on %s; not starting the bundled one", self.url)
            return
        log = log_path(self.home)
        log.parent.mkdir(parents=True, exist_ok=True)
        self._log = log.open("ab")
        _log.info("starting the bundled engine %s (log: %s)", self.program, log)
        try:
            self._proc = self._popen(
                [str(self.program)],
                env=self.environment(),
                stdin=subprocess.DEVNULL,
                stdout=self._log,
                stderr=subprocess.STDOUT,
                cwd=str(self.home),
            )
        except OSError as e:
            self._close_log()
            raise LocalEngineError(f"couldn't start {self.program}: {e.strerror or e}") from e

    def connection(self, timeout: float = 10.0) -> Connection:
        """The connection, once the engine has written its token and opened its port."""
        token_file = token_path(self.home)
        deadline = time.monotonic() + timeout
        while True:
            if self._proc is not None and self._proc.poll() is not None:
                raise LocalEngineError(
                    f"the bundled engine exited ({self._proc.returncode}); "
                    f"see {log_path(self.home)}"
                )
            if token_file.is_file() and self._is_open(HOST, self.port):
                return Connection(url=self.url, token=token_file.read_text().strip())
            if time.monotonic() > deadline:
                raise LocalEngineError(
                    f"the bundled engine didn't answer on {self.url} in {timeout:.0f} s; "
                    f"see {log_path(self.home)}"
                )
            time.sleep(0.1)

    def stop(self, timeout: float = 10.0) -> None:
        """Ask the engine to stop (SIGINT, as Ctrl-C would), and kill it if it doesn't."""
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _log.warning("the bundled engine didn't stop in %.0f s; killing it", timeout)
                proc.kill()
                proc.wait()
        self._close_log()

    def _close_log(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None
