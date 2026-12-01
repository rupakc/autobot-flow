from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from autobot_flow.sandbox.errors import SandboxRefused
from autobot_flow.sandbox.paths import confine
from autobot_flow.spec.sandbox import SandboxProfile


def prof(**kw: Any) -> SandboxProfile:
    return SandboxProfile(**kw)


def test_a_path_inside_a_root_is_returned_resolved(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    got = confine("src/a.py", "read", prof(read_roots=["src"]), tmp_path)
    assert got == str((tmp_path / "src" / "a.py").resolve())


@pytest.mark.parametrize("value", ["../x", "src/../../x", "/etc/passwd", "src/../.."])
def test_paths_that_leave_the_roots_are_refused(tmp_path: Path, value: str) -> None:
    (tmp_path / "src").mkdir()
    with pytest.raises(SandboxRefused, match="outside"):
        confine(value, "read", prof(read_roots=["src"]), tmp_path)


@pytest.mark.posix_only(reason="creating symlinks needs privileges on Windows")
def test_a_symlink_that_points_out_is_refused(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "secret").write_text("x")
    (tmp_path / "src" / "link").symlink_to(tmp_path / "secret")
    with pytest.raises(SandboxRefused):
        confine("src/link", "read", prof(read_roots=["src"]), tmp_path)


def test_a_sibling_with_the_same_prefix_is_not_inside(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src2").mkdir()
    with pytest.raises(SandboxRefused):
        confine("src2/a", "read", prof(read_roots=["src"]), tmp_path)


def test_write_mode_ignores_read_roots_and_read_mode_accepts_write_roots(tmp_path: Path) -> None:
    (tmp_path / "r").mkdir()
    (tmp_path / "w").mkdir()
    p = prof(read_roots=["r"], write_roots=["w"])
    with pytest.raises(SandboxRefused):
        confine("r/a", "write", p, tmp_path)
    assert confine("w/a", "read", p, tmp_path).endswith("a")


def test_a_new_file_is_allowed_when_its_folder_is_inside(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    assert confine("w/new.txt", "write", prof(write_roots=["w"]), tmp_path)


def test_no_roots_means_no_path_arguments(tmp_path: Path) -> None:
    with pytest.raises(SandboxRefused, match="read_roots"):
        confine("a", "read", prof(), tmp_path)
    with pytest.raises(SandboxRefused, match="write_roots"):
        confine("a", "write", prof(read_roots=["."]), tmp_path)


def test_nul_and_empty_values_are_refused(tmp_path: Path) -> None:
    for bad in ("", "a\0b"):
        with pytest.raises(SandboxRefused):
            confine(bad, "read", prof(read_roots=["."]), tmp_path)


def test_the_root_itself_is_inside(tmp_path: Path) -> None:
    assert confine(".", "read", prof(read_roots=["."]), tmp_path) == str(tmp_path.resolve())
