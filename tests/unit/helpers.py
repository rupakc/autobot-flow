"""Small builders shared by the scanner tests. All data is made up."""

from __future__ import annotations

import io
import subprocess
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

from support import FAKE_TERM

Git = Callable[..., str]


def make_zip(members: dict[str, bytes], method: int = zipfile.ZIP_STORED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=method) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def make_tar(members: dict[str, bytes], mode: str = "w") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as t:  # type: ignore[call-overload]
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def assert_found(result: subprocess.CompletedProcess[str], *, term: str = FAKE_TERM) -> None:
    """A real finding: exit 1, a FOUND line, no traceback and never the term itself."""
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "FOUND" in result.stdout, out
    assert "Traceback" not in out, out
    assert term.lower() not in out.lower()


def assert_error(result: subprocess.CompletedProcess[str], text: str) -> None:
    """A reported scan error: exit 1, an ERROR line naming the problem, no traceback."""
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "ERROR" in result.stdout and text in result.stdout, out
    assert "Traceback" not in out, out


def commit(git: Git, message: str = "work", **env: str) -> None:
    git("add", "-A")
    git("commit", "-q", "--allow-empty", "-m", message, env_extra=env)


def expect(condition: bool, label: str) -> None:
    """Assert without letting pytest print the compared values (they could be real terms)."""
    if not condition:
        raise AssertionError(f"check failed: {label}")


def get_gitleaks(tools_dir: Path | None = None) -> Path:
    """The pinned, checksum-verified gitleaks. Never skips: a missing binary fails the test."""
    import platform

    import pytest
    from support import ROOT, load_script

    fetch = load_script("fetch_gitleaks")
    try:
        return Path(
            fetch.ensure_gitleaks(
                tools_dir or ROOT / ".tools", platform.system(), platform.machine()
            )
        )
    except fetch.FetchError as exc:
        pytest.fail(f"the pinned gitleaks is required and could not be obtained: {exc}")
