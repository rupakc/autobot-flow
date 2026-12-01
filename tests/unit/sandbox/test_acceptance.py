"""End to end through ``Workflow``, with real processes where the system has them."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from flow_helpers import Script, call, final, make_plan
from sbhelpers import alive

from autobot_flow import Workflow
from autobot_flow.actions.command_tools import command_tool
from autobot_flow.sandbox.capabilities import Platform, local_capabilities
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.sandbox import SandboxConfig, SandboxProfile

PY = sys.executable
WARN = SandboxProfile(on_unenforced="warn")
ALLOW = [{"action": "run_tests", "effect": "allow", "approval": "never"}]
posix = pytest.mark.posix_only(reason="process groups and rlimits are POSIX features")


def build(
    tmp_path: Path, tool: Any, model: Script, profile: SandboxProfile = WARN, **extra: Any
) -> tuple[Workflow, Any]:
    cfg = WorkflowConfig.model_validate(
        {
            "goal": "Test",
            "rules": extra.pop("rules", ALLOW),
            "sandbox": SandboxConfig(default="p", profiles={"p": profile}),
            **extra,
        }
    )
    workflow = Workflow(cfg, root=tmp_path, tools=[tool], models={"default": model})
    return workflow, make_plan(cfg, ["run_tests"])


@posix
def test_a_runaway_command_is_stopped_recorded_and_not_retried(tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    code = f"open({str(marker)!r}, 'a').write('x');import time;time.sleep(30)"

    @command_tool(argv=[PY, "-c", code], effect="change")
    def run_tests() -> None:
        """Touch a marker and wait."""

    model = Script([call("run_tests"), final("ok")])
    workflow, plan = build(
        tmp_path, run_tests, model, WARN.model_copy(update={"timeout_seconds": 1})
    )
    first = workflow.run(plan=plan)
    assert first.status == "waiting" and first.waiting[0].kind == "uncertain"
    assert marker.read_text().count("x") == 1
    second = workflow.resume(first.run_id)
    assert second.status == "waiting" and marker.read_text().count("x") == 1
    events = workflow.store.sandbox_events(first.run_id)
    assert [e["phase"] for e in events] == ["planned", "outcome"]
    assert events[1]["data"]["status"] == "timeout"  # type: ignore[index]


def test_a_path_outside_the_roots_is_refused_without_a_call_row(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()

    @command_tool(argv=[PY, "-c", "print(1)", "{target}"], paths={"target": "read"}, effect="read")
    def run_tests(target: str) -> None:
        """Read a path."""

    model = Script([call("run_tests", target="../../etc/passwd"), final("ok")])
    workflow, plan = build(
        tmp_path, run_tests, model, WARN.model_copy(update={"read_roots": ["data"]})
    )
    result = workflow.run(plan=plan)
    assert "outside" in model.calls[-1][-1].content and result.status == "completed"
    assert workflow.store.call(result.run_id, "one", 3) is None
    assert workflow.store.sandbox_events(result.run_id) == []


@posix
def test_secrets_in_the_parent_environment_never_reach_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_KEY", "sk-test-FAKE")

    @command_tool(argv=[PY, "-c", "import os;print(sorted(os.environ))"], effect="read")
    def run_tests() -> None:
        """List the environment names."""

    model = Script([call("run_tests"), final("ok")])
    workflow, plan = build(tmp_path, run_tests, model)
    assert workflow.run(plan=plan).status == "completed"
    seen = model.calls[-1][-1].content
    assert "API_KEY" not in seen and "sk-test-FAKE" not in seen and "PATH" in seen


@posix
def test_cancelling_a_run_kills_the_process_group(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    code = (
        "import os,subprocess,sys,time;"
        f"p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(40)']);"
        f"open({str(pidfile)!r},'w').write(str(p.pid));time.sleep(40)"
    )

    @command_tool(argv=[PY, "-c", code], effect="read")
    def run_tests() -> None:
        """Spawn a child and wait."""

    model = Script([call("run_tests"), final("ok")])
    workflow, plan = build(tmp_path, run_tests, model)

    async def scenario() -> int:
        task = asyncio.create_task(workflow.arun(plan=plan))
        deadline = time.monotonic() + 20
        while not pidfile.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
        pid = int(pidfile.read_text())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return pid

    pid = asyncio.run(scenario())
    time.sleep(0.2)
    assert not alive(pid)
    run = workflow.store.runs()[0].id
    assert workflow.store.call(run, "one", 3).result is None  # type: ignore[union-attr]


def test_simulation_with_a_command_tool_uses_a_temp_database(tmp_path: Path) -> None:
    @command_tool(argv=["definitely-not-a-program"], effect="read")
    def run_tests() -> None:
        """Would run."""

    cfg = WorkflowConfig.model_validate(
        {
            "goal": "Test",
            "rules": ALLOW,
            "sandbox": SandboxConfig(
                default="p",
                profiles={
                    "p": SandboxProfile(
                        cpu_seconds=None, memory_mb=None, max_file_mb=None, open_files=None
                    )
                },
            ),
        }
    )
    workflow = Workflow(cfg, root=tmp_path, tools=[run_tests], models={"default": Script([])})
    report = workflow.simulate(make_plan(cfg, ["run_tests"]))
    assert report.status == "completed" and not (tmp_path / ".autobot-flow" / "runs.db").exists()


def test_windows_and_macos_gap_reports_come_from_injected_platforms_on_any_system() -> None:
    assert "memory" in local_capabilities(Platform("darwin", True)).gaps
    gaps = local_capabilities(Platform("windows", False)).gaps
    assert set(gaps) >= {"cpu", "memory", "file_size", "open_files"}
    assert json.dumps(gaps).count("not enforced") == len(gaps)
