"""The main path: plan, simulate, run, pause, resume and review."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from autobot_flow import FlowError, ToolError, Workflow, tool
from autobot_flow.actions.tools import Tool
from autobot_flow.adapters.base import Completion, Message, ModelError
from autobot_flow.app.starter import write_starter
from autobot_flow.harness.replies import parse_object
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan, plan_source


def call(name: str, /, **arguments: Any) -> str:
    return json.dumps({"type": "tool", "tool": name, "arguments": arguments})


def final(output: Any) -> str:
    return json.dumps({"type": "final", "output": output})


class Script:
    """A model that answers with a function of the messages, or a list of replies."""

    name = "script"

    def __init__(self, replies: list[str] | Callable[[Sequence[Message]], str], **usage: Any):
        self.replies = replies
        self.usage = usage
        self.calls: list[list[Message]] = []

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300
    ) -> Completion:
        self.calls.append(list(messages))
        text = self.replies(messages) if callable(self.replies) else self.replies.pop(0)
        return Completion(text, self.name, **self.usage)


def make_plan(config: WorkflowConfig, tools: list[str], steps: Any = None) -> FlowPlan:
    return FlowPlan.model_validate(
        {
            "summary": "test",
            "agents": [{"name": "worker", "instructions": "Work.", "tools": tools}],
            "steps": steps or [{"id": "one", "agent": "worker", "task": "Do it."}],
            "result_step": (steps or [{"id": "one"}])[-1]["id"],
            "source": plan_source(config),
        }
    )


def make(
    tmp_path: Path, model: Script, *tools: Any, steps: Any = None, **config: Any
) -> tuple[Workflow, FlowPlan]:
    settings = WorkflowConfig.model_validate({"goal": "Test", **config})
    workflow = Workflow(settings, root=tmp_path, tools=tools, models={"default": model})
    return workflow, make_plan(settings, [t.__name__ for t in tools], steps)


ALLOW = [{"action": "send", "effect": "allow", "approval": "never"}]


def test_runs_a_tool_and_returns_the_result(tmp_path: Path) -> None:
    sent: list[str] = []

    @tool
    def send(text: str, times: int = 1) -> dict[str, int]:
        """Send text."""
        sent.extend([text] * times)
        return {"sent": times}

    model = Script([call("send", text="hi"), final({"ok": True})])
    workflow, plan = make(tmp_path, model, send, rules=ALLOW)
    result = workflow.run(plan=plan)
    assert (result.status, result.output, sent) == ("completed", {"ok": True}, ["hi"])
    assert '{"sent": 1}' in model.calls[1][-1].content
    assert result.usage == {"model_calls": 2, "actions": 1}


def test_approval_pauses_then_resumes_without_repeating(tmp_path: Path) -> None:
    sent: list[str] = []

    @tool
    async def send(text: str) -> None:
        sent.append(text)

    model = Script([call("send", text="hi"), final("done")])
    workflow, plan = make(tmp_path, model, send)
    waiting = workflow.run(plan=plan)
    assert (waiting.status, sent, len(model.calls)) == ("waiting", [], 1)
    item = waiting.waiting[0]
    assert item.details == {"tool": "send", "arguments": {"text": "hi"}}
    with pytest.raises(ValueError, match="approve, deny"):
        workflow.answer(item.id, "yes")
    workflow.answer(item.id, "approve")
    with pytest.raises(ValueError, match="already answered"):
        workflow.answer(item.id, "deny")
    result = workflow.resume(waiting.run_id)
    assert (result.status, sent, len(model.calls)) == ("completed", ["hi"], 2)
    assert workflow.resume(waiting.run_id).status == "completed"
    assert sent == ["hi"] and len(model.calls) == 2


def test_denied_and_blocked_tools_do_not_run(tmp_path: Path) -> None:
    @tool
    def send() -> None:
        raise AssertionError("must not run")

    workflow, plan = make(tmp_path, Script([call("send"), final("ok")]), send)
    waiting = workflow.run(plan=plan)
    workflow.answer(waiting.waiting[0].id, "deny")
    assert workflow.resume(waiting.run_id).status == "completed"
    model = Script([call("send"), final("ok")])
    workflow, plan = make(tmp_path, model, send, rules=[*ALLOW, {"action": "s*", "effect": "deny"}])
    assert workflow.run(plan=plan).status == "completed"
    assert "Blocked" in model.calls[1][-1].content


@pytest.mark.parametrize(("answer", "total"), [("done", 1), ("retry", 2)])
def test_unclear_change_asks_and_never_repeats_by_itself(
    tmp_path: Path, answer: str, total: int
) -> None:
    attempts: list[int] = []

    @tool
    def send() -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("connection lost")
        return "sent"

    workflow, plan = make(tmp_path, Script([call("send"), final("ok")]), send, rules=ALLOW)
    result = workflow.run(plan=plan)
    assert (result.status, result.waiting[0].kind) == ("waiting", "uncertain")
    assert workflow.resume(result.run_id).status == "waiting"
    assert len(attempts) == 1
    workflow.answer(result.waiting[0].id, answer)
    assert workflow.resume(result.run_id).status == "completed"
    assert len(attempts) == total


def test_process_stopped_during_a_change_asks_first(tmp_path: Path) -> None:
    attempts: list[int] = []

    @tool
    def send() -> None:
        attempts.append(1)
        raise KeyboardInterrupt

    workflow, plan = make(tmp_path, Script([call("send"), final("ok")]), send, rules=ALLOW)
    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan=plan)
    result = workflow.resume(workflow.runs()[0].id)
    assert (result.status, result.waiting[0].kind, len(attempts)) == ("waiting", "uncertain", 1)


def test_question_bad_replies_and_errors_go_back_to_the_agent(tmp_path: Path) -> None:
    @tool(effect="read")
    def look(name: str) -> str:
        raise LookupError("not found")

    @tool
    def send() -> None:
        raise ToolError("nothing was sent")

    model = Script(
        [
            "not json",
            '{"type": "dance"}',
            call("missing"),
            call("look"),
            call("look", name="x"),
            call("send"),
            json.dumps({"type": "ask", "question": "Which one?"}),
            final("blue"),
        ]
    )
    rules = [*ALLOW, {"action": "look"}]
    workflow, plan = make(tmp_path, model, look, send, rules=rules)
    waiting = workflow.run(plan=plan)
    assert [item.prompt for item in waiting.waiting] == ["Which one?"]
    workflow.answer(waiting.waiting[0].id, "blue")
    assert workflow.resume(waiting.run_id).output == "blue"
    replies = [messages[-1].content for messages in model.calls[1:]]
    for text, reply in zip(
        ["couldn't be used", "three formats", "no tool", "aren't valid", "not found",
         "nothing was sent", "answered: blue"], replies, strict=True
    ):  # fmt: skip
        assert text in reply


def test_parallel_steps_context_and_skipped_steps(tmp_path: Path) -> None:
    active = peak = 0

    class Slow(Script):
        async def complete(self, messages: Sequence[Message], **options: Any) -> Completion:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            active -= 1
            return await super().complete(messages, **options)

    steps = [
        {"id": "a", "agent": "worker", "task": "A"},
        {"id": "b", "agent": "worker", "task": "B"},
        {"id": "c", "agent": "worker", "task": "C", "after": ["a", "b"]},
    ]
    model = Slow(lambda messages: final(messages[1].content[6]))
    workflow, plan = make(tmp_path, model, steps=steps, inputs={"topic": "what to cover"})
    result = workflow.run({"topic": "cats"}, plan)
    assert (result.output, peak) == ("C", 2)
    last = model.calls[-1][1].content
    assert '"previous_steps": {"a": "A", "b": "B"}' in last and '"topic": "cats"' in last
    with pytest.raises(FlowError, match="missing: topic"):
        workflow.run({}, plan)
    with pytest.raises(FlowError, match="not in the config"):
        workflow.run({"topic": "x", "other": 1}, plan)

    broken = True

    def reply(messages: Sequence[Message]) -> str:
        if messages[1].content[6] == "A" and broken:
            raise ModelError("offline")
        return final("ok")

    workflow, plan = make(tmp_path, Script(reply), steps=steps)
    failed = workflow.run(plan=plan)
    assert (failed.status, failed.errors) == ("failed", {"a": "offline"})
    assert workflow.store.steps(failed.run_id)["c"].status == "skipped"
    broken = False
    assert workflow.resume(failed.run_id).status == "completed"


@pytest.mark.parametrize(
    ("budget", "usage", "text"),
    [
        ({"model_calls": 1}, {}, "1 model calls"),
        ({"actions": 0}, {}, "0 actions"),
        ({"tokens": 10}, {"input_tokens": 9, "output_tokens": 9}, "10 tokens"),
        ({"tokens": 10}, {}, "doesn't report tokens"),
        ({"usd": 1}, {"cost_usd": Decimal("1.5")}, "$1"),
        ({"usd": 1}, {}, "doesn't report cost"),
    ],
)
def test_budgets_stop_the_run(tmp_path: Path, budget: Any, usage: Any, text: str) -> None:
    @tool
    def send() -> None:
        pass

    model = Script([call("send"), final("ok")], **usage)
    workflow, plan = make(tmp_path, model, send, rules=ALLOW, budget=budget)
    result = workflow.run(plan=plan)
    assert result.status == "failed" and text in result.errors["one"]


def test_time_limit_and_turn_limit(tmp_path: Path) -> None:
    class Stuck(Script):
        async def complete(self, messages: Sequence[Message], **options: Any) -> Completion:
            await asyncio.sleep(60)
            raise AssertionError

    workflow, plan = make(tmp_path, Stuck([]), budget={"minutes": 0})
    assert "time limit" in workflow.run(plan=plan).errors["workflow"]
    workflow, plan = make(tmp_path, Script(lambda messages: "hmm"))
    assert "20 turns" in workflow.run(plan=plan).errors["one"]


@pytest.mark.parametrize(
    ("reply", "passed"),
    [('{"results": [{"passed": true, "reason": "Yes"}]}', True), ("what?", None)],
)
def test_review(tmp_path: Path, reply: str, passed: bool | None) -> None:
    workflow, plan = make(tmp_path, Script([final("x"), reply]), evaluation=["It is right"])
    result = workflow.run(plan=plan)
    assert result.status == "completed"
    assert (result.review[0]["criterion"], result.review[0]["passed"]) == ("It is right", passed)


def test_reviewer_passed_from_python_reviews_the_result(tmp_path: Path) -> None:
    worker = Script([final("x")])
    reviewer = Script(['{"results": [{"passed": true, "reason": "ok"}]}'])
    config = WorkflowConfig(goal="Test", evaluation=["It is right"])
    models = {"default": worker, "reviewer": reviewer}
    result = Workflow(config, root=tmp_path, models=models).run(plan=make_plan(config, []))
    assert (len(worker.calls), len(reviewer.calls)) == (1, 1)
    assert result.review[0]["passed"] is True


def test_reviewer_sees_the_tool_results(tmp_path: Path) -> None:
    @tool(effect="read")
    def look() -> str:
        return "the original notes"

    replies = [call("look"), final("summary"), '{"results": [{"passed": true, "reason": "r"}]}']
    model = Script(replies)
    rules = [{"action": "look"}]
    workflow, plan = make(tmp_path, model, look, rules=rules, evaluation=["Uses the notes"])
    assert workflow.run(plan=plan).review[0]["passed"] is True
    assert "the original notes" in model.calls[-1][1].content


@pytest.mark.parametrize(
    ("label", "risk", "rule", "waits"),
    [
        ("supervised", "low", {}, True),
        ("semi-autonomous", "low", {}, False),
        ("semi-autonomous", "high", {}, True),
        ("semi-autonomous", "high", {"risk": "low"}, False),
        ("fully-autonomous", "high", {}, False),
        ("fully-autonomous", "high", {"approval": "always"}, True),
        ("fully-autonomous", "high", {"effect": "ask"}, True),
        ("fully-autonomous", "high", {"when": {"to": "someone else"}}, True),
        ("custom", "high", {}, False),
    ],
)
def test_autonomy(tmp_path: Path, label: str, risk: Any, rule: Any, waits: bool) -> None:
    @tool(risk=risk)
    def send(to: str) -> None:
        pass

    model = Script([call("send", to="me"), final("ok")])
    labels = {"custom": {"low": "ask", "high": "run"}}
    rules = [{"action": "send", **rule}]
    workflow, plan = make(tmp_path, model, send, autonomy=label, labels=labels, rules=rules)
    assert (workflow.run(plan=plan).status == "waiting") == waits


def test_reads_need_a_matching_entry(tmp_path: Path) -> None:
    @tool(effect="read")
    def look(path: str) -> str:
        return path

    for path, status in (("a", "completed"), ("b", "waiting")):
        model = Script([call("look", path=path), final("ok")])
        reads = [{"action": "look", "when": {"path": "a"}}]
        workflow, plan = make(tmp_path, model, look, reads=reads)
        assert workflow.run(plan=plan).status == status


def test_planner_asks_then_repairs(tmp_path: Path) -> None:
    good = {
        "summary": "s",
        "agents": [{"name": "w", "instructions": "i"}],
        "steps": [{"id": "one", "agent": "w", "task": "t"}],
        "result_step": "one",
    }
    bad = {**good, "steps": [{"id": "one", "agent": "nobody", "task": "t", "after": ["one"]}]}
    model = Script(
        [
            '{"questions": ["Who reads it?"]}',
            '{"questions": ["Who reads it?"]}',
            json.dumps({**good, "steps": []}),
            "```json\n" + json.dumps(bad) + "\n```",
            json.dumps(good),
        ]
    )
    config = WorkflowConfig(goal="Write it")
    workflow = Workflow(config, root=tmp_path, models={"default": model})
    assert workflow.plan().questions == ["Who reads it?"]
    plan = workflow.plan({"Who reads it?": "Everyone"}).plan
    assert plan is not None and plan.clarifications == {"Who reads it?": "Everyone"}
    feedback = model.calls[-1][-1].content
    assert "no agent has this name" in feedback and "loop" in feedback
    workflow.save_plan(plan)
    assert workflow.load_plan() == plan
    stale = Workflow(WorkflowConfig(goal="New"), root=tmp_path, models={"default": model})
    with pytest.raises(FlowError, match="config changed"):
        stale.load_plan()
    broken = Workflow(config, root=tmp_path, models={"default": Script(lambda m: "no")})
    with pytest.raises(FlowError, match="after 4 tries"):
        broken.plan()


def test_starter_simulates_without_calls_or_changes(tmp_path: Path) -> None:
    write_starter(tmp_path, "claude-code:default")
    workflow = Workflow.from_file(tmp_path / "autobot.yaml")
    report = workflow.simulate()
    assert report.status == "completed" and not report.warnings
    assert sorted(report.order[:2]) == ["actions", "decisions"] and report.order[2] == "brief"
    assert "brief: save_brief" in report.tools and not report.approvals
    assert not (tmp_path / "brief.md").exists()
    assert not (tmp_path / ".autobot-flow").exists()
    with pytest.raises(FileExistsError):
        write_starter(tmp_path, "x:y")


def test_simulation_reports_approvals_and_blocks(tmp_path: Path) -> None:
    @tool
    def send(to: list[str], count: int, urgent: bool, note: str | None) -> None:
        raise AssertionError("must not run")

    @tool
    def delete() -> None:
        raise AssertionError("must not run")

    rules = [{"action": "delete", "effect": "deny"}]
    workflow, plan = make(tmp_path, Script([]), send, delete, rules=rules)
    report = workflow.simulate(plan)
    assert (report.status, report.approvals, report.blocked) == (
        "completed",
        ["one: send"],
        ["one: delete"],
    )


@pytest.mark.parametrize(
    "settings",
    [
        {"rules": [{"action": "x", "limit": {"count": 1}}]},
        {"labels": {"mine": {"low": "run"}}},
        {"scenarios": ["a.yaml"]},
        {"tools": ["missing.py"]},
    ],
)
def test_unsupported_settings_are_errors(tmp_path: Path, settings: Any) -> None:
    with pytest.raises(FlowError):
        Workflow(WorkflowConfig.model_validate({"goal": "x", **settings}), root=tmp_path)


def test_missing_model_bad_tools_and_running_loop(tmp_path: Path) -> None:
    workflow = Workflow(WorkflowConfig(goal="x"), root=tmp_path)
    with pytest.raises(FlowError, match="default"):
        workflow.plan()
    with pytest.raises(FlowError, match="no plan yet"):
        workflow.run()
    with pytest.raises(KeyError):
        workflow.resume("nope")
    with pytest.raises(TypeError, match="type hint"):
        tool(lambda value: value)
    with pytest.raises(TypeError, match="args"):

        @tool
        def many(*values: int) -> None: ...

    with pytest.raises(TypeError, match="decorator"):
        Workflow(WorkflowConfig(goal="x"), root=tmp_path, tools=[print])

    @tool(name="same")
    def first() -> None: ...

    with pytest.raises(FlowError, match="two tools"):
        Workflow(WorkflowConfig(goal="x"), root=tmp_path, tools=[first, first])

    async def inside() -> None:
        with pytest.raises(RuntimeError, match=r"await workflow\.aplan"):
            workflow.plan()

    asyncio.run(inside())


@pytest.mark.parametrize("text", ["", "[1]", '{"a": 1} {"b": 2}', "{oops"])
def test_replies_need_exactly_one_object(text: str) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        parse_object(text)


def test_invalid_arguments_for_a_json_schema_tool_are_not_recorded(tmp_path: Path) -> None:
    async def invoke(**arguments: Any) -> str:
        raise AssertionError("must not run")

    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"title": {"type": "string"}},
        "required": ["title"],
    }
    model = Script([call("ext.t", title=1), final("done")])
    workflow, plan = make(tmp_path, model, rules=[{"action": "ext.t", "effect": "allow"}])
    workflow.tools["ext.t"] = Tool("ext.t", "d", "change", "high", BaseModel, invoke, schema)
    plan = make_plan(workflow.config, ["ext.t"])
    result = workflow.run(plan=plan)
    assert result.output == "done"
    assert model.calls[1][-1].content.startswith("Error: those arguments aren't valid: [")
    assert all(workflow.store.call(result.run_id, "one", i) is None for i in range(10))
