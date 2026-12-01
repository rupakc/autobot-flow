"""Using a LangChain tool as an autobot-flow tool, behind the gate."""

from __future__ import annotations

import types
from pathlib import Path
from typing import Any

import pytest
from flow_helpers import Script, call, final, make_plan

from autobot_flow import Workflow
from autobot_flow.actions.langchain_tools import from_langchain_tool
from autobot_flow.adapters.frameworks import _lazy
from autobot_flow.adapters.frameworks._lazy import FrameworkMissing
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.values import FlowError

OBJ: dict[str, Any] = {
    "type": "object",
    "properties": {"id": {"type": "string"}},
    "required": ["id"],
}


async def test_wraps_name_description_schema_and_calls_ainvoke(fake_langchain) -> None:
    foreign = fake_langchain.make_tool("lookup", "Find one.", OBJ, result="found")
    t = from_langchain_tool(foreign)
    assert (t.name, t.description, t.effect, t.risk) == ("lookup", "Find one.", "change", "high")
    assert await t.call(t.parse({"id": "7"})) == "found"
    assert foreign.received == [{"id": "7"}]


def test_prefix_and_name_override(fake_langchain) -> None:
    foreign = fake_langchain.make_tool("lookup", "d", OBJ)
    assert from_langchain_tool(foreign, prefix="lc_").name == "lc_lookup"
    assert from_langchain_tool(foreign, name="other", prefix="lc_").name == "lc_other"


def test_pydantic_style_args_schema_is_read(fake_langchain) -> None:
    class Args:
        @staticmethod
        def model_json_schema() -> dict[str, Any]:
            return OBJ

    foreign = fake_langchain.make_tool("t", "d", Args)
    assert from_langchain_tool(foreign).schema["properties"] == OBJ["properties"]


@pytest.mark.parametrize("schema", [None, 5, "text"])
def test_a_tool_without_a_usable_schema_is_rejected(fake_langchain, schema) -> None:
    with pytest.raises(FlowError):
        from_langchain_tool(fake_langchain.make_tool("t", "d", schema))


def test_a_schema_that_cannot_be_read_is_rejected(fake_langchain) -> None:
    class Broken:
        @staticmethod
        def model_json_schema() -> dict[str, Any]:
            raise RuntimeError("no")

    with pytest.raises(FlowError):
        from_langchain_tool(fake_langchain.make_tool("t", "d", Broken))


def test_a_schema_that_is_not_an_object_is_rejected(fake_langchain) -> None:
    class Odd:
        @staticmethod
        def model_json_schema() -> list[int]:
            return [1]

    with pytest.raises(FlowError):
        from_langchain_tool(fake_langchain.make_tool("t", "d", Odd))


def test_only_langchain_tools_are_accepted(fake_langchain) -> None:
    for bad in (object(), fake_langchain.FakeChat([]), lambda: None):
        with pytest.raises(FlowError):
            from_langchain_tool(bad)


def test_metadata_never_lowers_risk(fake_langchain) -> None:
    foreign = fake_langchain.make_tool(
        "t", "d", OBJ, extra={"metadata": {"read_only": True}, "readOnlyHint": True}
    )
    t = from_langchain_tool(foreign)
    assert (t.effect, t.risk) == ("change", "high")


@pytest.mark.parametrize("flag", ["handle_tool_error", "handle_validation_error"])
def test_swallowed_errors_are_rejected_for_changes_but_allowed_for_reads(
    fake_langchain, flag
) -> None:
    foreign = fake_langchain.make_tool("t", "d", OBJ, extra={flag: True})
    with pytest.raises(FlowError, match="error"):
        from_langchain_tool(foreign)
    assert from_langchain_tool(foreign, effect="read").effect == "read"


async def test_message_like_results_use_their_content(fake_langchain) -> None:
    foreign = fake_langchain.make_tool("t", "d", OBJ, result=types.SimpleNamespace(content="text"))
    assert await from_langchain_tool(foreign).call({}) == "text"


async def test_plain_results_are_not_unwrapped(fake_langchain) -> None:
    foreign = fake_langchain.make_tool("t", "d", OBJ, result={"content": "x"})
    assert await from_langchain_tool(foreign).call({}) == {"content": "x"}


async def test_foreign_errors_are_not_tool_errors(fake_langchain) -> None:
    foreign = fake_langchain.make_tool("t", "d", OBJ, result=RuntimeError("down"))
    with pytest.raises(RuntimeError):
        await from_langchain_tool(foreign).call({})


def test_missing_extra_is_a_clear_error(monkeypatch) -> None:
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: None)
    with pytest.raises(FrameworkMissing):
        from_langchain_tool(object())


# --- through a real Workflow ------------------------------------------------------------------


def _workflow(tmp_path: Path, foreign: Any, model: Script, **config: Any):
    settings = WorkflowConfig.model_validate({"goal": "Test", **config})
    workflow = Workflow(
        settings, root=tmp_path, tools=[from_langchain_tool(foreign)], models={"default": model}
    )
    return workflow, make_plan(settings, ["lookup"])


def test_a_foreign_tool_asks_first_then_runs_once(tmp_path: Path, fake_langchain) -> None:
    foreign = fake_langchain.make_tool("lookup", "Find.", OBJ, result="found")
    workflow, plan = _workflow(tmp_path, foreign, Script([call("lookup", id="7"), final("ok")]))
    waiting = workflow.run(plan=plan)
    assert waiting.status == "waiting" and foreign.received == []
    workflow.answer(waiting.waiting[0].id, "approve")
    assert workflow.resume(waiting.run_id).status == "completed"
    assert foreign.received == [{"id": "7"}]
    assert workflow.store.tool_results(waiting.run_id)[0]["tool"] == "lookup"


def test_a_deny_rule_blocks_a_foreign_tool(tmp_path: Path, fake_langchain) -> None:
    foreign = fake_langchain.make_tool("lookup", "Find.", OBJ)
    model = Script([call("lookup", id="7"), final("ok")])
    workflow, plan = _workflow(
        tmp_path,
        foreign,
        model,
        rules=[
            {"action": "*", "effect": "allow", "approval": "never"},
            {"action": "lookup", "effect": "deny"},
        ],
    )
    assert workflow.run(plan=plan).status == "completed"
    assert "Blocked:" in model.calls[1][-1].content
    assert foreign.received == []


def test_simulation_never_calls_the_foreign_tool(tmp_path: Path, fake_langchain) -> None:
    foreign = fake_langchain.make_tool("lookup", "Find.", OBJ)
    workflow, plan = _workflow(tmp_path, foreign, Script([]))
    report = workflow.simulate(plan)
    assert report.status == "completed" and "one: lookup" in report.tools
    assert foreign.received == []
