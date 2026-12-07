"""scripts/macos-sign.py signs a bundle from the inside out (booth#35).

Only the planning is tested, on a fake bundle: it runs anywhere, codesign or not.
"""

from __future__ import annotations

import importlib.util
import plistlib
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "macos-sign.py"

# Little-endian 64-bit Mach-O headers: magic, cputype, cpusubtype, filetype.
DYLIB = bytes.fromhex("cffaedfe") + bytes(8) + (6).to_bytes(4, "little") + bytes(16)
EXECUTE = bytes.fromhex("cffaedfe") + bytes(8) + (2).to_bytes(4, "little") + bytes(16)
BITCODE = bytes.fromhex("dec0170b") + bytes(28)  # LLVM bitcode wrapper
OBJECT = bytes.fromhex("cffaedfe") + bytes(8) + (1).to_bytes(4, "little") + bytes(16)


def fat(slice_: bytes) -> bytes:
    """A one-slice universal binary around slice_."""
    header = bytes.fromhex("cafebabe") + (1).to_bytes(4, "big")
    arch = bytes(8) + (4096).to_bytes(4, "big") + len(slice_).to_bytes(4, "big") + bytes(4)
    return (header + arch).ljust(4096, b"\0") + slice_


@pytest.fixture(scope="module")
def sign():
    spec = importlib.util.spec_from_file_location("macos_sign", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["macos_sign"] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, data: bytes = b"") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def app_bundle(root: Path, name: str, exe: str) -> Path:
    write(root / name / "Contents" / "Info.plist", plistlib.dumps({"CFBundleExecutable": exe}))
    write(root / name / "Contents" / "MacOS" / exe, EXECUTE)
    return root / name


@pytest.fixture
def app(tmp_path: Path) -> Path:
    """The shape of Castwright.app: Python.framework, PySide6's flattened Qt
    frameworks (wheels can't hold symlinks, so Helpers/ is a real copy),
    extension modules, a stray .o and a symlink."""
    app = app_bundle(tmp_path, "Castwright.app", "Castwright")
    c = app / "Contents"
    write(c / "Frameworks/Python.framework/Versions/3.13/Python", DYLIB)
    write(c / "Frameworks/Python.framework/Versions/3.13/lib/python3.13/lib-dynload/_ssl.so", DYLIB)
    qt = c / "Resources/app_packages/PySide6/Qt/lib"
    write(qt / "QtCore.framework/Versions/A/QtCore", fat(DYLIB))
    core = qt / "QtWebEngineCore.framework"
    write(core / "Versions/A/QtWebEngineCore", fat(DYLIB))
    app_bundle(core / "Versions/A/Helpers", "QtWebEngineProcess.app", "QtWebEngineProcess")
    app_bundle(core / "Helpers", "QtWebEngineProcess.app", "QtWebEngineProcess")
    pkgs = c / "Resources/app_packages"
    write(pkgs / "PySide6/QtCore.abi3.so", fat(DYLIB))
    write(pkgs / "PySide6/Qt/plugins/platforms/libqcocoa.dylib", DYLIB)
    write(pkgs / "PySide6/Qt/qml/objects-RelWithDebInfo/init.cpp.o", fat(OBJECT))
    # Python's config/python.o: a universal wrapper around LLVM bitcode.
    write(c / "Frameworks/Python.framework/Versions/3.13/lib/config/python.o", fat(BITCODE))
    write(pkgs / "PySide6/__init__.py", b"cafebabe is not a magic in text")
    write(pkgs / "Thing.class", bytes.fromhex("cafebabe") + (52).to_bytes(4, "big"))
    (pkgs / "PySide6/libalias.dylib").symlink_to("Qt/plugins/platforms/libqcocoa.dylib")
    return app


def flat(groups) -> list[Path]:
    return [t.path for g in groups for t in g]


