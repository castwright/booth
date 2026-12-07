"""The bundles' cleanup_paths (castwright/booth#56) never drop what the booth uses.

Briefcase removes these globs from the macOS app and the .deb. Built bundles are also
checked in CI by scripts/check-qt-links.py; this catches the cheap mistakes first: a new
import of a dropped module, or a glob that reaches something kept.
"""

from __future__ import annotations

import re
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "castwright_booth"

#: What Qt WebEngine, the QML scenes and the platform plugins link, beyond what the booth
#: imports itself (otool -L / DT_NEEDED on PySide6 6.12).
LINKED = [
    "Concurrent",
    "DBus",
    "MultimediaQuick",
    "OpenGL",
    "Positioning",
    "PrintSupport",
    "Qml",
    "QmlMeta",
    "QmlModels",
    "QmlWorkerScript",
    "Quick",
    "Svg",
    "WaylandClient",
    "WebChannel",
    "WlShellIntegration",
    "XcbQpa",
]

KEPT_FILES = [
    "Qt/libexec/QtWebEngineProcess",
    "Qt/lib/QtWebEngineCore.framework/Helpers/QtWebEngineProcess.app",
    "Qt/lib/QtWebEngineCore.framework/Resources/qtwebengine_resources.pak",
    "Qt/resources/qtwebengine_resources.pak",
    "Qt/translations/qtwebengine_locales/en-US.pak",
    "Qt/translations/qtbase_en.qm",
    "Qt/lib/libavcodec.63.dylib",
    "Qt/lib/libavcodec.so.63",
    "Qt/lib/libicuuc.so.73",
    "Qt/lib/libQt6FFmpegStub-va.so.2",
    "Qt/plugins/platforms/libqcocoa.dylib",
    "Qt/plugins/platforms/libqxcb.so",
    "Qt/plugins/platforms/libqwayland.so",
    "Qt/plugins/multimedia/libffmpegmediaplugin.so",
    "Qt/plugins/tls/libqsecuretransportbackend.dylib",
    "Qt/plugins/tls/libqopensslbackend.so",
    "Qt/plugins/imageformats/libqjpeg.dylib",
    "Qt/plugins/imageformats/libqsvg.so",
    "Qt/plugins/wayland-shell-integration/libxdg-shell.so",
    "Qt/qml/QtQuick/qmldir",
    "Qt/qml/QtQuick/Window/qmldir",
    "Qt/qml/QtMultimedia/qmldir",
    "Qt/qml/QtQml/qmldir",
    "Qt/qml/QtQml/WorkerScript/qmldir",
    "__init__.py",
    "_config.py",
    "libpyside6.abi3.6.12.dylib",
    "libpyside6qml.abi3.so.6.12",
]


def cleanup_paths() -> list[str]:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
    return cfg["tool"]["briefcase"]["app"]["castwright-desk"]["cleanup_paths"]


def imported_modules() -> set[str]:
    """Qt modules the booth's Python imports and its QML scenes use."""
    names = set()
    for f in SRC.rglob("*.py"):
        names |= set(re.findall(r"PySide6\.Qt(\w+)", f.read_text()))
    for f in SRC.rglob("*.qml"):
        names |= set(re.findall(r"^\s*import\s+Qt(\w+)", f.read_text(), re.MULTILINE))
    return names


def matches(path: list[str], glob: str) -> bool:
    """Whether Briefcase's ``bundle.glob(glob)`` finds ``path``: a leading ``**`` takes any
    folders, and each other part matches one name, as in pathlib."""
    parts = glob.split("/")
    assert parts[0] == "**" and "**" not in parts[1:], glob
    parts = parts[1:]
    tail = path[-len(parts) :]
    return len(tail) == len(parts) and all(map(fnmatchcase, tail, parts))


def dropped(rel: str) -> list[str]:
    """The globs that would remove app_packages/PySide6/<rel>, or a folder above it."""
    path = ["bundle", "app_packages", "PySide6", *rel.split("/")]
    return [g for g in cleanup_paths() for n in range(4, len(path) + 1) if matches(path[:n], g)]


def kept_paths() -> list[str]:
    modules = imported_modules() | set(LINKED)
    paths = list(KEPT_FILES)
    for m in sorted(modules):
        paths += [f"Qt/lib/Qt{m}.framework/Versions/A/Qt{m}", f"Qt/lib/libQt6{m}.so.6"]
    for m in sorted(imported_modules()):
        paths.append(f"Qt{m}.abi3.so")
    return paths


def test_the_booth_imports_what_the_list_expects():
    # A new module here needs its dependencies checked before it ships (booth#56).
    assert imported_modules() == {
        "Core",
        "Gui",
        "Multimedia",
        "Network",
        "Quick",
        "QuickWidgets",
        "WebEngineCore",
        "WebEngineWidgets",
        "WebSockets",
        "Widgets",
    }


def test_no_cleanup_glob_reaches_anything_kept():
    hits = {p: dropped(p) for p in kept_paths()}
    assert {p: g for p, g in hits.items() if g} == {}


def test_the_unused_modules_do_go():
    for rel in [
        "Qt3DCore.abi3.so",
        "QtCharts.pyi",
        "Designer.app",
        "Qt/lib/QtQuick3D.framework",
        "Qt/lib/libQt6Quick3D.so.6",
        "Qt/lib/QtPdf.framework",
        "Qt/lib/QtTest.framework",
        "Qt/lib/libQt6QuickTest.so.6",
        "Qt/lib/libavcodec.63.1.102.dylib",
        "Qt/lib/libavcodec.so",
        "Qt/lib/libavcodec.so.63.1.102",
        "Qt/qml/QtQuick/Controls/qmldir",
        "Qt/qml/QtWebEngine/qmldir",
        "Qt/plugins/imageformats/libqpdf.dylib",
        "Qt/libexec/rcc",
    ]:
        assert dropped(rel), rel
