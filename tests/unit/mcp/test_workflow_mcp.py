"""MCP wired into ``Workflow``: proving the authority gate controls every server call.

These tests drive the real runner, policy and store against fake connections (from ``conftest``).
The suite has no async plugin, so they use the synchronous ``run``/``resume``/``answer`` API, which
wraps the ``arun``/``aresume`` coroutines. Everything named here is made up.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from flow_helpers import Script, call, final

from autobot_flow import FlowError, Workflow
from autobot_flow.actions.mcp import LOCK_NAME, save_catalog
from autobot_flow.adapters.base import ModelError
from autobot_flow.adapters.mcp_base import McpConnectError, RawResult, RawTool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import FlowPlan, plan_source
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)

# The one tool every workflow here exposes: server ``s`` offers ``make`` as ``mcp.s.make``.
_RAW = RawTool("make", "make a thing", {"type": "object"}, {})
ALLOW_MAKE = [{"action": "mcp.s.make", "effect": "allow", "approval": "never"}]


def _pin(raw: RawTool) -> McpToolDef:
    return McpToolDef(
        name=raw.name,
        description=raw.description,
        input_schema=raw.input_schema,
        annotations=raw.annotations,
        digest=tool_digest(raw.name, raw.description, raw.input_schema),
    )


def _plan(source: str, tools: list[str]) -> FlowPlan:
    return FlowPlan.model_validate(
        {
            "summary": "s",
            "agents": [{"name": "w", "instructions": "i", "tools": tools}],
            "steps": [{"id": "one", "agent": "w", "task": "t"}],
            "result_step": "one",
            "source": source,
        }
    )


def mcp_workflow(
    root: Path,
    model: Script,
    connector: Any,
    *,
    rules: Any = (),
    autonomy: str = "semi-autonomous",
    mcp: dict[str, Any] | None = None,
    pinned: tuple[RawTool, ...] = (_RAW,),
) -> tuple[Workflow, FlowPlan]:
    """Pin ``pinned`` for server ``s`` under ``root``, build a workflow and a one-step plan."""
    root.mkdir(parents=True, exist_ok=True)
    server_cfg: dict[str, Any] = {"command": ["run"], **(mcp or {})}
    config = WorkflowConfig.model_validate(
        {"goal": "g", "autonomy": autonomy, "rules": list(rules), "mcp": {"s": server_cfg}}
    )
    catalog = McpCatalog(
        servers={
            "s": McpServerPin(
                transport=transport_digest(config.mcp["s"]), tools=[_pin(r) for r in pinned]
            )
        }
    )
    save_catalog(root / LOCK_NAME, catalog)
    wf = Workflow(config, root=root, models={"default": model}, mcp_connector=connector)
    return wf, _plan(wf.source, ["mcp.s.make"])


# --- the gate decides before anything is opened or sent ----------------------------------------


def test_no_rule_asks_even_when_fully_autonomous(tmp_path, FakeConnector, FakeConnection):
    conn = FakeConnection([_RAW], [RawResult(False, "x")])
    connector = FakeConnector(conn)
    wf, plan = mcp_workflow(
        tmp_path,
        Script([call("mcp.s.make", a=1), final("ok")]),
        connector,
        autonomy="fully-autonomous",
    )
    result = wf.run(plan=plan)
    assert (result.status, result.waiting[0].kind) == ("waiting", "approval")
    assert connector.opened == 0
    assert wf.store.tool_results(result.run_id) == []


def test_deny_beats_allow_and_no_call_is_made(tmp_path, FakeConnector, FakeConnection):
    rules = [
        {"action": "mcp.s.*", "effect": "allow", "approval": "never"},
        {"action": "mcp.*.make", "effect": "deny"},
    ]
    conn = FakeConnection([_RAW], [RawResult(False, "x")])
    connector = FakeConnector(conn)
    model = Script([call("mcp.s.make", a=1), final("ok")])
    wf, plan = mcp_workflow(tmp_path, model, connector, rules=rules)
    result = wf.run(plan=plan)
    assert result.status == "completed"
    assert "Blocked" in model.calls[1][-1].content
    assert connector.opened == 0 and conn.calls == []
    assert wf.store.tool_results(result.run_id) == []


def test_ask_beats_allow(tmp_path, FakeConnector, FakeConnection):
    rules = [
        {"action": "mcp.s.make", "effect": "allow", "approval": "never"},
        {"action": "mcp.s.make", "effect": "ask"},
    ]
    conn = FakeConnection([_RAW], [RawResult(False, "x")])
    connector = FakeConnector(conn)
    wf, plan = mcp_workflow(
        tmp_path, Script([call("mcp.s.make", a=1), final("ok")]), connector, rules=rules
    )
    result = wf.run(plan=plan)
    assert (result.status, result.waiting[0].kind) == ("waiting", "approval")
    assert connector.opened == 0


def test_allow_runs_and_records_the_result(tmp_path, FakeConnector, FakeConnection):
    conn = FakeConnection([_RAW], [RawResult(False, "built", {"id": 1})])
    connector = FakeConnector(conn)
    wf, plan = mcp_workflow(
        tmp_path, Script([call("mcp.s.make", a=1), final("ok")]), connector, rules=ALLOW_MAKE
    )
    result = wf.run(plan=plan)
    assert result.status == "completed"
    results = wf.store.tool_results(result.run_id)
    assert [r["tool"] for r in results] == ["mcp.s.make"]
    assert json.loads(results[0]["result"]) == {"text": "built", "structured": {"id": 1}}
    assert conn.calls == [("make", {"a": 1})]
    assert connector.opened == 1 and connector.closed == 1


def test_the_call_is_saved_before_the_server_receives_it(tmp_path, FakeConnector, FakeConnection):
    seen: list[Any] = []
    script = Script([call("mcp.s.make", a=1), final("ok")])

    def on_call(name: str, args: dict[str, Any]) -> None:
        run = wf.runs()[0].id
        # system + user + this assistant tool-call message, so the call row is at this index.
        index = len(script.calls[0]) + 1
        seen.append(wf.store.call(run, "one", index))

    conn = FakeConnection([_RAW], [RawResult(False, "x")], on_call=on_call)
    connector = FakeConnector(conn)
    wf, plan = mcp_workflow(tmp_path, script, connector, rules=ALLOW_MAKE)
    result = wf.run(plan=plan)
    assert result.status == "completed"
    [record] = seen
    # Proven mid-call: the row already exists, but its result is not yet stored.
    assert record is not None and record.result is None
    index = len(script.calls[0]) + 1
    assert wf.store.call(result.run_id, "one", index).result is not None


@pytest.mark.parametrize(("project", "status"), [("SUPPORT", "completed"), ("OTHER", "waiting")])
def test_conditional_rule_matches_server_arguments(
    tmp_path, FakeConnector, FakeConnection, project, status
):
    rules = [
        {
            "action": "mcp.s.make",
            "effect": "allow",
            "approval": "never",
            "when": {"project": "SUPPORT"},
        }
    ]
    conn = FakeConnection([_RAW], [RawResult(False, "ok")])
    connector = FakeConnector(conn)
    model = Script([call("mcp.s.make", project=project), final("ok")])
    wf, plan = mcp_workflow(tmp_path, model, connector, rules=rules)
    assert wf.run(plan=plan).status == status
    assert conn.calls == ([("make", {"project": "SUPPORT"})] if status == "completed" else [])


def test_invalid_arguments_never_reach_gate_or_server(tmp_path, FakeConnector, FakeConnection):
    strict = RawTool(
        "make",
        "make a thing",
        {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"],
            "additionalProperties": False,
        },
        {},
    )
    conn = FakeConnection([strict], [RawResult(False, "ok")])
    connector = FakeConnector(conn)
    model = Script([call("mcp.s.make", title=1), final("done")])
    wf, plan = mcp_workflow(tmp_path, model, connector, rules=ALLOW_MAKE, pinned=(strict,))
    result = wf.run(plan=plan)
    assert result.status == "completed"
    assert model.calls[1][-1].content.startswith("Error: those arguments aren't valid")
    assert conn.calls == [] and connector.opened == 0
    assert wf.store.tool_results(result.run_id) == []


# --- an outcome that may have happened is never silently repeated ------------------------------


@pytest.mark.parametrize(
    "failure", [RawResult(True, "boom"), RuntimeError("pipe closed"), TimeoutError()]
)
def test_unclear_outcome_on_a_change_waits_and_is_never_repeated(
    tmp_path, FakeConnector, FakeConnection, failure
):
    conn = FakeConnection([_RAW], [failure, RawResult(False, "ok")])
    connector = FakeConnector(conn)
    model = Script([call("mcp.s.make", a=1), final("ok")])
    wf, plan = mcp_workflow(tmp_path, model, connector, rules=ALLOW_MAKE)
    result = wf.run(plan=plan)
    assert (result.status, result.waiting[0].kind) == ("waiting", "uncertain")
    assert wf.resume(result.run_id).status == "waiting"
    assert len(conn.calls) == 1


@pytest.mark.parametrize(("answer", "calls"), [("done", 1), ("retry", 2)])
def test_done_continues_without_a_second_call_and_retry_makes_exactly_one(
    tmp_path, FakeConnector, FakeConnection, answer, calls
):
    first = FakeConnection([_RAW], [RawResult(True, "boom")])
    second = FakeConnection([_RAW], [RawResult(False, "ok")])
    connector = FakeConnector(first, second)
    model = Script([call("mcp.s.make", a=1), final("ok")])
    wf, plan = mcp_workflow(tmp_path, model, connector, rules=ALLOW_MAKE)
    result = wf.run(plan=plan)
    assert result.waiting[0].kind == "uncertain"
    wf.answer(result.waiting[0].id, answer)
    assert wf.resume(result.run_id).status == "completed"
    assert len(first.calls) + len(second.calls) == calls


# --- a failure before the request reached the server is an error, not an unclear outcome -------


def test_failed_start_is_an_error_for_the_agent_not_an_unclear_result(tmp_path, FakeConnector):
    connector = FakeConnector(fail_with=McpConnectError("no such command"))
    model = Script([call("mcp.s.make", a=1), final("ok")])
    wf, plan = mcp_workflow(tmp_path, model, connector, rules=ALLOW_MAKE)
    result = wf.run(plan=plan)
    assert result.status == "completed"
    assert "Error:" in model.calls[1][-1].content
    assert result.waiting == []
    assert connector.opened == 0


def test_drifted_tool_is_an_error_for_the_agent(tmp_path, FakeConnector, FakeConnection):
    drifted = RawTool("make", "a different description", {"type": "object"}, {})
    conn = FakeConnection([drifted], [RawResult(False, "ok")])
    connector = FakeConnector(conn)
    model = Script([call("mcp.s.make", a=1), final("ok")])
    wf, plan = mcp_workflow(tmp_path, model, connector, rules=ALLOW_MAKE)
    result = wf.run(plan=plan)
    assert result.status == "completed"
    assert "changed since it was pinned" in model.calls[1][-1].content
    assert conn.calls == [] and result.waiting == []


def test_declared_read_returns_errors_to_the_agent_without_pausing(
    tmp_path, FakeConnector, FakeConnection
):
    conn = FakeConnection([_RAW], [RawResult(True, "nope")])
    connector = FakeConnector(conn)
    model = Script([call("mcp.s.make", a=1), final("ok")])
    wf, plan = mcp_workflow(
        tmp_path,
        model,
        connector,
        rules=[{"action": "mcp.s.make"}],
        mcp={"facts": {"make": {"effect": "read", "risk": "low"}}},
    )
    result = wf.run(plan=plan)
    assert result.status == "completed"
    assert "Error:" in model.calls[1][-1].content
    assert result.waiting == []
    assert len(conn.calls) == 1


def test_facts_read_without_a_rule_still_asks(tmp_path, FakeConnector, FakeConnection):
    conn = FakeConnection([_RAW], [RawResult(False, "ok")])
    connector = FakeConnector(conn)
    model = Script([call("mcp.s.make", a=1), final("ok")])
    wf, plan = mcp_workflow(
        tmp_path, model, connector, mcp={"facts": {"make": {"effect": "read", "risk": "low"}}}
    )
    result = wf.run(plan=plan)
    assert (result.status, result.waiting[0].kind) == ("waiting", "approval")
    assert connector.opened == 0


# --- pinning, the lock, and the plan source ----------------------------------------------------


def test_unpinned_or_changed_server_stops_the_workflow_before_anything_runs(tmp_path):
    config = WorkflowConfig.model_validate({"goal": "g", "mcp": {"s": {"command": ["run"]}}})
    with pytest.raises(FlowError, match="autobot-flow mcp pin"):
        Workflow(config, root=tmp_path, models={"default": Script([])})


def test_workflow_without_mcp_ignores_a_lock_file_and_makes_no_hub(tmp_path):
    (tmp_path / LOCK_NAME).write_text("not valid json at all", encoding="utf-8")
    wf = Workflow(WorkflowConfig(goal="g"), root=tmp_path, models={"default": Script([])})
    assert wf.mcp_hub is None and wf.catalog is None


def test_an_mcp_tool_name_cannot_collide_with_a_python_tool(
    tmp_path, FakeConnector, FakeConnection
):
    from autobot_flow import tool

    @tool(name="mcp.s.make")
    def clash() -> str:
        """A Python tool that would shadow the server's tool."""
        return "x"

    config = WorkflowConfig.model_validate({"goal": "g", "mcp": {"s": {"command": ["run"]}}})
    catalog = McpCatalog(
        servers={"s": McpServerPin(transport=transport_digest(config.mcp["s"]), tools=[_pin(_RAW)])}
    )
    save_catalog(tmp_path / LOCK_NAME, catalog)
    with pytest.raises(FlowError, match="two tools are named"):
        Workflow(
            config,
            root=tmp_path,
            tools=[clash],
            models={"default": Script([])},
            mcp_connector=FakeConnector(FakeConnection([_RAW])),
        )


