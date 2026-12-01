"""One service per state directory."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from autobot_flow.service.lock import StateLock, StateLockError


def test_second_lock_on_the_same_directory_fails(tmp_path: Path) -> None:
    with (
        StateLock(tmp_path),
        pytest.raises(StateLockError, match="another autobot-flow service"),
    ):
        StateLock(tmp_path).acquire()
    again = StateLock(tmp_path)
    again.acquire()
    again.release()
    again.release()  # releasing twice is fine


def test_held_elsewhere_reports_without_keeping_the_lock(tmp_path: Path) -> None:
    assert StateLock.held_elsewhere(tmp_path) is False
    with StateLock(tmp_path):
        assert StateLock.held_elsewhere(tmp_path) is True
    assert StateLock.held_elsewhere(tmp_path) is False


def test_held_elsewhere_does_not_create_the_directory(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    assert StateLock.held_elsewhere(missing) is False
    assert not missing.exists()


@pytest.mark.posix_only(reason="relies on the POSIX rule that a dead process drops its lock")
def test_lock_dies_with_its_process(tmp_path: Path) -> None:
    code = (
        "import os, pathlib, sys\n"
        "from autobot_flow.service.lock import StateLock\n"
        "StateLock(pathlib.Path(sys.argv[1])).acquire()\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=True)
    lock = StateLock(tmp_path)
    lock.acquire()
    lock.release()


def test_creates_the_directory(tmp_path: Path) -> None:
    with StateLock(tmp_path / "a" / "b"):
        assert (tmp_path / "a" / "b" / "service.lock").is_file()
