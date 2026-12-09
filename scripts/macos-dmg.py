#!/usr/bin/env python3
"""Put a signed Castwright Booth.app in a .dmg, laid out the way Briefcase lays it out.

    scripts/macos-dmg.py APP DMG --volume-name "Castwright 0.2.0" [--identity ID]

`briefcase package` re-signs the app itself (one entitlements file for every
binary), so a release signs with scripts/macos-sign.py and builds the image
here instead. Needs dmgbuild, which Briefcase installs on macOS. The image is
signed with the same identity as the app ("-" for ad-hoc).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import dmgbuild

ICON = Path(__file__).resolve().parent.parent / "packaging" / "icons" / "castwright-booth.icns"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("app", type=Path)
    parser.add_argument("dmg", type=Path)
    parser.add_argument("--volume-name", required=True)
    parser.add_argument("--identity", default="-", help='signing identity; "-" is ad-hoc')
    args = parser.parse_args(argv)

    # Anything that wrote into the bundle after signing (a stray __pycache__)
    # breaks its seal; catch it here rather than at notarization.
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(args.app)], check=True)

    args.dmg.parent.mkdir(parents=True, exist_ok=True)
    args.dmg.unlink(missing_ok=True)
    dmgbuild.build_dmg(
        filename=str(args.dmg),
        volume_name=args.volume_name,
        settings={
            "files": [str(args.app)],
            "symlinks": {"Applications": "/Applications"},
            "icon_locations": {args.app.name: (75, 75), "Applications": (225, 75)},
            "window_rect": ((600, 600), (350, 150)),
            "icon_size": 64,
            "text_size": 12,
            "icon": str(ICON),
        },
    )
    timestamp = "--timestamp" if args.identity != "-" else "--timestamp=none"
    subprocess.run(
        ["codesign", "--force", "--sign", args.identity, timestamp, str(args.dmg)], check=True
    )
    print(f"Built {args.dmg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
