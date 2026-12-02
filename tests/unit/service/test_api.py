"""The API without a socket: routes, scopes and errors."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from api_support import JSON, OPERATOR, SUBMIT, api_for, req
from service_support import call, final

from autobot_flow import tool
from autobot_flow.adapters.base import ModelError
from autobot_flow.service.api import ROUTES, Api, Request
from autobot_flow.service.dispatcher import Dispatcher


def submit(api: Api, body: Any = None, token: str = SUBMIT, **headers: str) -> Any:
    return api.handle(
        req(
            "POST",
            "/v1/runs",
            token,
            {"inputs": {}} if body is None else body,
            **{**JSON, **headers},
        )
    )


def test_health_is_open_and_everything_else_needs_a_token(tmp_path: Path) -> None:
    api, *_ = api_for(tmp_path)
    assert api.handle(req("GET", "/healthz")).status == 200
    assert api.handle(req("GET", "/readyz")).body == {"ready": True, "held_items": 0}
    for path in ("/v1/info", "/v1/runs", "/v1/items", "/v1/simulation", "/v1/runs/abc"):
        r = api.handle(req("GET", path))
        assert r.status == 401 and r.headers["WWW-Authenticate"] == "Bearer"
        assert api.handle(req("GET", path, token="x" * 24)).status == 401
    for path in ("/v1/runs", "/v1/items/abc/answer", "/v1/runs/abc/resume"):
        assert api.handle(req("POST", path)).status == 401


def test_readyz_is_503_while_draining(tmp_path: Path) -> None:
    api, _, d = api_for(tmp_path)
    d.stop(0.0)
    r = api.handle(req("GET", "/readyz"))
    assert r.status == 503 and r.body == {"ready": False, "held_items": 0}


def test_submit_creates_a_queued_run_and_is_idempotent(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path)
    r = submit(api, **{"idempotency-key": "k-1"})
    assert r.status == 202 and r.body["status"] == "running" and r.body["active"] is True
    run = r.body["run_id"]
    again = submit(api, **{"idempotency-key": "k-1"})
    assert (again.status, again.body["run_id"]) == (200, run) and len(workflow.runs()) == 1
    assert [e.kind for e in workflow.store.journal(run)] == ["submitted"]
    assert workflow.store.journal(run)[0].actor == "submit"


def test_submit_without_key_journals_and_makes_new_runs(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path)
    a, b = submit(api), submit(api)
    assert a.body["run_id"] != b.body["run_id"] and len(workflow.runs()) == 2
    assert [e.kind for e in workflow.store.journal(a.body["run_id"])] == ["submitted"]


def test_idempotency_key_with_different_inputs_conflicts(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path, inputs={"who": "a name"})
    ok = submit(api, {"inputs": {"who": "a"}}, **{"idempotency-key": "k"})
    assert ok.status == 202
    r = submit(api, {"inputs": {"who": "b"}}, **{"idempotency-key": "k"})
    assert r.status == 409 and r.body["error"]["code"] == "conflict"
    assert len(workflow.runs()) == 1


@pytest.mark.parametrize(
    "body",
    [{"inputs": {}, "autonomy": "fully-autonomous"}, {"rules": []}, [], "x", {"inputs": []}],
)
def test_request_cannot_carry_anything_but_inputs(tmp_path: Path, body: Any) -> None:
    api, workflow, _ = api_for(tmp_path)
    r = api.handle(req("POST", "/v1/runs", SUBMIT, body, **JSON))
    assert r.status == 400 and workflow.runs() == []
    assert "fully-autonomous" not in json.dumps(r.body)


def test_headers_and_query_cannot_change_autonomy(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path)
    r = api.handle(
        req(
            "POST",
            "/v1/runs",
            SUBMIT,
            {"inputs": {}},
            {"autonomy": "fully-autonomous"},
            **{**JSON, "x-autonomy": "fully-autonomous"},
        )
    )
    assert r.status == 202
    assert json.loads(workflow.runs()[0].config)["autonomy"] == "semi-autonomous"


def test_unknown_and_missing_inputs_are_400(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path, inputs={"who": "a name"})
    missing = submit(api, {"inputs": {}})
    unknown = submit(api, {"inputs": {"who": "a", "zzz": "SECRETVALUE"}})
    assert missing.status == 400 and "who" in missing.body["error"]["message"]
    assert unknown.status == 400 and "SECRETVALUE" not in json.dumps(unknown.body)
    assert workflow.runs() == []


def test_missing_inputs_key_means_no_inputs(tmp_path: Path) -> None:
    api, *_ = api_for(tmp_path)
    assert api.handle(req("POST", "/v1/runs", SUBMIT, {}, **JSON)).status == 202


def test_wrong_content_type_415_malformed_400_and_oversize_413(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path)
    assert api.handle(req("POST", "/v1/runs", SUBMIT, {"inputs": {}})).status == 415
    bad = Request("POST", "/v1/runs", {"authorization": f"Bearer {SUBMIT}", **JSON}, b"{nope")
    assert api.handle(bad).status == 400
    deep = Request("POST", "/v1/runs", {"authorization": f"Bearer {SUBMIT}", **JSON}, b"[" * 100000)
    assert api.handle(deep).status == 400
    big = Request(
        "POST", "/v1/runs", {"authorization": f"Bearer {SUBMIT}", **JSON}, b"x" * 2_000_000
    )
    assert api.handle(big).status == 413
    small = Api(workflow, Dispatcher(workflow), api.tokens, max_body=10)
    assert small.handle(req("POST", "/v1/runs", SUBMIT, {"inputs": {}}, **JSON)).status == 413


@pytest.mark.parametrize("key", ["", "a b", "x" * 65, "a/b", "é"])
def test_idempotency_key_format_is_checked(tmp_path: Path, key: str) -> None:
    api, workflow, _ = api_for(tmp_path)
    assert submit(api, **{"idempotency-key": key}).status == 400
    assert workflow.runs() == []


def test_submit_response_warns_about_tools_that_will_hold_or_block(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None: ...

    @tool
    def drop() -> None: ...

    api, *_ = api_for(tmp_path, send, drop, rules=[{"action": "drop", "effect": "deny"}])
    r = submit(api)
    assert r.body["warnings"] == [
        "tool drop will always be blocked by a rule",
        "tool send will always be held for a person",
    ]


def held_run(tmp_path: Path, operator: bool = True) -> tuple[Api, Any, Dispatcher, str]:
    @tool
    def send(text: str) -> None:
        raise AssertionError("must not run")

    api, workflow, d = api_for(
        tmp_path,
        send,
        replies=[call("send", text="TOPSECRET"), final("ok")],
        operator=operator,
    )
    run, _ = workflow.create_run(plan=workflow.load_plan())
    d.claim_next()
    d.run_one(run)
    return api, workflow, d, run


def test_submit_scope_sees_items_without_details_operate_sees_details(tmp_path: Path) -> None:
    api, _, _, run = held_run(tmp_path)
    low = api.handle(req("GET", "/v1/items", SUBMIT)).body["items"][0]
    high = api.handle(req("GET", "/v1/items", OPERATOR)).body["items"][0]
    assert low["details"] is None and "TOPSECRET" not in json.dumps(low)
    assert high["details"] == {"tool": "send", "arguments": {"text": "TOPSECRET"}}
    assert low["run"] == run and low["kind"] == "approval"
    detail = api.handle(req("GET", f"/v1/runs/{run}", SUBMIT)).body
    assert "TOPSECRET" not in json.dumps(detail["items"])
    assert (
        api.handle(req("GET", f"/v1/runs/{run}", OPERATOR)).body["items"][0]["details"] is not None
    )


def test_non_approval_prompts_are_hidden_from_submit(tmp_path: Path) -> None:
    api, workflow, _, run = held_run(tmp_path)
    workflow.store.item(run, "one", 5, "question", "which account 12345?")
    items = api.handle(req("GET", "/v1/items", SUBMIT)).body["items"]
    assert [i["prompt"] is None for i in items] == [False, True]
    ops = api.handle(req("GET", "/v1/items", OPERATOR)).body["items"]
    assert ops[1]["prompt"] == "which account 12345?"


def test_only_operate_can_answer_and_it_is_journaled(tmp_path: Path) -> None:
    api, workflow, _, run = held_run(tmp_path)
    item = workflow.waiting(run)[0].id
    body = {"answer": "approve"}
    path = f"/v1/items/{item}/answer"
    assert api.handle(req("POST", path, SUBMIT, body, **JSON)).status == 403
    assert workflow.waiting(run)[0].answer is None
    ok = api.handle(req("POST", path, OPERATOR, body, **JSON))
    assert ok.status == 200 and ok.body["status"] == "answered"
    entry = next(e for e in workflow.store.journal(run) if e.kind == "answered")
    assert entry.actor == "operate" and entry.detail["choice"] == "approve"  # type: ignore[index]
    assert api.handle(req("POST", path, OPERATOR, body, **JSON)).status == 409


def test_answer_is_unavailable_without_an_operator_token(tmp_path: Path) -> None:
    api, workflow, _, run = held_run(tmp_path, operator=False)
    item = workflow.waiting(run)[0].id
    path = f"/v1/items/{item}/answer"
    assert api.handle(req("POST", path, SUBMIT, {"answer": "approve"}, **JSON)).status == 403
    assert api.handle(req("POST", path, "z" * 24, {"answer": "approve"}, **JSON)).status == 401
    assert workflow.waiting(run)[0].answer is None
    assert api.handle(req("GET", "/v1/info", SUBMIT)).body["answering_enabled"] is False


def test_bad_answer_is_400_unknown_item_404_and_no_values_echoed(tmp_path: Path) -> None:
    api, workflow, _, run = held_run(tmp_path)
    item = workflow.waiting(run)[0].id
    path = f"/v1/items/{item}/answer"
    bad = api.handle(req("POST", path, OPERATOR, {"answer": "ECHOME"}, **JSON))
    assert bad.status == 400 and "ECHOME" not in json.dumps(bad.body)
    assert api.handle(req("POST", path, OPERATOR, {"answer": 5}, **JSON)).status == 400
    assert api.handle(req("POST", path, OPERATOR, {"answer": "yes", "x": 1}, **JSON)).status == 400
    assert (
        api.handle(
            req("POST", "/v1/items/nope/answer", OPERATOR, {"answer": "approve"}, **JSON)
        ).status
        == 404
    )
    assert workflow.waiting(run)[0].answer is None


def test_answer_wakes_dispatcher_and_run_completes_with_output(tmp_path: Path) -> None:
    api, workflow, d, run = held_run(tmp_path)
    assert api.handle(req("GET", "/readyz")).body["held_items"] == 1
    item = workflow.waiting(run)[0].id
    api.handle(req("POST", f"/v1/items/{item}/answer", OPERATOR, {"answer": "deny"}, **JSON))
    assert d.claim_next() == run
    d.run_one(run)
    body = api.handle(req("GET", f"/v1/runs/{run}", SUBMIT)).body
    assert body["status"] == "completed" and body["output"] == "ok" and body["items"] == []
    assert [s["status"] for s in body["steps"]] == ["done"]


def test_run_detail_hides_output_until_completed_and_lists_runs(tmp_path: Path) -> None:
    api, _, _, run = held_run(tmp_path)
    body = api.handle(req("GET", f"/v1/runs/{run}", SUBMIT)).body
    assert body["status"] == "waiting" and body["output"] is None
    listing = api.handle(req("GET", "/v1/runs", SUBMIT)).body["runs"]
    assert [r["id"] for r in listing] == [run]
    assert api.handle(req("GET", "/v1/runs/zzzz", SUBMIT)).status == 404


@pytest.mark.parametrize("limit", ["0", "201", "abc", "-1", "\u0661"])
def test_run_list_limit_is_checked(tmp_path: Path, limit: str) -> None:
    api, *_ = api_for(tmp_path)
    assert api.handle(req("GET", "/v1/runs", SUBMIT, query={"limit": limit})).status == 400
    assert api.handle(req("GET", "/v1/runs", SUBMIT, query={"limit": "5"})).status == 200


def test_failed_run_shows_step_errors(tmp_path: Path) -> None:
    def broken(messages: Any) -> str:
        raise ModelError("the model is down")

    api, workflow, d = api_for(tmp_path, replies=broken)
    run, _ = workflow.create_run(plan=workflow.load_plan())
    d.claim_next()
    d.run_one(run)
    body = api.handle(req("GET", f"/v1/runs/{run}", OPERATOR)).body
    assert body["status"] == "failed" and body["errors"] == {"one": "the model is down"}
    assert body["steps"][0]["error"] == "the model is down"
    assert body["output"] is None


def test_submit_scope_never_sees_step_error_strings(tmp_path: Path) -> None:
    def broken(messages: Any) -> str:
        raise ModelError("the model is down: secret-argument")

    api, workflow, d = api_for(tmp_path, replies=broken)
    run, _ = workflow.create_run(plan=workflow.load_plan())
    d.claim_next()
    d.run_one(run)
    body = api.handle(req("GET", f"/v1/runs/{run}", SUBMIT)).body
    assert body["status"] == "failed" and body["errors"] == {}
    assert body["steps"][0]["status"] == "failed" and body["steps"][0]["error"] is None
    assert "secret-argument" not in json.dumps(body)
    assert "output" in body and "review" in body
    operate = api.handle(req("GET", f"/v1/runs/{run}", OPERATOR)).body
    assert operate["errors"] == {"one": "the model is down: secret-argument"}
    assert operate["steps"][0]["error"] == "the model is down: secret-argument"


def test_resume_route_requires_operate_and_a_failed_run(tmp_path: Path) -> None:
    api, workflow, _, run = held_run(tmp_path)
    path = f"/v1/runs/{run}/resume"
    assert api.handle(req("POST", path, SUBMIT)).status == 403
    assert api.handle(req("POST", path, OPERATOR)).status == 409  # waiting, not failed
    assert api.handle(req("POST", "/v1/runs/nope/resume", OPERATOR)).status == 404
    workflow.store.finish(run, "failed")
    ok = api.handle(req("POST", path, OPERATOR))
    assert ok.status == 202 and workflow.runs()[0].status == "running"
    assert workflow.store.journal(run)[-1].kind == "resumed"


def test_info_lists_forecast_and_autonomy_and_whether_answering_is_enabled(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None: ...

    api, *_ = api_for(tmp_path, send, inputs={"who": "a name"})
    body = api.handle(req("GET", "/v1/info", SUBMIT)).body
    assert body["autonomy"] == "semi-autonomous" and body["inputs"] == ["who"]
    assert body["forecast"] == {"send": "holds"} and body["answering_enabled"] is True
    assert body["version"]


def test_info_is_503_when_plan_is_missing(tmp_path: Path) -> None:
    api, workflow, _ = api_for(tmp_path)
    workflow.plan_path.unlink()
    assert api.handle(req("GET", "/v1/info", SUBMIT)).status == 503
    assert api.handle(req("GET", "/v1/simulation", SUBMIT)).status == 503
    assert submit(api).status == 503


def test_simulation_route_runs_without_calling_models_or_tools(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None:
        raise AssertionError("must not run")

    api, workflow, _ = api_for(tmp_path, send)
    r = api.handle(req("GET", "/v1/simulation", SUBMIT))
    assert r.status == 200 and r.body["status"] == "completed"  # type: ignore[index]
    assert workflow.runs() == []


def test_unknown_route_404_wrong_method_405(tmp_path: Path) -> None:
    api, *_ = api_for(tmp_path)
    assert api.handle(req("GET", "/nope", SUBMIT)).status == 404
    r = api.handle(req("DELETE", "/v1/runs", SUBMIT))
    assert r.status == 405 and "GET" in r.headers["Allow"] and "POST" in r.headers["Allow"]
    assert api.handle(req("POST", "/healthz")).status == 405


def test_internal_errors_do_not_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    api, workflow, _ = api_for(tmp_path)

    def boom() -> None:
        raise RuntimeError("DB at /x with " + SUBMIT)

    monkeypatch.setattr(workflow, "runs", boom, raising=False)
    monkeypatch.setattr(Dispatcher, "held_items", lambda self: boom())
    caplog.set_level(logging.INFO, logger="autobot_flow.service")
    r = api.handle(req("GET", "/readyz"))
    assert r.status == 500 and SUBMIT not in json.dumps(r.body) and SUBMIT not in caplog.text
    assert "/x" not in json.dumps(r.body) and "RuntimeError" in caplog.text


def test_route_table_is_what_the_guide_documents() -> None:
    assert sorted((m, p.pattern) for m, p, _, _ in ROUTES) == sorted(
        [
            ("GET", "/healthz"),
            ("GET", "/readyz"),
            ("GET", "/v1/info"),
            ("POST", "/v1/runs"),
            ("GET", "/v1/runs"),
            ("GET", "/v1/runs/([A-Za-z0-9]{1,32})"),
            ("GET", "/v1/items"),
            ("POST", "/v1/items/([A-Za-z0-9]{1,32})/answer"),
            ("POST", "/v1/runs/([A-Za-z0-9]{1,32})/resume"),
            ("GET", "/v1/simulation"),
        ]
    )


def test_tools_that_will_run_cause_no_warning(tmp_path: Path) -> None:
    @tool
    def send(text: str) -> None: ...

    api, *_ = api_for(
        tmp_path, send, rules=[{"action": "send", "effect": "allow", "approval": "never"}]
    )
    assert submit(api).body["warnings"] == []
