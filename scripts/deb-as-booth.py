#!/usr/bin/env python3
"""Repack Briefcase's .deb as the castwright-booth package (castwright/booth#73).

Briefcase names the Debian package, its command and its doc folder after the app
key, and writes the control file itself with no room for Conflicts or Replaces.
The app key stays castwright-desk because it is also the macOS bundle ID and the
Wayland app id the bench's KWin rule matches. So the package is renamed here,
after `briefcase package`:

- Package: castwright-booth, which Conflicts with, Replaces and Provides
  castwright-desk, and Depends on castwright-engine. `apt install
  ./castwright-booth_*.deb` removes the old package (the Tauri desk's, or a
  booth .deb from before this) and takes over its files.
- The command is /usr/bin/castwright-booth. /usr/bin/castwright-desk stays as a
  symlink to it, for benchhud and scripts that call the old name.
- The doc folder and man page follow the package name; the man page keeps a
  castwright-desk link.
- The desktop entry runs castwright-booth. Its file name, and so the app id and
  icon names, stay com.castwright.castwright-desk.

Briefcase's launcher finds its Python from /proc/self/exe, under
/usr/lib/castwright-desk, which doesn't move.

    scripts/deb-as-booth.py dist/castwright-desk_0.1.0-1~ubuntu-resolute_amd64.deb

Writes dist/castwright-booth_0.1.0-1~ubuntu-resolute_amd64.deb next to it and
removes the input.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

OLD = "castwright-desk"
NEW = "castwright-booth"

# The booth runs no media; it needs an engine to control. Every castwright/castwright
# release carries the castwright-engine .deb (castwright/castwright#342), so the
# booth depends on it: install both .debs in one apt command. Briefcase writes
# its own Depends (libc, libpython), so the engine is added to that line.
ENGINE = "castwright-engine"


def rewrite_control(text: str) -> str:
    """The control file, renamed, taking over from the old package."""
    out = []
    for line in text.splitlines():
        if line.startswith("Package:"):
            out.append(f"Package: {NEW}")
            out.append(f"Provides: {OLD}")
            out.append(f"Conflicts: {OLD}")
            out.append(f"Replaces: {OLD}")
        elif line.startswith("Depends:"):
            if ENGINE in line:
                raise SystemExit(f"control already has {line!r}; merge it by hand")
            out.append(f"{line.rstrip()}, {ENGINE}")
        elif line.split(":", 1)[0] in {
            "Provides",
            "Conflicts",
            "Replaces",
            "Breaks",
            "Recommends",
        }:
            raise SystemExit(f"control already has {line!r}; merge it by hand")
        else:
            out.append(line)
    if f"Package: {NEW}" not in out:
        raise SystemExit("control has no Package field")
    if not any(line.startswith("Depends:") for line in out):
        out.append(f"Depends: {ENGINE}")
    return "\n".join(out) + "\n"


def rewrite_desktop(text: str) -> str:
    """The desktop entry, launching the new command."""
    return text.replace(f"/usr/bin/{OLD}", f"/usr/bin/{NEW}").replace(
        f"StartupWMClass={OLD}", f"StartupWMClass={NEW}"
    )


def rename_tree(root: Path) -> None:
    """Rename the package inside an unpacked .deb (dpkg-deb -R)."""
    control = root / "DEBIAN" / "control"
    control.write_text(rewrite_control(control.read_text()))

    bindir = root / "usr" / "bin"
    (bindir / OLD).rename(bindir / NEW)
    (bindir / OLD).symlink_to(NEW)

    doc = root / "usr" / "share" / "doc"
    if (doc / OLD).is_dir():
        (doc / OLD).rename(doc / NEW)

    man = root / "usr" / "share" / "man" / "man1"
    if (man / f"{OLD}.1.gz").is_file():
        (man / f"{OLD}.1.gz").rename(man / f"{NEW}.1.gz")
        (man / f"{OLD}.1.gz").symlink_to(f"{NEW}.1.gz")

    for desktop in (root / "usr" / "share" / "applications").glob("*.desktop"):
        desktop.write_text(rewrite_desktop(desktop.read_text()))


def repack(deb: Path) -> Path:
    name = deb.name
    if not name.startswith(f"{OLD}_"):
        raise SystemExit(f"{deb}: expected a {OLD}_*.deb from Briefcase")
    out = deb.with_name(NEW + name[len(OLD) :])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "root"
        subprocess.run(["dpkg-deb", "-R", str(deb), str(root)], check=True)
        rename_tree(root)
        # dpkg-deb wants DEBIAN at 0755..0775 whatever the umask was.
        os.chmod(root / "DEBIAN", 0o755)
        subprocess.run(
            ["dpkg-deb", "--build", "--root-owner-group", str(root), str(out)], check=True
        )
    deb.unlink()
    return out


def main(argv: list[str]) -> int:
    if not argv or not shutil.which("dpkg-deb"):
        print(__doc__ if not argv else "needs dpkg-deb", file=sys.stderr)
        return 2
    for arg in argv:
        print(repack(Path(arg)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
