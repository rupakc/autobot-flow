"""The ``sandbox`` command: a report that starts nothing."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, NoReturn

import pytest

from autobot_flow.app import cli, sandbox_check
from autobot_flow.sandbox.capabilities import Platform

TOOLS = (
    "from autobot_flow.actions.command_tools import command_tool\n"
    "@command_tool(argv=['echo', '{a}'], effect='read')\n"
    "def run_tests(a: str) -> None:\n    '''Run tests.'''\n"
)
WARN = "sandbox: {default: w, profiles: {w: {on_unenforced: warn}}}\n"


def project(tmp_path: Path, extra: str = WARN) -> Path:
    (tmp_path / "tools.py").write_text(TOOLS, encoding="utf-8")
    path = tmp_path / "autobot.yaml"
    path.write_text("goal: Test\ntools: [tools.py]\n" + extra, encoding="utf-8")
    return path


def _boom(*_a: Any, **_k: Any) -> NoReturn:
    raise AssertionError("the report must not start anything")


def test_the_command_prints_backends_gaps_and_the_limitation_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["sandbox", "-c", str(project(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "local" in out and "resource and accident guard" in out
    assert "not a security boundary" in out and "run_tests" in out and "profile w" in out


def test_json_output_has_backends_and_tools(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["sandbox", "-c", str(project(tmp_path)), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert set(data) >= {"backends", "tools", "note"} and data["tools"][0]["tool"] == "run_tests"


def test_gaps_are_listed_with_the_words_not_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sandbox_check, "detect_platform", lambda: Platform("windows", False))
    cli.main(["sandbox", "-c", str(project(tmp_path))])
    assert "memory: not enforced" in capsys.readouterr().out


def test_a_container_runtime_is_reported_when_found_and_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = project(tmp_path)
    monkeypatch.setattr(sandbox_check, "find_runtime", lambda: "/x/docker")
    cli.main(["sandbox", "-c", str(path)])
    assert "container: found /x/docker" in capsys.readouterr().out
    monkeypatch.setattr(sandbox_check, "find_runtime", lambda: None)
    cli.main(["sandbox", "-c", str(path)])
    assert "docker or podman" in capsys.readouterr().out


def test_a_workflow_without_command_tools_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "autobot.yaml"
    path.write_text("goal: Test\n", encoding="utf-8")
    assert cli.main(["sandbox", "-c", str(path)]) == 0
    assert "No command tools" in capsys.readouterr().out


def test_the_command_spawns_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = project(tmp_path)
    monkeypatch.setattr(subprocess, "Popen", _boom)
    assert cli.main(["sandbox", "-c", str(path)]) == 0


def test_a_bad_sandbox_section_exits_with_the_usage_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = project(tmp_path, "sandbox: {default: nope}\n")
    assert cli.main(["sandbox", "-c", str(path)]) == 2
    assert "E_SANDBOX" in capsys.readouterr().err
