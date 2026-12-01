"""A restart resumes unfinished runs, holds uncertain changes and never repeats them."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from api_support import OPERATOR, SUBMIT, req
from serve_support import TOKEN, Models, make_project, start
from serve_support import call as http
from service_support import ALLOW, Script, call, final, make, wait_until

from autobot_flow import Workflow, tool
from autobot_flow.adapters.base import Message
from autobot_flow.service.api import Api
from autobot_flow.service.dispatcher import Dispatcher
from autobot_flow.service.settings import Tokens

# The agent numbers a tool call by the length of its conversation: system, task, its reply.
CALL_INDEX = 3
ALLOW_PAY = [{"action": "pay", "effect": "allow", "approval": "never"}]


def reopen(workflow: Workflow, model: Script, *tools: Any) -> Workflow:
    """A new process on the same directory: new workflow, new models, same database."""
    return Workflow(
        workflow.config,
        root=workflow.root,
        tools=tools,
        models={"default": model},
        state_dir=workflow.state_dir,
    )


def test_unfinished_run_resumes_after_restart_without_repeating_finished_steps(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    @tool
    def send(text: str) -> None:
        calls.append(text)

    steps = [
        {"id": "first", "agent": "worker", "task": "TASK first"},
        {"id": "second", "agent": "worker", "task": "TASK second", "after": ["first"]},
    ]

    def crashing(messages: Sequence[Message]) -> str:
        if "TASK first" in messages[1].content:
            return call("send", text="one") if len(messages) <= 2 else final("1")
        raise RuntimeError("the process dies here")

    workflow, plan = make(tmp_path, Script(crashing), send, steps=steps, rules=ALLOW)
    run, _ = workflow.create_run(plan=plan)
    first = Dispatcher(workflow)
    assert first.claim_next() == run
    assert first.run_one(run) == "error"
    assert workflow.runs()[0].status == "running" and calls == ["one"]

    def healthy(messages: Sequence[Message]) -> str:
        return final("2")

    again = reopen(workflow, Script(healthy), send)
    second = Dispatcher(again)
    assert second.claim_next() == run
    assert second.run_one(run) == "completed"
    assert calls == ["one"]
    assert again.store.steps(run)["second"].output == "2"


def test_crash_after_start_call_of_a_change_holds_instead_of_repeating(tmp_path: Path) -> None:
    calls: list[int] = []

    @tool
    def pay(amount: int) -> str:
        calls.append(amount)
        return "paid"

    workflow, plan = make(
        tmp_path, Script([call("pay", amount=5), final("ok")]), pay, rules=ALLOW_PAY
    )
    run, _ = workflow.create_run(plan=plan)
    # the crash window: the call was started and never finished
    workflow.store.start_call(run, "one", CALL_INDEX, "pay", {"amount": 5})
    d = Dispatcher(workflow)
    d.claim_next()
    assert d.run_one(run) == "waiting" and calls == []
    assert [i.kind for i in workflow.waiting(run)] == ["uncertain"]
    # a service restart does not change that
    d2 = Dispatcher(workflow)
    assert d2.claim_next() is None and calls == []
    # the operator says it did not happen: now, and only now, it runs once
    workflow.answer(workflow.waiting(run)[0].id, "retry")
    assert d2.claim_next() == run and d2.run_one(run) == "completed" and calls == [5]


def test_done_answer_continues_without_running(tmp_path: Path) -> None:
    calls: list[int] = []

    @tool
    def pay(amount: int) -> str:
        calls.append(amount)
        return "paid"

    workflow, plan = make(
        tmp_path, Script([call("pay", amount=5), final("ok")]), pay, rules=ALLOW_PAY
    )
    run, _ = workflow.create_run(plan=plan)
    workflow.store.start_call(run, "one", CALL_INDEX, "pay", {"amount": 5})
    d = Dispatcher(workflow)
    d.claim_next()
    d.run_one(run)
    workflow.answer(workflow.waiting(run)[0].id, "done")
    assert d.claim_next() == run and d.run_one(run) == "completed" and calls == []


def test_read_tool_interrupted_mid_call_reruns(tmp_path: Path) -> None:
    calls: list[str] = []

    @tool(effect="read", risk="low")
    def look(name: str) -> str:
        calls.append(name)
        return "seen"

    rules = [{"action": "look", "effect": "allow"}]
    workflow, plan = make(
        tmp_path, Script([call("look", name="a"), final("ok")]), look, rules=rules
    )
    run, _ = workflow.create_run(plan=plan)
    workflow.store.start_call(run, "one", CALL_INDEX, "look", {"name": "a"})
    d = Dispatcher(workflow)
    d.claim_next()
    assert d.run_one(run) == "completed" and calls == ["a"]


def test_held_item_survives_restart_and_is_listed(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None:
        raise AssertionError("must not run")

    workflow, plan = make(tmp_path, Script([call("send", text="x"), final("ok")]), send)
    workflow.save_plan(plan)
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    d.claim_next()
    d.run_one(run)
    again = reopen(workflow, Script([]), send)
    api = Api(again, Dispatcher(again), Tokens(SUBMIT, OPERATOR))
    items = api.handle(req("GET", "/v1/items", SUBMIT)).body["items"]  # type: ignore[index]
    assert [i["run"] for i in items] == [run]
    assert api.handle(req("GET", "/readyz")).body["held_items"] == 1  # type: ignore[index]


def test_quarantined_run_is_not_reclaimed_after_restart_until_operator_resume(
    tmp_path: Path,
) -> None:
    workflow, plan = make(tmp_path, Script([final("ok")]))
    run, _ = workflow.create_run(plan=plan)
    for _ in range(3):
        assert Dispatcher(workflow).claim_next() == run  # three starts that never finish
    assert Dispatcher(workflow).claim_next() is None
    assert workflow.runs()[0].status == "failed"
    restarted = reopen(workflow, Script([final("ok")]))
    d = Dispatcher(restarted)
    assert d.claim_next() is None
    assert d.requeue(run) is True
    assert d.claim_next() == run and d.run_one(run) == "completed"


def test_quarantine_never_answers_or_repeats_a_started_change(tmp_path: Path) -> None:
    calls: list[int] = []

    @tool
    def pay(amount: int) -> str:
        calls.append(amount)
        return "paid"

    workflow, plan = make(
        tmp_path, Script([call("pay", amount=5), final("ok")]), pay, rules=ALLOW_PAY
    )
    run, _ = workflow.create_run(plan=plan)
    workflow.store.start_call(run, "one", CALL_INDEX, "pay", {"amount": 5})
    for _ in range(3):
        Dispatcher(workflow).claim_next()
    d = Dispatcher(workflow)
    assert d.claim_next() is None and workflow.runs()[0].status == "failed"
    assert d.requeue(run) is True  # an operator resume
    d.claim_next()
    assert d.run_one(run) == "waiting"  # still held as uncertain
    assert calls == [] and [i.kind for i in workflow.waiting(run)] == ["uncertain"]


def test_two_runs_one_held_one_free_progress_independently(tmp_path: Path) -> None:
    sent: list[str] = []

    @tool
    def send(text: str) -> None:
        sent.append(text)

    def model(messages: Sequence[Message]) -> str:
        if len(messages) > 2:
            return final("ok")
        who = messages[1].content
        return call("send", text="held") if "HOLD" in who else final("free")

    rules = [{"action": "send", "effect": "allow", "approval": "never", "when": {"text": "go"}}]
    workflow, plan = make(
        tmp_path, Script(model), send, rules=rules, inputs={"mode": "HOLD or FREE"}
    )
    held, _ = workflow.create_run({"mode": "HOLD"}, plan)
    free, _ = workflow.create_run({"mode": "FREE"}, plan)
    d = Dispatcher(workflow, workers=2, poll_seconds=0.01)
    d.start()
    wait_until(
        lambda: {r.id: r.status for r in workflow.runs()} == {held: "waiting", free: "completed"}
    )
    assert d.stop(5.0) and sent == []
    assert len(workflow.waiting(held)) == 1


def test_service_end_to_end_restart_through_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models()
    monkeypatch.setattr("autobot_flow.app.workflow.create_model", models)
    project = make_project(tmp_path / "proj", "autonomy: semi-autonomous\n")
    models.script.replies = [call("send"), final("sent it")]
    env = {"AUTOBOT_FLOW_OPERATOR_TOKEN": "p" * 24}
    first = start(project, env=env)
    status, reply = http(first.base + "/v1/runs", TOKEN, {"inputs": {}})
    assert status == 202 and reply["warnings"] == ["tool send will always be held for a person"]
    run = reply["run_id"]
    wait_until(lambda: first.flow.runs()[0].status == "waiting")
    first.shut_down()
    assert first.codes == [0]
    # a second service on the same directory finds the held item and nothing is re-asked
    second = start(project, env=env)
    _, items = http(second.base + "/v1/items", TOKEN)
    assert [i["run"] for i in items["items"]] == [run] and items["items"][0]["details"] is None
    item = items["items"][0]["id"]
    assert http(f"{second.base}/v1/items/{item}/answer", TOKEN, {"answer": "approve"})[0] == 403
    status, _ = http(f"{second.base}/v1/items/{item}/answer", "p" * 24, {"answer": "approve"})
    assert status == 200
    wait_until(lambda: second.flow.runs()[0].status == "completed")
    _, detail = http(f"{second.base}/v1/runs/{run}", TOKEN)
    assert detail["output"] == "sent it"
    second.shut_down()
    answered = [e for e in second.flow.store.journal(run) if e.kind == "answered"]
    assert [e.actor for e in answered] == ["operate"]
