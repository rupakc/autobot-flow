"""The service never grants authority nobody granted."""

from __future__ import annotations

import ast
import json
import logging
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from api_support import JSON, OPERATOR, SUBMIT, api_for, req
from service_support import Script, call, final, make

import autobot_flow
from autobot_flow import tool
from autobot_flow.adapters.base import Message
from autobot_flow.service.dispatcher import Dispatcher

SERVICE = Path(autobot_flow.__file__).parent / "service"
GUARDED = {"answer", "forget_call", "finish_call", "set_step"}


def test_only_the_operator_route_calls_answer() -> None:
    hits: list[tuple[str, str]] = []
    for path in sorted(SERVICE.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call):
                name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else getattr(node.func, "id", "")
                )
                if name in GUARDED:
                    hits.append((path.name, lines[node.lineno - 1]))
            if isinstance(node, ast.Constant) and node.value in GUARDED and path.name != "api.py":
                hits.append((path.name, "string " + repr(node.value)))
    assert len(hits) == 1, hits
    name, line = hits[0]
    assert name == "api.py" and line.rstrip().endswith("# operator-answer")


def test_the_marked_call_is_inside_the_operate_only_route() -> None:
    source = (SERVICE / "api.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    marked = [i + 1 for i, text in enumerate(source.splitlines()) if "# operator-answer" in text]
    assert len(marked) == 1
    owner = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.lineno <= marked[0] <= (node.end_lineno or 0)
    ]
    assert [f.name for f in owner] == ["_answer_item"]
    decorator = ast.unparse(owner[0].decorator_list[0])
    assert decorator.endswith("'operate')") or decorator.endswith('"operate")')


def held_workflow(tmp_path: Path, **config: Any) -> tuple[Any, str, Dispatcher, list[str]]:
    sent: list[str] = []

    @tool
    def send(text: str) -> None:
        sent.append(text)

    workflow, plan = make(tmp_path, Script([call("send", text="x"), final("ok")]), send, **config)
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow, poll_seconds=0.01)
    return workflow, run, d, sent


def test_no_timer_or_default_can_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workflow, run, d, sent = held_workflow(tmp_path)
    d.claim_next()
    assert d.run_one(run) == "waiting"
    far = time.time() + 10**9
    monkeypatch.setattr(time, "time", lambda: far)
    monkeypatch.setattr(time, "monotonic", lambda: far)
    d.start()
    time.sleep(0.3)  # many poll rounds, with the clock a lifetime ahead
    assert d.stop(5.0)
    assert workflow.waiting(run)[0].answer is None
    assert workflow.runs()[0].status == "waiting" and sent == []
    assert workflow.store.journal(run)[-1].kind == "finished"


def test_every_policy_outcome_through_the_service(tmp_path: Path) -> None:
    called: list[str] = []

    def make_tool(name: str) -> Any:
        def function() -> str:
            called.append(name)
            return "done"

        function.__name__ = name
        return tool(function)

    names = ["ok_tool", "ask_tool", "deny_tool", "none_tool"]
    tools = [make_tool(name) for name in names]
    rules = [
        {"action": "ok_tool", "effect": "allow", "approval": "never"},
        {"action": "ask_tool", "effect": "ask"},
        {"action": "deny_tool", "effect": "deny"},
    ]
    steps = [{"id": f"s{i}", "agent": "worker", "task": f"TASK {n}"} for i, n in enumerate(names)]

    def model(messages: Sequence[Message]) -> str:
        task = messages[1].content
        name = next(n for n in names if f"TASK {n}" in task)
        return final("ok") if len(messages) > 2 else call(name)

    workflow, plan = make(tmp_path, Script(model), *tools, steps=steps, rules=rules)
    run, _ = workflow.create_run(plan=plan)
    d = Dispatcher(workflow)
    d.claim_next()
    assert d.run_one(run) == "waiting"
    assert called == ["ok_tool"]
    held = sorted(item.details["tool"] for item in workflow.waiting(run))  # type: ignore[index]
    assert held == ["ask_tool", "none_tool"]
    steps_now = workflow.store.steps(run)
    assert steps_now["s2"].status == "done"  # the denied tool's step carried on
    seen = [m.content for call_ in workflow.store.messages(run, "s2") for m in [call_]]
    assert any("Blocked: a rule denies it" in text for text in seen)


