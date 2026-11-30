"""Tests must never touch the real repository, the real home folder or the real term list."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from support import ROOT


def test_environment_is_isolated(repo: Path, git: Callable[..., str]) -> None:
    """Probe: also runs inside a nested pytest started with a hostile environment."""
    assert not [k for k in os.environ if k.startswith(("GIT_DIR", "GIT_WORK", "GIT_INDEX"))]
    assert not [k for k in os.environ if k.startswith("AUTOBOT_FLOW_PRIVATE_TERMS")]
    assert "REFS" not in os.environ
    home = Path(os.environ["HOME"])
    assert home.is_dir()
    assert list(home.iterdir()) == []
    with pytest.raises(Exception, match="OS home"):
        Path.home()
    (repo / "f.txt").write_text("x", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "probe")
    # git prints C:/... on Windows where Path prints C:\...: compare the files, not the spellings
    assert os.path.samefile(git("rev-parse", "--show-toplevel"), repo)


def _head(path: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.mark.parametrize(
    "extra",
    [[], ["--confcutdir=tests/unit"], ["--confcutdir=tests/unit", "--rootdir=tests/unit"]],
    ids=["default", "confcutdir", "confcutdir-and-rootdir"],
)
def test_hostile_environment_cannot_reach_another_repository(
    tmp_path: Path, extra: list[str]
) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_NAME="v",
        GIT_AUTHOR_EMAIL="v@example.invalid",
        GIT_COMMITTER_NAME="v",
        GIT_COMMITTER_EMAIL="v@example.invalid",
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(victim)], check=True, env=env)
    (victim / "tracked.txt").write_text("keep", encoding="utf-8")
    subprocess.run(["git", "-C", str(victim), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(victim), "commit", "-q", "-m", "first"], check=True, env=env)
    before = _head(victim)

    hostile = {k: v for k, v in os.environ.items() if k not in ("USER", "LOGNAME", "USERNAME")}
    hostile.update(
        GIT_DIR=str(victim / ".git"),
        GIT_WORK_TREE=str(victim),
        GIT_INDEX_FILE=str(victim / ".git" / "index"),
        AUTOBOT_FLOW_PRIVATE_TERMS="hostile-fake-term",
        REFS="hostile-ref",
        AUTOBOT_FLOW_PRIVATE_TERMS_FILE=str(tmp_path / "absent.txt"),
        HOME=str(tmp_path / "somebody-elses-home"),
        USERPROFILE=str(tmp_path / "somebody-elses-home"),
    )
    nested = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            *extra,
            "tests/unit/test_isolation.py::test_environment_is_isolated",
        ],
        cwd=ROOT,
        env=hostile,
        capture_output=True,
        text=True,
        check=False,
    )
    assert nested.returncode == 0, nested.stdout[-2000:]
    assert _head(victim) == before
    assert (victim / "tracked.txt").read_text(encoding="utf-8") == "keep"
    tracked = subprocess.run(
        ["git", "-C", str(victim), "ls-files"], capture_output=True, text=True, check=True, env=env
    ).stdout.split()
    assert tracked == ["tracked.txt"]
