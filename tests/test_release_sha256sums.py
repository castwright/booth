"""scripts/release-sha256sums.sh writes the SHA256SUMS a release carries (castwright#176)."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "release-sha256sums.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def run(folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), str(folder)], capture_output=True, text=True, check=False
    )


def test_hashes_every_installer_and_nothing_else(tmp_path: Path) -> None:
    files = {
        "castwright-booth_0.2.0-1~ubuntu-plucky_amd64.deb": b"deb bytes",
        "castwright-booth-0.2.0.dmg": b"dmg bytes",
    }
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / "notes.txt").write_text("not an installer")

    result = run(tmp_path)

    assert result.returncode == 0, result.stderr
    lines = (tmp_path / "SHA256SUMS").read_text().splitlines()
    assert lines == [f"{hashlib.sha256(files[name]).hexdigest()}  {name}" for name in sorted(files)]


def test_sha256sum_check_reads_it(tmp_path: Path) -> None:
    checker = shutil.which("sha256sum")
    if checker is None:
        pytest.skip("no sha256sum here")
    (tmp_path / "a.deb").write_bytes(b"a")
    (tmp_path / "b.dmg").write_bytes(b"b")
    assert run(tmp_path).returncode == 0

    check = subprocess.run(
        [checker, "-c", "SHA256SUMS"], cwd=tmp_path, capture_output=True, text=True
    )

    assert check.returncode == 0, check.stdout + check.stderr


def test_no_installers_fails(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("nothing to ship")

    result = run(tmp_path)

    assert result.returncode != 0
    assert "no installers" in result.stderr
    assert not (tmp_path / "SHA256SUMS").exists()
