#!/usr/bin/env python3
"""Sign Castwright Booth.app from the inside out, for Gatekeeper and notarization.

    scripts/macos-sign.py APP --entitlements APP.entitlements [--identity ID] [--dry-run]

Signs every piece of code in the bundle on its own, deepest first, then the
bundle itself: every Mach-O file (dylibs, Python extension modules,
executables, framework binaries, even compiler .o files the notary service
checks), then each nested bundle (Qt's .framework bundles and
QtWebEngineProcess.app), then the app. Never `codesign --deep`: it signs
nested code with the outer bundle's entitlements and options, and Apple
advises against it.

Every signature uses the hardened runtime, ad-hoc included, so a build without
a certificate runs the same way the notarized one does. QtWebEngineProcess.app
gets packaging/macos/QtWebEngineProcess.entitlements (V8 needs JIT); the app
gets --entitlements (Briefcase writes it from pyproject.toml); everything else
gets none.

--identity is a Developer ID Application identity (name or SHA-1), or "-" for
ad-hoc (the default). A real identity also gets a secure timestamp, which
notarization requires.

--dry-run prints the signing order and runs nothing. Standard library only, so
it runs on any Mac with Python 3.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEBENGINE_ENTITLEMENTS = HERE.parent / "packaging" / "macos" / "QtWebEngineProcess.entitlements"

# Mach-O thin (32/64-bit, either byte order) and fat (universal) magics.
MACHO_MAGICS = {
    bytes.fromhex(m)
    for m in ("feedface", "feedfacf", "cefaedfe", "cffaedfe", "cafebabe", "bebafeca")
}
FAT_MAGIC = bytes.fromhex("cafebabe")
BUNDLE_SUFFIXES = (".app", ".framework")


@dataclass(frozen=True)
class Target:
    path: Path
    entitlements: Path | None

    @property
    def depth(self) -> int:
        return len(self.path.parts)


def is_macho(path: Path) -> bool:
    """A thin or universal Mach-O file: what codesign signs and notarization checks.

    A universal file counts whatever its slices hold: Python.framework's
    python.o wraps LLVM bitcode, and the notary service still wants it signed.
    """
    try:
        with path.open("rb") as f:
            head = f.read(8)
    except OSError:
        return False
    magic = head[:4]
    if magic not in MACHO_MAGICS:
        return False
    if magic in (FAT_MAGIC, FAT_MAGIC[::-1]):
        nfat = int.from_bytes(head[4:8], "big" if magic == FAT_MAGIC else "little")
        # Java class files share the fat magic; there this word is the class
        # version (>= 45), never a small slice count.
        return 0 < nfat < 20
    return True


def walk(root: Path) -> Iterable[tuple[Path, list[str], list[str]]]:
    """os.walk that never follows a symlink: a framework's Versions/Current,
    Helpers and Resources links would otherwise list the same code twice."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirs = [d for d in dirnames if not (here / d).is_symlink()]
        files = [f for f in filenames if not (here / f).is_symlink()]
        yield here, dirs, files


def nested_bundles(app: Path) -> list[Path]:
    return sorted(
        here / d
        for here, dirs, _ in walk(app / "Contents")
        for d in dirs
        if d.endswith(BUNDLE_SUFFIXES)
    )


def plan(app: Path, entitlements: Path | None) -> list[list[Target]]:
    """The signing order: groups that can be signed in parallel, deepest first.

    A bundle seals the code inside it, so everything in it must be signed
    before it is. A bundle's main binary is signed on its own first, then
    again, with the bundle's entitlements, when the bundle is. Sorting by
    path depth gives that order: a bundle's contents are always deeper than
    the bundle. Paths of equal depth can't contain each
    other, so each depth is one parallel group. The app is last, alone.
    """
    app = app.resolve()
    targets: list[Target] = []

    # Every Mach-O file on its own, a bundle's main binary included: PySide6's
    # frameworks come flattened out of the wheel (no Versions/Current link),
    # so signing QtCore.framework doesn't reach Versions/A/QtCore. The notary
    # service checks compiler .o files too, so they're signed as well.
    for here, _, files in walk(app / "Contents"):
        for name in files:
            path = here / name
            if is_macho(path):
                targets.append(Target(path, None))

    for bundle in nested_bundles(app):
        ent = WEBENGINE_ENTITLEMENTS if bundle.name == "QtWebEngineProcess.app" else None
        targets.append(Target(bundle, ent))

    groups: dict[int, list[Target]] = {}
    for t in targets:
        groups.setdefault(t.depth, []).append(t)
    ordered = [sorted(groups[d], key=lambda t: t.path) for d in sorted(groups, reverse=True)]
    ordered.append([Target(app, entitlements)])
    return ordered


def codesign_command(target: Target, identity: str) -> list[str]:
    cmd = ["codesign", "--force", "--sign", identity, "--options", "runtime"]
    cmd += ["--timestamp"] if identity != "-" else ["--timestamp=none"]
    if target.entitlements:
        cmd += ["--entitlements", str(target.entitlements)]
    cmd.append(str(target.path))
    return cmd


def sign(target: Target, identity: str) -> None:
    result = subprocess.run(codesign_command(target, identity), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"codesign failed for {target.path}:\n{result.stderr.strip()}")


def describe(groups: Iterable[list[Target]], app: Path) -> Iterable[str]:
    root = app.resolve().parent
    n = 0
    for i, group in enumerate(groups, 1):
        yield f"-- group {i} ({len(group)})"
        for t in group:
            n += 1
            ent = f"  [{t.entitlements.name}]" if t.entitlements else ""
            yield f"{n:5}  {t.path.relative_to(root)}{ent}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("app", type=Path)
    parser.add_argument("--identity", default="-", help='signing identity; "-" is ad-hoc')
    parser.add_argument("--entitlements", type=Path, help="the app's own entitlements")
    parser.add_argument("--dry-run", action="store_true", help="print the order, sign nothing")
    parser.add_argument("--quiet", action="store_true", help="don't list each target")
    args = parser.parse_args(argv)

    if not (args.app / "Contents" / "Info.plist").is_file():
        parser.error(f"{args.app} is not an app bundle")
    for ent in (args.entitlements, WEBENGINE_ENTITLEMENTS):
        if ent and not ent.is_file():
            parser.error(f"no entitlements file at {ent}")

    groups = plan(args.app, args.entitlements)
    total = sum(len(g) for g in groups)
    if args.dry_run or not args.quiet:
        for line in describe(groups, args.app):
            print(line)
    kind = "ad-hoc" if args.identity == "-" else "Developer ID"
    print(f"{total} targets in {len(groups)} groups, {kind}{' (dry run)' if args.dry_run else ''}")
    if args.dry_run:
        return 0

    with ThreadPoolExecutor() as pool:
        for group in groups:
            # list() so the first failure raises before the next group starts.
            list(pool.map(lambda t: sign(t, args.identity), group))

    verify = ["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(args.app)]
    result = subprocess.run(verify, capture_output=True, text=True)
    print(result.stderr.strip())
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
