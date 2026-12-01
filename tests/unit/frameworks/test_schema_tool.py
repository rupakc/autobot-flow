"""Tools defined by a JSON Schema and an async function."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from flow_helpers import Script, call, final, make_plan

from autobot_flow import Workflow
from autobot_flow.actions.schema_tool import MAX_SCHEMA_BYTES, SchemaTool, schema_tool
from autobot_flow.actions.tools import ArgumentError, collect, tool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.values import FlowError

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"q": {"type": "string"}, "n": {"type": "integer", "minimum": 1}},
    "required": ["q"],
}


def make(function: Any = None, **options: Any) -> SchemaTool:
    async def default(**_: object) -> object:
        return {"ok": True}

    return schema_tool(
        name="search", description="Search.", schema=SCHEMA, function=function or default, **options
    )


def test_defaults_are_a_high_risk_change() -> None:
    t = make()
    assert (t.effect, t.risk) == ("change", "high")
    assert (t.name, t.description) == ("search", "Search.")


async def test_valid_arguments_reach_the_function_and_the_result_is_json() -> None:
    seen: list[dict[str, object]] = []

    async def function(**kwargs: object) -> object:
        seen.append(kwargs)
        return {"ok": [1, 2]}

    t = make(function)
    parsed = t.parse({"q": "x", "n": 2})
    assert parsed == {"q": "x", "n": 2}
    assert await t.call(parsed) == {"ok": [1, 2]}
    assert seen == [{"q": "x", "n": 2}]


@pytest.mark.parametrize(
    "bad", [{"n": 0}, {"q": "x", "n": 0}, {"q": "x", "extra": 1}, {"q": 5}, "text", ["q"], None]
)
def test_invalid_arguments_raise_an_argument_error(bad: object) -> None:
    with pytest.raises(ArgumentError):
        make().parse(bad)  # type: ignore[arg-type]


def test_schema_is_closed_copied_and_the_input_is_not_changed() -> None:
    t = make()
    assert t.schema["additionalProperties"] is False
    assert t.schema["properties"] == SCHEMA["properties"]
    assert "additionalProperties" not in SCHEMA
    t.schema["properties"]["q"] = {}  # type: ignore[index,call-overload]
    assert t.schema["properties"]["q"] == {"type": "string"}  # type: ignore[index,call-overload]


def test_changing_the_input_schema_later_does_not_change_the_tool() -> None:
    source: dict[str, Any] = {"type": "object", "properties": {"a": {"type": "string"}}}

    async def f(**_: object) -> None: ...

    t = schema_tool(name="t", description="d", schema=source, function=f)
    source["properties"]["a"] = {"type": "integer"}
    assert t.parse({"a": "x"}) == {"a": "x"}


def test_effect_and_risk_come_only_from_the_caller() -> None:
    t = make(effect="read", risk="low")
    assert (t.effect, t.risk) == ("read", "low")


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "array"},
        {"properties": {}},
        {"type": "object", "properties": {"a": {"type": "nope"}}},
        {"type": "object", "properties": {"a": {"$ref": "https://example.test/s.json"}}},
        {"type": "object", "properties": {"a": {"$ref": "other.json#/x"}}},
        {
            "type": "object",
            "properties": {"a": {"type": "string", "description": "x" * MAX_SCHEMA_BYTES}},
        },
    ],
)
def test_bad_schemas_are_rejected(schema: dict[str, Any]) -> None:
    async def f(**_: object) -> None: ...

    with pytest.raises(FlowError) as caught:
        schema_tool(name="t", description="d", schema=schema, function=f)
    assert caught.value.problems[0].code == "E_TOOL"


def test_local_refs_are_allowed() -> None:
    async def f(**_: object) -> None: ...

    schema = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/s"}},
        "$defs": {"s": {"type": "string"}},
    }
    t = schema_tool(name="t", description="d", schema=schema, function=f)
    assert t.parse({"a": "x"}) == {"a": "x"}


@pytest.mark.parametrize("name", ["", "has space", "../x", "a" * 65, "1abc"])
def test_bad_names_are_rejected(name: str) -> None:
    async def f(**_: object) -> None: ...

    with pytest.raises(FlowError) as caught:
        schema_tool(name=name, description="d", schema=SCHEMA, function=f)
    assert caught.value.problems[0].code == "E_TOOL"


async def test_a_result_that_is_not_json_raises() -> None:
    async def function(**_: object) -> object:
        return object()

    with pytest.raises(Exception, match="serialize"):
        await make(function).call({"q": "x"})


def test_collect_accepts_tool_instances_and_decorated_functions() -> None:
    @tool(effect="read")
    def plain(x: int) -> int:
        """Plain."""
        return x

    found = collect([plain, make()])
    assert set(found) == {"plain", "search"}


def test_collect_rejects_duplicates_and_plain_functions() -> None:
    with pytest.raises(FlowError):
        collect([make(), make()])
    with pytest.raises(TypeError):
        collect([lambda: None])


async def test_simulation_never_reaches_the_foreign_function(tmp_path: Path) -> None:
    calls: list[object] = []

    async def function(**kwargs: object) -> object:
        calls.append(kwargs)
        return "real"

    config = WorkflowConfig.model_validate({"goal": "Test"})
    workflow = Workflow(config, root=tmp_path, tools=[make(function)])
    report = await workflow.asimulate(make_plan(config, ["search"]))
    assert calls == []
    assert "one: search" in report.tools
    assert report.status == "completed"


async def test_a_workflow_runs_a_schema_tool_behind_the_gate(tmp_path: Path) -> None:
    calls: list[object] = []

    async def function(**kwargs: object) -> object:
        calls.append(kwargs)
        return "real"

    config = WorkflowConfig.model_validate({"goal": "Test"})
    model = Script([call("search", q="x"), final("ok")])
    workflow = Workflow(config, root=tmp_path, tools=[make(function)], models={"default": model})
    waiting = await workflow.arun(plan=make_plan(config, ["search"]))
    assert (waiting.status, calls) == ("waiting", [])  # no rule: ask first
    workflow.answer(waiting.waiting[0].id, "approve")
    assert (await workflow.aresume(waiting.run_id)).status == "completed"
    assert calls == [{"q": "x"}]


def test_a_schema_that_is_not_json_is_rejected() -> None:
    async def f(**_: object) -> None: ...

    with pytest.raises(FlowError) as caught:
        schema_tool(
            name="t",
            description="d",
            schema={"type": "object", "properties": {"a": object()}},  # type: ignore[dict-item]
            function=f,
        )
    assert caught.value.problems[0].code == "E_TOOL"
