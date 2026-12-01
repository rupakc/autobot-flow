from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, NoReturn

import pytest
from sbhelpers import sync

from autobot_flow.sandbox.capabilities import Platform
from autobot_flow.sandbox.errors import SandboxRefused
from autobot_flow.sandbox.simulated import SimulatedSandbox
from autobot_flow.sandbox.template import CommandTemplate
from autobot_flow.spec.sandbox import SandboxConfig, SandboxProfile

TPL = CommandTemplate(argv=(sys.executable, "{a}"))
UNTRUSTED = CommandTemplate(
    argv=(sys.executable, "main.py"), files={"main.py": "{code}"}, trust="untrusted"
)


def _boom(*_a: Any, **_k: Any) -> NoReturn:
    raise AssertionError("a simulation must not start anything")


@sync
async def test_simulated_run_returns_a_marked_result_and_creates_no_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(subprocess, "Popen", _boom)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _boom)
    sim = SimulatedSandbox(SandboxConfig(), tmp_path, Platform("darwin", True))
    p = sim.prepare("t", TPL, "read", {"a": "example"})
    expected = {"exit_code": 0, "stdout": "", "stderr": "", "truncated": False, "simulated": True}
    assert await sim.run(p) == expected
    assert "memory" in p.gaps and p.simulated and p.summary()["simulated"] is True
    assert p.record == {"status": "simulated", "simulated": True}


def test_simulated_prepare_does_not_render_or_confine_sample_values(tmp_path: Path) -> None:
    template = CommandTemplate(argv=("tool", "{a}"), paths={"a": "read"})
    p = SimulatedSandbox(SandboxConfig(), tmp_path).prepare("t", template, "read", {"a": "../x"})
    assert p.argv == ("tool", "{a}")


def test_simulated_prepare_still_applies_the_untrusted_rule(tmp_path: Path) -> None:
    with pytest.raises(SandboxRefused, match="accept_weak_isolation"):
        SimulatedSandbox(SandboxConfig(), tmp_path).prepare("t", UNTRUSTED, "change", {"code": "x"})


def test_a_missing_container_runtime_is_a_gap_not_a_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = SandboxConfig(
        profiles={"c": SandboxProfile(isolation="container", container_image="img:1")}, default="c"
    )
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
    p = SimulatedSandbox(config, tmp_path).prepare("t", TPL, "read", {"a": "x"})
    assert "docker or podman" in p.gaps["container"] and p.backend == "container"
    monkeypatch.setattr(shutil, "which", lambda name, **_k: "/x/" + name)
    assert SimulatedSandbox(config, tmp_path).prepare("t", TPL, "read", {"a": "x"}).gaps == {}


def test_an_unknown_profile_is_a_refusal(tmp_path: Path) -> None:
    template = CommandTemplate(argv=("t",), profile="ghost")
    with pytest.raises(SandboxRefused, match="ghost"):
        SimulatedSandbox(SandboxConfig(), tmp_path).prepare("t", template, "read", {})