def test_every_piece_of_code_once_and_nothing_else(sign, app: Path):
    """Every Mach-O file on its own, .o and bundle binaries too: Apple's notary
    service rejected a build that left them to their bundles (booth#55)."""
    c = app.resolve() / "Contents"
    qt = c / "Resources/app_packages/PySide6/Qt/lib"
    core = qt / "QtWebEngineCore.framework"
    paths = flat(sign.plan(app, None))
    assert len(paths) == len(set(paths))
    assert set(paths) == {
        c / "MacOS/Castwright",
        c / "Frameworks/Python.framework/Versions/3.13/Python",
        qt / "QtCore.framework/Versions/A/QtCore",
        core / "Versions/A/QtWebEngineCore",
        core / "Versions/A/Helpers/QtWebEngineProcess.app/Contents/MacOS/QtWebEngineProcess",
        core / "Helpers/QtWebEngineProcess.app/Contents/MacOS/QtWebEngineProcess",
        c / "Resources/app_packages/PySide6/Qt/qml/objects-RelWithDebInfo/init.cpp.o",
        c / "Frameworks/Python.framework/Versions/3.13/lib/config/python.o",
        c / "Frameworks/Python.framework",
        c / "Frameworks/Python.framework/Versions/3.13/lib/python3.13/lib-dynload/_ssl.so",
        qt / "QtCore.framework",
        qt / "QtWebEngineCore.framework",
        qt / "QtWebEngineCore.framework/Versions/A/Helpers/QtWebEngineProcess.app",
        qt / "QtWebEngineCore.framework/Helpers/QtWebEngineProcess.app",
        c / "Resources/app_packages/PySide6/QtCore.abi3.so",
        c / "Resources/app_packages/PySide6/Qt/plugins/platforms/libqcocoa.dylib",
        app.resolve(),
    }


def test_inside_out(sign, app: Path):
    """Nothing is signed before code it contains."""
    paths = flat(sign.plan(app, None))
    for i, outer in enumerate(paths):
        for inner in paths[i + 1 :]:
            assert outer not in inner.parents, f"{outer} signed before {inner}"
    assert paths[-1] == app.resolve()


def test_groups_hold_no_bundle_and_its_contents(sign, app: Path):
    """Each group is signed in parallel, so none may contain another's member."""
    for group in sign.plan(app, None):
        paths = [t.path for t in group]
        for a in paths:
            assert not any(a in b.parents for b in paths)


def test_entitlements(sign, app: Path, tmp_path: Path):
    ent = write(tmp_path / "app.entitlements")
    targets = [t for g in sign.plan(app, ent) for t in g]
    by_path = {t.path: t.entitlements for t in targets}
    assert by_path[app.resolve()] == ent
    helpers = [t for t in targets if t.path.name == "QtWebEngineProcess.app"]
    assert len(helpers) == 2
    assert all(t.entitlements == sign.WEBENGINE_ENTITLEMENTS for t in helpers)
    assert sign.WEBENGINE_ENTITLEMENTS.is_file()
    others = [t for t in targets if t.path != app.resolve() and t not in helpers]
    assert others
    assert all(t.entitlements is None for t in others)


def test_codesign_options(sign, tmp_path: Path):
    t = sign.Target(tmp_path / "x.dylib", None)
    adhoc = sign.codesign_command(t, "-")
    assert adhoc[:6] == ["codesign", "--force", "--sign", "-", "--options", "runtime"]
    assert "--timestamp=none" in adhoc
    assert "--deep" not in adhoc
    real = sign.codesign_command(sign.Target(t.path, tmp_path / "e.plist"), "ABC123")
    assert "--timestamp" in real
    assert real[real.index("--entitlements") + 1] == str(tmp_path / "e.plist")


def test_dry_run_signs_nothing(sign, app: Path, capsys, monkeypatch):
    monkeypatch.setattr(sign.subprocess, "run", lambda *a, **k: pytest.fail("ran codesign"))
    assert sign.main([str(app), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "17 targets in" in out
    assert out.index("QtWebEngineProcess.app") < out.index("QtWebEngineCore.framework\n")
