"""Shared fixtures. Tests only ever use made-up terms, never the real term list."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))  # scripts import their sibling helper modules
FAKE_TERM = "acme-internal"

RunScript = Callable[..., "subprocess.CompletedProcess[str]"]


def load_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def pt() -> ModuleType:
    return load_script("check_private_terms")


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    path = tmp_path / "cfg"
    path.mkdir()
    return path


@pytest.fixture
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def _env(home: Path) -> dict[str, str]:
    hostile = ("AUTOBOT_FLOW_", "GIT_", "GITLEAKS_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(hostile)}
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="Test Author",
        GIT_AUTHOR_EMAIL="author@example.invalid",
        GIT_COMMITTER_NAME="Test Committer",
        GIT_COMMITTER_EMAIL="committer@example.invalid",
    )
    return env


@pytest.fixture
def clean_env(cfg: Path) -> dict[str, str]:
    """An environment with no term list anywhere (temporary HOME, both variables unset)."""
    home = cfg / "home"
    home.mkdir()
    return _env(home)


@pytest.fixture
def terms_env(cfg: Path, clean_env: dict[str, str]) -> dict[str, str]:
    """Both variables set to made-up values, so the real list is never consulted."""
    terms_file = cfg / "terms.txt"
    terms_file.write_text(f"# fake list\n\n{FAKE_TERM}\n", encoding="utf-8")
    env = dict(clean_env)
    env["AUTOBOT_FLOW_PRIVATE_TERMS_FILE"] = str(terms_file)
    env["AUTOBOT_FLOW_PRIVATE_TERMS"] = "unused-fake-term"
    return env


def _runner(env: dict[str, str], cwd: Path) -> RunScript:
    def run(*args: str, cwd_override: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "check_private_terms.py"), *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd_override or cwd,
            check=False,
        )

    return run


@pytest.fixture
def run_script(terms_env: dict[str, str], work: Path) -> RunScript:
    return _runner(terms_env, work)


@pytest.fixture
def run_script_without_terms(clean_env: dict[str, str], work: Path) -> RunScript:
    return _runner(clean_env, work)


@pytest.fixture
def git(work: Path, terms_env: dict[str, str]) -> Callable[..., str]:
    def run(*args: str, env_extra: dict[str, str] | None = None) -> str:
        env = dict(terms_env)
        env.update(env_extra or {})
        done = subprocess.run(
            ["git", "-C", str(work), *args],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        return done.stdout.strip()

    return run


@pytest.fixture
def repo(work: Path, git: Callable[..., str]) -> Path:
    git("init", "-q", "-b", "main")
    return work