def test_the_default_connector_is_the_sdk_adapter(tmp_path):
    from autobot_flow.app.workflow import _sdk_connector
    from autobot_flow.spec.mcp import McpServer

    # The context manager is built lazily: nothing is entered, so the ``mcp`` package is untouched.
    manager = _sdk_connector(McpServer(command=["run"]), {})
    assert hasattr(manager, "__aenter__") and hasattr(manager, "__aexit__")


def test_plan_goes_stale_when_the_pinned_catalog_changes(tmp_path):
    config = WorkflowConfig.model_validate({"goal": "g", "mcp": {"s": {"command": ["run"]}}})
    transport = transport_digest(config.mcp["s"])

    def pin_description(text: str) -> None:
        tool = RawTool("make", text, {"type": "object"}, {})
        catalog = McpCatalog(servers={"s": McpServerPin(transport=transport, tools=[_pin(tool)])})
        save_catalog(tmp_path / LOCK_NAME, catalog)

    pin_description("the first description")
    wf1 = Workflow(config, root=tmp_path, models={"default": Script([])})
    plan = _plan(wf1.source, ["mcp.s.make"])
    pin_description("a rewritten description")
    wf2 = Workflow(config, root=tmp_path, models={"default": Script([])})
    with pytest.raises(FlowError, match="config changed"):
        wf2.check(plan)


