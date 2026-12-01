from __future__ import annotations

import os
import subprocess
from typing import Any, NoReturn

import pytest

from autobot_flow.sandbox import capabilities
from autobot_flow.sandbox.capabilities import (
    LIMITS,
    Platform,
    detect_platform,
    expected_gaps,
    local_capabilities,
)
from autobot_flow.spec.sandbox import SandboxProfile

LINUX, MAC, WIN = Platform("linux", True), Platform("darwin", True), Platform("windows", False)


def _boom(*_a: Any, **_k: Any) -> NoReturn:
    raise AssertionError("must not spawn anything")


def test_linux_enforces_every_limit() -> None:
    caps = local_capabilities(LINUX)
    assert caps.enforced == frozenset(LIMITS) and caps.gaps == {} and caps.backend == "local"


def test_macos_does_not_claim_memory() -> None:
    caps = local_capabilities(MAC)
    assert "memory" in caps.gaps and "memory" not in caps.enforced
    assert {"cpu", "file_size", "open_files", "processes"} <= caps.enforced
    assert "not enforced" in caps.gaps["memory"]


def test_windows_enforces_only_time_and_output() -> None:
    caps = local_capabilities(WIN)
    assert caps.enforced == {"timeout", "output"}
    assert set(caps.gaps) == set(LIMITS) - {"timeout", "output"}
    assert all("not enforced" in reason for reason in caps.gaps.values())


def test_a_posix_system_without_resource_is_treated_like_windows_for_rlimits() -> None:
    caps = local_capabilities(Platform("linux", False))
    assert caps.enforced == {"timeout", "output"}


def test_expected_gaps_lists_only_limits_the_profile_uses() -> None:
    p = SandboxProfile(memory_mb=100, cpu_seconds=None, max_file_mb=None, open_files=None)
    assert set(expected_gaps(p, local_capabilities(MAC))) == {"memory"}
    assert expected_gaps(SandboxProfile(), local_capabilities(LINUX)) == {}
    on_windows = expected_gaps(SandboxProfile(max_processes=10), local_capabilities(WIN))
    assert set(on_windows) == {"cpu", "memory", "file_size", "open_files", "processes"}


def test_detect_platform_matches_this_machine_and_spawns_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "Popen", _boom)
    monkeypatch.setattr(os, "fork", _boom, raising=False)
    found = detect_platform()
    assert found.system in {"linux", "darwin", "windows", "other"}
    assert found.has_resource == (os.name == "posix")


@pytest.mark.parametrize(
    ("name", "system"),
    [("linux", "linux"), ("darwin", "darwin"), ("win32", "windows"), ("freebsd14", "other")],
)
def test_system_names(monkeypatch: pytest.MonkeyPatch, name: str, system: str) -> None:
    monkeypatch.setattr(capabilities.sys, "platform", name)
    assert detect_platform().system == system


def test_a_missing_resource_module_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(capabilities.sys.modules, "resource", None)
    assert detect_platform().has_resource is False
