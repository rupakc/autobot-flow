"""Command tools end to end through ``Workflow``: loading checks, simulation and real runs."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, NoReturn

import pytest
from flow_helpers import Script, call, final, make_plan

from autobot_flow import Workflow, tool
from autobot_flow.actions.command_tools import code_tool, command_tool
from autobot_flow.app import sandbox_check
from autobot_flow.app.simulate import simulate
from autobot_flow.sandbox.capabilities import Platform
from autobot_flow.sandbox.simulated import SimulatedSandbox
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.sandbox import SandboxConfig, SandboxProfile
from autobot_flow.spec.values import FlowError

PY = sys.executable
# No soft limits: loads on every system, whatever it can enforce.
BARE = SandboxProfile(cpu_seconds=None, memory_mb=None, max_file_mb=None, open_files=None)
# Runs the real limits where the system has them, and says so where it does not.
WARN = SandboxProfile(on_unenforced="warn")
posix = pytest.mark.posix_only(reason="process groups and rlimits are POSIX features")


def _boom(*_a: Any, **_k: Any) -> NoReturn:
    raise AssertionError("a simulation must not start anything")


def config(sandbox: SandboxConfig | None = None, **extra: Any) -> WorkflowConfig:
    values: dict[str, Any] = {"goal": "Test", **extra}
    if sandbox is not None:
        values["sandbox"] = sandbox
    return WorkflowConfig.model_validate(values)


def declared(profile: str | None = None, effect: str = "read") -> Any:
    @command_tool(argv=[PY, "-c", "print('{a}')"], effect=effect, profile=profile)  # type: ignore[arg-type]
    def run_tests(a: str) -> None:
        """Run the tests."""

    return run_tests


ALLOW = [{"action": "run_tests", "effect": "allow", "approval": "never"}]


def test_an_unknown_profile_in_a_decorator_is_an_E_SANDBOX_error_at_load(tmp_path: Path) -> None:
    with pytest.raises(FlowError) as e:
        Workflow(config(), root=tmp_path, tools=[declared("missing")])
    assert e.value.problems[0].code == "E_SANDBOX" and "missing" in e.value.problems[0].message


def test_an_untrusted_code_tool_without_acknowledgement_is_refused_at_load(tmp_path: Path) -> None:
    @code_tool()
    def run_python(code: str) -> None:
        """Run Python."""

    with pytest.raises(FlowError) as e:
        Workflow(config(SandboxConfig(default="p", profiles={"p": BARE})), tools=[run_python])
    assert e.value.problems[0].code == "E_SANDBOX"
    assert "accept_weak_isolation" in e.value.problems[0].message
    ok = BARE.model_copy(update={"accept_weak_isolation": True})
    cfg = config(SandboxConfig(default="p", profiles={"p": ok}))
    assert "run_python" in Workflow(cfg, root=tmp_path, tools=[run_python]).tools


def test_a_config_tools_entry_for_a_missing_or_plain_tool_is_refused(tmp_path: Path) -> None:
    ghost = config(SandboxConfig(profiles={"p": BARE}, tools={"ghost": "p"}))
    with pytest.raises(FlowError, match="ghost"):
        Workflow(ghost, root=tmp_path)

    @tool
    def plain() -> None: ...

    with pytest.raises(FlowError, match="not a command tool"):
        Workflow(config(SandboxConfig(profiles={"p": BARE}, tools={"plain": "p"})), tools=[plain])


def test_refuse_mode_is_checked_at_load_against_this_machine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sandbox_check, "detect_platform", lambda: Platform("windows", False))
    refuse = SandboxProfile(on_unenforced="refuse")
    strict = config(SandboxConfig(default="r", profiles={"r": refuse}))
    with pytest.raises(FlowError, match="can't enforce: cpu, file_size, memory, open_files"):
        Workflow(strict, root=tmp_path, tools=[declared()])
    default = config()  # warn is the default: it loads and shows the gaps
    assert "run_tests" in Workflow(default, root=tmp_path, tools=[declared()]).tools
    warn = config(SandboxConfig(default="w", profiles={"w": WARN}))
    assert "run_tests" in Workflow(warn, root=tmp_path, tools=[declared()]).tools
    container = SandboxProfile(isolation="container", container_image="img:1")
    cfg = config(SandboxConfig(default="c", profiles={"c": container}))
    assert "run_tests" in Workflow(cfg, root=tmp_path, tools=[declared()]).tools


def simulated_workflow(tmp_path: Path, sandbox: SandboxConfig | None = None) -> tuple[Any, Any]:
    cfg = config(sandbox or SandboxConfig(default="p", profiles={"p": BARE}), rules=ALLOW)
    workflow = Workflow(cfg, root=tmp_path, tools=[declared()], models={"default": Script([])})
    return workflow, make_plan(cfg, ["run_tests"])


def test_simulation_never_starts_a_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(subprocess, "Popen", _boom)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _boom)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", _boom)
    workflow, plan = simulated_workflow(tmp_path)
    report = workflow.simulate(plan)
    assert report.status == "completed" and "run_tests" in " ".join(report.tools)
    assert report.sandbox == [] and not (tmp_path / ".autobot-flow" / "runs.db").exists()


def test_simulation_ignores_a_real_sandbox_passed_in_for_runs(tmp_path: Path) -> None:
    class Real:
        def prepare(self, *_a: Any) -> NoReturn:
            raise AssertionError("the real sandbox must not be used by a simulation")

        async def run(self, *_a: Any) -> NoReturn:
            raise AssertionError

    cfg = config(SandboxConfig(default="p", profiles={"p": BARE}), rules=ALLOW)
    workflow = Workflow(cfg, root=tmp_path, tools=[declared()], sandbox=Real())
    assert workflow.simulate(make_plan(cfg, ["run_tests"])).status == "completed"


def test_simulation_reports_gaps_as_warnings_on_a_platform_without_memory_limits(
    tmp_path: Path,
) -> None:
    cfg = config(SandboxConfig(default="w", profiles={"w": WARN}), rules=ALLOW)
    workflow = Workflow(cfg, root=tmp_path, tools=[declared()])
    plan = make_plan(cfg, ["run_tests"])
    sandbox = SimulatedSandbox(cfg.sandbox, tmp_path, Platform("darwin", True))
    report = asyncio.run(simulate(cfg, plan, workflow.tools, {}, sandbox=sandbox))
    assert any("memory" in line and "not enforced" in line for line in report.sandbox)
    assert all(line in report.warnings for line in report.sandbox)
    assert len(report.sandbox) == 1


def test_simulation_with_a_container_profile_and_no_runtime_warns_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
    profile = SandboxProfile(isolation="container", container_image="img:1")
    workflow, plan = simulated_workflow(
        tmp_path, SandboxConfig(default="c", profiles={"c": profile})
    )
    report = workflow.simulate(plan)
    assert any("container" in w for w in report.warnings) and report.status == "completed"


def test_the_report_describes_backends_and_tools(tmp_path: Path) -> None:
    workflow, _ = simulated_workflow(tmp_path)
    report = workflow.sandbox_report(Platform("darwin", True))
    assert report.backends["local"]["available"] is True
    assert "memory" in report.backends["local"]["not_enforced"]  # type: ignore[operator]
    entry = report.tools[0]
    assert (entry["tool"], entry["profile"], entry["backend"]) == ("run_tests", "p", "local")
    assert entry["not_enforced"] == {}


def test_the_report_names_a_missing_container_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = SandboxProfile(isolation="container", container_image="img:1")
    workflow, _ = simulated_workflow(tmp_path, SandboxConfig(default="c", profiles={"c": profile}))
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
    report = workflow.sandbox_report()
    assert report.backends["container"]["available"] is False
    assert "docker or podman" in str(report.tools[0]["not_enforced"])
    monkeypatch.setattr(shutil, "which", lambda name, **_k: "/x/" + name)
    again = workflow.sandbox_report()
    assert again.backends["container"]["runtime"] == "/x/docker"
    assert again.tools[0]["not_enforced"] == {}


def real(
    tmp_path: Path, tools: list[Any], model: Script, profile: SandboxProfile = WARN, **kw: Any
):
    cfg = config(SandboxConfig(default="p", profiles={"p": profile}), rules=ALLOW, **kw)
    workflow = Workflow(cfg, root=tmp_path, tools=tools, models={"default": model})
    return workflow, make_plan(cfg, ["run_tests"])


@posix
def test_a_real_run_executes_a_real_command_and_records_both_events(tmp_path: Path) -> None:
    model = Script([call("run_tests", a="hello"), final("ok")])
    workflow, plan = real(tmp_path, [declared()], model)
    result = workflow.run(plan=plan)
    assert result.status == "completed"
    assert json.loads(model.calls[-1][-1].content) == {
        "exit_code": 0,
        "stdout": "hello\n",
        "stderr": "",
        "truncated": False,
    }
    events = workflow.store.sandbox_events(result.run_id)
    assert [e["phase"] for e in events] == ["planned", "outcome"]
    assert events[1]["data"]["status"] == "exited"  # type: ignore[index]


def sleeper(marker: Path, seconds: int) -> Any:
    code = f"open({str(marker)!r}, 'a').write('x');import time;time.sleep({seconds})"

    @command_tool(argv=[PY, "-c", code], effect="change")
    def run_tests() -> None:
        """Touch a marker, then wait."""

    return run_tests


@posix
def test_a_real_timeout_on_a_change_waits_and_a_second_resume_does_not_rerun_it(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "marker"
    profile = WARN.model_copy(update={"timeout_seconds": 1})
    model = Script([call("run_tests"), final("ok")])
    workflow, plan = real(tmp_path, [sleeper(marker, 30)], model, profile)
    first = workflow.run(plan=plan)
    assert (first.status, first.waiting[0].kind) == ("waiting", "uncertain")
    assert marker.read_text() == "x"
    assert workflow.resume(first.run_id).status == "waiting" and marker.read_text() == "x"
    outcome = workflow.store.sandbox_events(first.run_id)[1]["data"]
    assert outcome["status"] == "timeout" and outcome["cleanup"] == "confirmed"  # type: ignore[index]


@posix
def test_a_resumed_run_keeps_the_sandbox_settings_it_started_with(tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    short = WARN.model_copy(update={"timeout_seconds": 1})
    model = Script([call("run_tests"), final("ok")])
    workflow, plan = real(tmp_path, [sleeper(marker, 3)], model, short)
    first = workflow.run(plan=plan)
    workflow.answer(first.waiting[0].id, "retry")
    longer = config(
        SandboxConfig(default="p", profiles={"p": WARN.model_copy(update={"timeout_seconds": 60})}),
        rules=ALLOW,
    )
    changed = Workflow(longer, root=tmp_path, tools=[sleeper(marker, 3)], models={"default": model})
    second = changed.resume(first.run_id)
    assert second.status == "waiting"
    statuses = [
        e["data"]["status"]
        for e in changed.store.sandbox_events(first.run_id)  # type: ignore[index]
        if e["phase"] == "outcome"
    ]
    assert statuses == ["timeout", "timeout"] and marker.read_text() == "xx"


def test_a_policy_deny_still_wins_over_every_profile(tmp_path: Path) -> None:
    cfg = config(
        SandboxConfig(default="p", profiles={"p": WARN}),
        rules=[{"action": "run_tests", "effect": "deny"}],
    )
    model = Script([call("run_tests", a="x"), final("ok")])
    workflow = Workflow(cfg, root=tmp_path, tools=[declared()], models={"default": model})
    result = workflow.run(plan=make_plan(cfg, ["run_tests"]))
    assert "Blocked" in model.calls[-1][-1].content
    assert workflow.store.sandbox_events(result.run_id) == []


def test_a_workflow_without_a_sandbox_section_still_limits_its_command_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sandbox_check, "detect_platform", lambda: Platform("linux", True))
    workflow = Workflow(config(), root=tmp_path, tools=[declared()])
    entry = workflow.sandbox_report(Platform("linux", True)).tools[0]
    assert entry["profile"] == "standard" and entry["not_enforced"] == {}
