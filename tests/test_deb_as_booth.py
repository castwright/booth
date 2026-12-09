"""scripts/deb-as-booth.py repacks Briefcase's .deb as castwright-booth (booth#73).

The renaming is tested on a fake unpacked tree, so it runs without dpkg-deb. CI's
`.deb installs and starts` job installs the real one over a castwright-desk 0.1.0.
"""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "deb-as-booth.py"

CONTROL = """\
Package: castwright-desk
Version: 0.1.0-1~ubuntu-resolute
Architecture: amd64
Maintainer: Aaron Cupp <mrcupp@mrcupp.com>
Homepage: https://github.com/castwright/booth
Description: Control app for the Castwright broadcast engine.
 Castwright booth is the control room.
Depends: libc6 (>=2.42), libpython3.14
Section: utils
Priority: optional
"""

DESKTOP = """\
[Desktop Entry]
Type=Application
Name=Castwright
Exec=/usr/bin/castwright-desk %F
Icon=com.castwright.castwright-desk
StartupWMClass=castwright-desk
"""


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("deb_as_booth", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["deb_as_booth"] = mod
    spec.loader.exec_module(mod)
    return mod


def fields(control: str) -> dict[str, str]:
    return dict(
        line.split(": ", 1) for line in control.splitlines() if line and not line[0].isspace()
    )


def test_control_takes_over_from_the_old_package(script):
    f = fields(script.rewrite_control(CONTROL))
    assert f["Package"] == "castwright-booth"
    assert f["Conflicts"] == f["Replaces"] == f["Provides"] == "castwright-desk"
    # Briefcase's own dependencies stay; the engine joins them.
    assert f["Depends"].split(", ")[-1] == "castwright-engine"
    assert f["Depends"].startswith("libc6")
    # Everything else is Briefcase's, untouched.
    assert f["Version"] == "0.1.0-1~ubuntu-resolute"
    assert f["Maintainer"] == "Aaron Cupp <mrcupp@mrcupp.com>"
    assert " Castwright booth is the control room." in script.rewrite_control(CONTROL)


def test_control_refuses_fields_it_would_clobber(script):
    with pytest.raises(SystemExit):
        script.rewrite_control(CONTROL + "Conflicts: something\n")


def test_tree_is_renamed_with_the_old_command_kept(script, tmp_path):
    (tmp_path / "DEBIAN").mkdir()
    (tmp_path / "DEBIAN" / "control").write_text(CONTROL)
    bindir = tmp_path / "usr" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "castwright-desk").write_bytes(b"\x7fELF launcher")
    lib = tmp_path / "usr" / "lib" / "castwright-desk" / "app"
    lib.mkdir(parents=True)
    doc = tmp_path / "usr" / "share" / "doc" / "castwright-desk"
    doc.mkdir(parents=True)
    (doc / "copyright").write_text("AGPL")
    man = tmp_path / "usr" / "share" / "man" / "man1"
    man.mkdir(parents=True)
    (man / "castwright-desk.1.gz").write_bytes(b"man")
    apps = tmp_path / "usr" / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / "com.castwright.castwright-desk.desktop").write_text(DESKTOP)

    script.rename_tree(tmp_path)

    assert fields((tmp_path / "DEBIAN" / "control").read_text())["Package"] == "castwright-booth"
    assert (bindir / "castwright-booth").read_bytes() == b"\x7fELF launcher"
    assert (bindir / "castwright-desk").is_symlink()
    assert (bindir / "castwright-desk").readlink() == Path("castwright-booth")
    # The launcher finds Python under the app key's lib folder, which stays.
    assert lib.is_dir()
    assert (tmp_path / "usr/share/doc/castwright-booth/copyright").read_text() == "AGPL"
    assert not doc.exists()
    assert (man / "castwright-booth.1.gz").read_bytes() == b"man"
    assert (man / "castwright-desk.1.gz").readlink() == Path("castwright-booth.1.gz")
    # The desktop file keeps its name (the app id) and its icon, and runs the new command.
    desktop = (apps / "com.castwright.castwright-desk.desktop").read_text()
    assert "Exec=/usr/bin/castwright-booth %F" in desktop
    assert "Icon=com.castwright.castwright-desk" in desktop
    assert "StartupWMClass=castwright-booth" in desktop


def test_the_maintainer_has_an_address():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    # Briefcase writes the first author as the .deb's Maintainer.
    author = pyproject["project"]["authors"][0]
    assert author["name"] and "@" in author["email"]
