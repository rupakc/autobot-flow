"""The runner's sandbox branch, with a scripted sandbox that never starts a process."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from flow_helpers import Script, call, final, make_plan
from pydantic import JsonValue

from autobot_flow import Workflow
from autobot_flow.actions.command_tools import command_tool
from autobot_flow.app.runner import Event
from autobot_flow.sandbox.errors import SandboxRefused, SandboxUncertain
from autobot_flow.sandbox.profile import ResolvedProfile
from autobot_flow.sandbox.runtime import PreparedCall
from autobot_flow.sandbox.template import CommandTemplate
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import Effect
from autobot_flow.spec.sandbox import SandboxProfile

ALLOW = [{"action": "run_tests", "effect": "allow", "approval": "never"}]
OK: dict[str, JsonValue] = {"exit_code": 0, "stdout": "fine", "stderr": "", "truncated": False}
LIMIT = SandboxUncertain("run_tests ran past its time limit. It may have changed things.", {})


class ScriptedSandbox:
    """Implements ``SandboxRuntime``. ``script`` holds results or exceptions, one per run."""

    def __init__(self, *script: Any, gaps: Mapping[str, str] | None = None) -> None:
        self.script = list(script) or [OK]
        self.gaps = dict(gaps or {})
        self.prepare_calls = 0
        self.run_calls = 0
        self.refuse: str | None = None
        self.seen: list[Any] = []
        self.workflow: Workflow | None = None

    def prepare(
        self,
        tool: str,
        template: CommandTemplate,
        effect: Effect,
        arguments: Mapping[str, JsonValue],
    ) -> PreparedCall:
        self.prepare_calls += 1
        if self.refuse:
            raise SandboxRefused(self.refuse)
        profile = ResolvedProfile("tests", SandboxProfile(), "sha256:test")
        return PreparedCall(
            tool,
            ("pytest", "-q", str(arguments["target"])),
            {},
            None,
            profile,
            "local",
            self.gaps,
            template.success_codes,
            template.no_change_codes,
            effect,
        )

    async def run(self, prepared: PreparedCall) -> dict[str, JsonValue]:
        self.run_calls += 1
        if self.workflow is not None:
            store = self.workflow.store
            run = store.runs()[0].id
            phases = [e["phase"] for e in store.sandbox_events(run)]
            self.seen.append(("run", store.call(run, "one", 3) is not None, phases))
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        prepared.record.update({"status": "exited" if isinstance(item, dict) else "timeout"})
        if isinstance(item, BaseException):
            raise item
        assert isinstance(item, dict)
        return item


def build(
    tmp_path: Path,
    sandbox: ScriptedSandbox,
    model: Script,
    effect: Effect = "change",
    **config: Any,
) -> tuple[Workflow, Any]:
    @command_tool(argv=["pytest", "-q", "{target}"], effect=effect)
    def run_tests(target: str) -> None:
        """Run the tests."""

    config.setdefault("sandbox", {"default": "w", "profiles": {"w": {"on_unenforced": "warn"}}})
    settings = WorkflowConfig.model_validate({"goal": "Test", **config})
    workflow = Workflow(
        settings, root=tmp_path, tools=[run_tests], models={"default": model}, sandbox=sandbox
    )
    sandbox.workflow = workflow
    return workflow, make_plan(settings, ["run_tests"])


def one_call() -> Script:
    return Script([call("run_tests", target="tests"), final("done")])


def last_tool_result(model: Script) -> str:
    return model.calls[-1][-1].content


def test_a_denied_command_tool_never_reaches_the_sandbox(tmp_path: Path) -> None:
    sandbox, model = ScriptedSandbox(), one_call()
    rules = [{"action": "run_tests", "effect": "deny"}]
    workflow, plan = build(tmp_path, sandbox, model, rules=rules)
    result = workflow.run(plan=plan)
    assert result.status == "completed" and "Blocked" in last_tool_result(model)
    assert (sandbox.prepare_calls, sandbox.run_calls) == (0, 0)
    assert workflow.store.sandbox_events(result.run_id) == []


def test_ask_creates_an_approval_whose_details_show_the_exact_command(tmp_path: Path) -> None:
    sandbox = ScriptedSandbox()
    workflow, plan = build(tmp_path, sandbox, one_call())
    result = workflow.run(plan=plan)
    item = result.waiting[0]
    assert item.kind == "approval" and sandbox.run_calls == 0
    assert isinstance(item.details, dict) and item.details["tool"] == "run_tests"
    shown = item.details["sandbox"]
    assert isinstance(shown, dict)
    assert shown["argv"] == ["pytest", "-q", "tests"] and shown["profile"] == "tests"
    workflow.answer(item.id, "approve")
    assert workflow.resume(result.run_id).status == "completed" and sandbox.run_calls == 1


def test_a_denied_approval_does_not_run_anything(tmp_path: Path) -> None:
    sandbox, model = ScriptedSandbox(), one_call()
    workflow, plan = build(tmp_path, sandbox, model)
    waiting = workflow.run(plan=plan)
    workflow.answer(waiting.waiting[0].id, "deny")
    assert workflow.resume(waiting.run_id).status == "completed"
    assert sandbox.run_calls == 0 and "didn't approve" in last_tool_result(model)


def test_the_call_is_recorded_before_the_process_would_start(tmp_path: Path) -> None:
    sandbox = ScriptedSandbox()
    workflow, plan = build(tmp_path, sandbox, one_call(), rules=ALLOW)
    assert workflow.run(plan=plan).status == "completed"
    assert sandbox.seen == [("run", True, ["planned"])]


def test_a_refusal_in_prepare_leaves_no_call_and_costs_no_action(tmp_path: Path) -> None:
    sandbox, model = ScriptedSandbox(), one_call()
    sandbox.refuse = "path outside"
    workflow, plan = build(tmp_path, sandbox, model, rules=ALLOW)
    result = workflow.run(plan=plan)
    assert "Error: path outside" in last_tool_result(model)
    assert workflow.store.call(result.run_id, "one", 3) is None
    assert result.usage.get("actions", 0) == 0 and sandbox.run_calls == 0


def test_a_timeout_on_a_change_waits_and_is_never_retried(tmp_path: Path) -> None:
    sandbox = ScriptedSandbox(LIMIT)
    workflow, plan = build(tmp_path, sandbox, one_call(), rules=ALLOW)
    result = workflow.run(plan=plan)
    assert (result.status, result.waiting[0].kind, sandbox.run_calls) == ("waiting", "uncertain", 1)
    assert "Did the change happen?" in result.waiting[0].prompt
    again = workflow.resume(result.run_id)
    assert again.status == "waiting" and sandbox.run_calls == 1


def test_after_the_person_says_retry_it_runs_again_once(tmp_path: Path) -> None:
    sandbox = ScriptedSandbox(LIMIT, OK)
    workflow, plan = build(tmp_path, sandbox, one_call(), rules=ALLOW)
    first = workflow.run(plan=plan)
    workflow.answer(first.waiting[0].id, "retry")
    assert workflow.resume(first.run_id).status == "completed"
    assert sandbox.run_calls == 2


def test_after_done_it_does_not_run_again(tmp_path: Path) -> None:
    sandbox = ScriptedSandbox(LIMIT)
    workflow, plan = build(tmp_path, sandbox, one_call(), rules=ALLOW)
    first = workflow.run(plan=plan)
    workflow.answer(first.waiting[0].id, "done")
    assert workflow.resume(first.run_id).status == "completed" and sandbox.run_calls == 1


def test_a_timeout_on_a_read_returns_an_error_to_the_agent_and_finishes(tmp_path: Path) -> None:
    sandbox, model = ScriptedSandbox(LIMIT), one_call()
    workflow, plan = build(tmp_path, sandbox, model, effect="read", rules=ALLOW)
    result = workflow.run(plan=plan)
    assert "Error:" in last_tool_result(model)
    assert result.status == "completed" and sandbox.run_calls == 1


def test_a_refusal_from_run_finishes_with_an_error_for_both_effects(tmp_path: Path) -> None:
    sandbox, model = ScriptedSandbox(SandboxRefused("program not found")), one_call()
    workflow, plan = build(tmp_path, sandbox, model, rules=ALLOW)
    result = workflow.run(plan=plan)
    assert result.status == "completed" and "Error: program not found" in last_tool_result(model)
    assert [e["phase"] for e in workflow.store.sandbox_events(result.run_id)] == [
        "planned",
        "outcome",
    ]


def test_outcome_event_is_saved_for_success_and_for_uncertain(tmp_path: Path) -> None:
    for script, status in (([OK], "exited"), ([LIMIT], "timeout")):
        sandbox = ScriptedSandbox(*script)
        workflow, plan = build(tmp_path, sandbox, one_call(), rules=ALLOW)
        result = workflow.run(plan=plan)
        events = workflow.store.sandbox_events(result.run_id)
        assert [e["phase"] for e in events] == ["planned", "outcome"]
        assert isinstance(events[1]["data"], dict) and events[1]["data"]["status"] == status
        assert isinstance(events[0]["data"], dict) and events[0]["data"]["argv"][0] == "pytest"


def test_gap_warnings_become_one_event_per_call(tmp_path: Path) -> None:
    events: list[Event] = []
    sandbox = ScriptedSandbox(gaps={"memory": "not enforced here"})
    workflow, plan = build(tmp_path, sandbox, one_call(), rules=ALLOW)
    workflow.on_event = events.append
    workflow.run(plan=plan)
    gap_events = [e for e in events if e.kind == "sandbox"]
    assert len(gap_events) == 1 and "memory" in gap_events[0].message


def test_a_long_result_is_cut(tmp_path: Path) -> None:
    big = {**OK, "stdout": "x" * 60_000}
    sandbox, model = ScriptedSandbox(big), one_call()
    workflow, plan = build(tmp_path, sandbox, model, rules=ALLOW)
    workflow.run(plan=plan)
    assert "Only the first" in last_tool_result(model)


def test_cancellation_leaves_the_call_unresolved_and_says_so(tmp_path: Path) -> None:
    started = asyncio.Event()

    class Hanging(ScriptedSandbox):
        async def run(self, prepared: PreparedCall) -> dict[str, JsonValue]:
            started.set()
            await asyncio.sleep(60)
            raise AssertionError

    sandbox = Hanging()
    workflow, plan = build(tmp_path, sandbox, one_call(), rules=ALLOW)

    async def scenario() -> str:
        task = asyncio.create_task(workflow.arun(plan=plan))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return workflow.store.runs()[0].id

    run = asyncio.run(scenario())
    assert workflow.store.call(run, "one", 3).result is None  # type: ignore[union-attr]
    events = workflow.store.sandbox_events(run)
    assert [e["phase"] for e in events] == ["planned", "outcome"]
    assert json.dumps(events[1]["data"]).count("cancelled") == 1