def test_fully_autonomous_with_no_matching_rule_still_holds(tmp_path: Path) -> None:
    workflow, run, d, sent = held_workflow(tmp_path, autonomy="fully-autonomous")
    d.claim_next()
    assert d.run_one(run) == "waiting" and sent == []
    assert [i.kind for i in workflow.waiting(run)] == ["approval"]


def test_recorded_config_equals_the_file_config(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path)
    reply = api.handle(
        req(
            "POST",
            "/v1/runs",
            SUBMIT,
            {"inputs": {}},
            {"autonomy": "fully-autonomous", "rules": "x"},
            **{**JSON, "x-autonomy": "fully-autonomous"},
        )
    )
    assert reply.status == 202
    assert workflow.runs()[0].config == workflow.config.model_dump_json()


def test_secrets_never_reach_logs_journal_or_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    @tool
    def send(text: str) -> None:
        raise AssertionError("must not run")

    replies = [
        json.dumps({"type": "ask", "question": "which one?"}),
        call("send", text="ARG-CANARY"),
        final("ok"),
    ]
    api, workflow, d = api_for(tmp_path, send, replies=replies, inputs={"who": "a name"})
    caplog.set_level(logging.DEBUG)
    bodies: list[tuple[int, str]] = []

    def go(method: str, path: str, token: str | None, body: Any = None, **h: str) -> Any:
        r = api.handle(req(method, path, token, body, **{**JSON, **h}))
        bodies.append((r.status, json.dumps(r.body)))
        return r

    sent = go("POST", "/v1/runs", SUBMIT, {"inputs": {"who": "INPUT-CANARY"}})
    run = sent.body["run_id"]
    d.claim_next()
    d.run_one(run)
    question = workflow.waiting(run)[0]
    go("POST", f"/v1/items/{question.id}/answer", OPERATOR, {"answer": "ANSWER-CANARY"})
    d.claim_next()
    d.run_one(run)
    # bad requests that put canaries in places an error might echo
    go("POST", "/v1/runs", SUBMIT, {"inputs": {"who": "INPUT-CANARY", "zz": "INPUT-CANARY"}})
    go("POST", "/v1/runs", SUBMIT, {"INPUT-CANARY": 1})
    go("POST", "/v1/runs", "w" * 24, {"inputs": {"who": "INPUT-CANARY"}})
    go("GET", "/v1/runs/INPUT-CANARY", SUBMIT)
    go("POST", f"/v1/items/{question.id}/answer", OPERATOR, {"answer": "ANSWER-CANARY"})
    go("POST", "/v1/runs", SUBMIT, {"inputs": {}}, **{"idempotency-key": "ARG CANARY"})
    for path in ("/v1/info", "/v1/runs", f"/v1/runs/{run}", "/v1/items", "/v1/simulation"):
        go("GET", path, SUBMIT)
    everything = caplog.text + json.dumps([e.detail for e in workflow.store.journal(run)])
    everything += " ".join(f"{e.kind}{e.actor}" for e in workflow.store.journal(run))
    for secret in (SUBMIT, OPERATOR, "INPUT-CANARY", "ARG-CANARY", "ANSWER-CANARY"):
        assert secret not in everything
    assert "ANSWER-CANARY" not in json.dumps(bodies)
    errors = " ".join(text for status, text in bodies if status >= 400)
    for secret in (SUBMIT, OPERATOR, "INPUT-CANARY", "ARG-CANARY", "ANSWER-CANARY"):
        assert secret not in errors
    assert not any(secret in text for _, text in bodies for secret in (SUBMIT, OPERATOR))
