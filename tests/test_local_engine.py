import os
import subprocess
import sys
from pathlib import Path

import pytest

from castwright_booth.local_engine import (
    ENV_ENGINE,
    LocalEngine,
    LocalEngineError,
    bundled_engine,
    config_path,
    this_machines_engine,
    token_path,
)


def _exe(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("#!/bin/sh\n")
    p.chmod(0o755)
    return p


def test_finds_the_engine_inside_the_app_bundle(tmp_path):
    contents = tmp_path / "Castwright Booth.app" / "Contents"
    exe = _exe(contents / "MacOS" / "Castwright Booth")
    engine = _exe(contents / "Resources" / "engine" / "castwright-engine")
    assert bundled_engine(str(exe), env={}) == engine.resolve()


def test_no_bundled_engine_means_none(tmp_path):
    contents = tmp_path / "Castwright Booth.app" / "Contents"
    exe = _exe(contents / "MacOS" / "Castwright Booth")
    assert bundled_engine(str(exe), env={}) is None
    # Outside an app bundle (a dev checkout, the .deb) there's nothing to look for.
    assert bundled_engine(sys.executable, env={}) is None


def test_the_environment_names_another_engine(tmp_path):
    engine = _exe(tmp_path / "castwright-engine")
    assert bundled_engine("/nowhere", env={ENV_ENGINE: str(engine)}) == engine
    assert bundled_engine("/nowhere", env={ENV_ENGINE: str(tmp_path / "missing")}) is None


def test_the_engine_gets_loopback_the_token_file_and_the_users_config(tmp_path):
    e = LocalEngine(tmp_path / "castwright-engine", home=tmp_path)
    env = e.environment({"CASTWRIGHT_CONFIG": "/stale.toml", "PATH": "/bin"})
    assert env["CASTWRIGHT_BIND"] == "127.0.0.1:4466"
    assert env["CASTWRIGHT_API_TOKEN_FILE"] == str(token_path(tmp_path))
    assert "CASTWRIGHT_CONFIG" not in env  # no config yet: the engine starts empty
    assert env["PATH"] == "/bin"
    config_path(tmp_path).parent.mkdir(parents=True)
    config_path(tmp_path).write_text("")
    assert e.environment({})["CASTWRIGHT_CONFIG"] == str(config_path(tmp_path))


def test_an_engine_already_on_the_port_is_left_alone(tmp_path):
    started = []
    e = LocalEngine(
        tmp_path / "x",
        home=tmp_path,
        popen=lambda *a, **k: started.append(a),
        is_open=lambda h, p: True,
    )
    e.start()
    assert started == []
    token_path(tmp_path).parent.mkdir(parents=True)
    token_path(tmp_path).write_text("secret\n")
    c = e.connection(timeout=0.5)
    assert (c.url, c.token) == ("http://127.0.0.1:4466", "secret")
    e.stop()


@pytest.mark.skipif(os.name != "posix", reason="a shell script stands in for the engine")
def test_starts_connects_and_stops_a_real_process(tmp_path):
    # A stand-in engine: writes its token, then waits for SIGINT like the real one.
    fake = tmp_path / "castwright-engine"
    fake.write_text(
        "#!/bin/sh\n"
        'mkdir -p "$(dirname "$CASTWRIGHT_API_TOKEN_FILE")"\n'
        'echo t0k > "$CASTWRIGHT_API_TOKEN_FILE"\n'
        "trap 'echo stopped > \"$HOME_MARK\"; exit 0' INT\n"
        "while :; do sleep 0.05; done\n"
    )
    fake.chmod(0o755)
    mark = tmp_path / "mark"
    opened = {"n": 0}

    def is_open(_h, _p):
        opened["n"] += 1
        return opened["n"] > 1  # free before start, answering after

    def popen(args, env, **kw):
        env = {**env, "HOME_MARK": str(mark)}
        return subprocess.Popen(args, env=env, **kw)

    e = LocalEngine(fake, home=tmp_path, popen=popen, is_open=is_open)
    e.start()
    assert e.running
    assert e.connection(timeout=5).token == "t0k"
    e.stop(timeout=5)
    assert not e.running
    assert mark.read_text().strip() == "stopped"
    assert (tmp_path / "Library" / "Logs" / "Castwright" / "engine.log").exists() or (
        tmp_path / ".local" / "state" / "castwright" / "engine.log"
    ).exists()


def test_an_engine_that_exits_says_so(tmp_path):
    fake = _exe(tmp_path / "castwright-engine")
    fake.write_text("#!/bin/sh\nexit 3\n")
    e = LocalEngine(fake, home=tmp_path, is_open=lambda h, p: False)
    e.start()
    with pytest.raises(LocalEngineError, match="exited"):
        e.connection(timeout=5)
    e.stop()


def test_this_machines_engine_is_the_one_its_token_file_names(tmp_path):
    t = token_path(tmp_path)
    t.parent.mkdir(parents=True)
    t.write_text("abc123\n")
    c = this_machines_engine(tmp_path)
    assert c is not None
    assert (c.url, c.token) == ("http://127.0.0.1:4466", "abc123")


def test_no_token_file_means_no_engine_here(tmp_path):
    assert this_machines_engine(tmp_path) is None
    t = token_path(tmp_path)
    t.parent.mkdir(parents=True)
    t.write_text("  \n")
    assert this_machines_engine(tmp_path) is None