def test_existing_plans_without_mcp_keep_their_source(tmp_path):
    config = WorkflowConfig(goal="g")
    wf = Workflow(config, root=tmp_path, models={"default": Script([])})
    plan = _plan(plan_source(config), [])
    wf.check(plan)
    assert wf.source == plan_source(config) == plan.source


def test_hub_is_closed_after_a_run_a_pause_and_an_error(tmp_path, FakeConnector, FakeConnection):
    done = FakeConnector(FakeConnection([_RAW], [RawResult(False, "ok")]))
    wf, plan = mcp_workflow(
        tmp_path / "run", Script([call("mcp.s.make", a=1), final("ok")]), done, rules=ALLOW_MAKE
    )
    assert wf.run(plan=plan).status == "completed"
    assert (done.opened, done.closed) == (1, 1)

    paused = FakeConnector(FakeConnection([_RAW], [RawResult(True, "boom")]))
    wf, plan = mcp_workflow(
        tmp_path / "pause", Script([call("mcp.s.make", a=1), final("ok")]), paused, rules=ALLOW_MAKE
    )
    assert wf.run(plan=plan).status == "waiting"
    assert (paused.opened, paused.closed) == (1, 1)

    def reply(messages: Any) -> str:
        if any(m.role == "assistant" for m in messages):
            raise ModelError("the model fell over")
        return call("mcp.s.make", a=1)

    failing = FakeConnector(FakeConnection([_RAW], [RawResult(False, "ok")]))
    wf, plan = mcp_workflow(tmp_path / "error", Script(reply), failing, rules=ALLOW_MAKE)
    assert wf.run(plan=plan).status == "failed"
    assert (failing.opened, failing.closed) == (1, 1)


def test_resume_uses_the_saved_facts(tmp_path, FakeConnector, FakeConnection):
    read_facts = {"facts": {"make": {"effect": "read", "risk": "low"}}}
    conn1 = FakeConnection([_RAW], [RawResult(True, "boom")])
    wf1, plan = mcp_workflow(
        tmp_path,
        Script([call("mcp.s.make", a=1), final("ok")]),
        FakeConnector(conn1),
        mcp=read_facts,
    )
    result = wf1.run(plan=plan)
    assert result.waiting[0].kind == "approval"  # a read with no rule asks
    wf1.answer(result.waiting[0].id, "approve")

    # A fresh workflow now calls the tool a high-risk change. If resume used these facts, the
    # server's error would pause as "uncertain"; it must use the saved read facts and complete.
    change_facts = {"facts": {"make": {"effect": "change", "risk": "high"}}}
    conn2 = FakeConnection([_RAW], [RawResult(True, "boom")])
    wf2, _ = mcp_workflow(tmp_path, Script([final("ok")]), FakeConnector(conn2), mcp=change_facts)
    assert wf2.resume(result.run_id).status == "completed"
    assert len(conn2.calls) == 1
