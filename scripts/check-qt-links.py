#!/usr/bin/env python3
"""Check that every library a bundled PySide6 binary links is still in the bundle.

pyproject.toml's cleanup_paths drops the PySide6 modules the booth doesn't use
(castwright/booth#56). If a PySide6 update makes a module we keep link one we
drop, the app would only fail when that library loads. This walks every Mach-O
and ELF file under PySide6 in a built app and fails on any link to a library
the wheels ship (a Qt framework, libQt6*, FFmpeg, ICU, pyside, shiboken) that
isn't in the bundle any more.

    scripts/check-qt-links.py "build/castwright-desk/macos/app/Castwright Booth.app"
    scripts/check-qt-links.py build/castwright-desk/ubuntu/resolute

macOS reads links with otool; Linux reads DT_NEEDED straight from the ELF
headers, so no binutils are needed.
"""

from __future__ import annotations

import re
import struct
import subprocess
import sys
from pathlib import Path

MACHO_MAGICS = {
    b"\xcf\xfa\xed\xfe",  # 64-bit
    b"\xce\xfa\xed\xfe",  # 32-bit
    b"\xca\xfe\xba\xbe",  # universal
}
# Links into the bundle: @rpath/QtCore.framework/..., @rpath/libavcodec.63.dylib,
# @loader_path/libavutil.61.dylib.
MACHO_LINK = re.compile(r"^\s+@(?:rpath|loader_path)/(\S+)", re.MULTILINE)
# Linux libraries that come from the wheels rather than the system.
BUNDLED = ("libQt6", "libpyside6", "libshiboken6", "libav", "libsw", "libicu")


def elf_needed(path: Path) -> list[str]:
    """DT_NEEDED entries of a 64-bit little-endian ELF file."""
    data = path.read_bytes()
    if len(data) < 0x40 or data[4] != 2 or data[5] != 1:
        return []
    (shoff,) = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize) for i in range(shnum)
    ]
    needed = []
    for _name, sh_type, _f, _a, off, size, link, _i, _al, entsize in sections:
        if sh_type != 6:  # SHT_DYNAMIC
            continue
        stroff = sections[link][4]
        for pos in range(off, off + size, entsize or 16):
            tag, val = struct.unpack_from("<qQ", data, pos)
            if tag == 0:
                break
            if tag == 1:  # DT_NEEDED
                end = data.index(b"\0", stroff + val)
                needed.append(data[stroff + val : end].decode())
    return needed


def macho_links(path: Path) -> set[str]:
    """Bundle-relative links, as a framework name (QtCore) or a file name."""
    out = subprocess.run(["otool", "-L", str(path)], capture_output=True, text=True).stdout
    links = set()
    for target in MACHO_LINK.findall(out):
        first = target.split("/", 1)[0]
        links.add(first.removesuffix(".framework") if first.endswith(".framework") else first)
    return links


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    roots = [p for p in Path(sys.argv[1]).rglob("PySide6") if (p / "Qt").is_dir()]
    if not roots:
        print(f"no PySide6/Qt under {sys.argv[1]}", file=sys.stderr)
        return 2
    missing: list[str] = []
    checked = 0
    for pyside in roots:
        # PySide6 and shiboken6 sit side by side in app_packages.
        packages = pyside.parent
        present = {p.name for p in packages.rglob("*")}
        present |= {p.name.removesuffix(".framework") for p in packages.rglob("*.framework")}
        for path in sorted(pyside.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as f:
                magic = f.read(4)
            if magic in MACHO_MAGICS:
                links = macho_links(path) - {path.name}
            elif magic == b"\x7fELF":
                links = {n for n in elf_needed(path) if n.startswith(BUNDLED)}
            else:
                continue
            checked += 1
            for name in sorted(links - present):
                missing.append(f"{path.relative_to(pyside)} links {name}, which isn't bundled")
    for line in missing:
        print(line)
    print(f"checked {checked} binaries under {len(roots)} PySide6 tree(s): {len(missing)} missing")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
