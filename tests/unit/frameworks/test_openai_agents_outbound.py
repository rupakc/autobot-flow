"""Outbound OpenAI Agents SDK adapter."""

from __future__ import annotations

import types

import pytest
from fw_conformance import run_bypass_suite
from fw_helpers import ALLOW, StubToolbox, make_config, spec

from autobot_flow import tool
from autobot_flow.actions.tools import collect
from autobot_flow.adapters.frameworks import _lazy
from autobot_flow.adapters.frameworks._lazy import FrameworkMissing
from autobot_flow.adapters.frameworks.openai_agents_outbound import function_tools
from autobot_flow.app.toolbox import GovernedToolbox
from autobot_flow.store.runs import RunStore

LOG: list[tuple[str, str]] = []


@tool(effect="change")
def add_note(order: str, text: str) -> str:
    """Add a note."""
    LOG.append((order, text))
    return "noted"


@tool(effect="change")
def other(order: str, text: str) -> str:
    """Other."""
    return "other"


@pytest.fixture(autouse=True)
def _clear_log() -> None:
    LOG.clear()


async def test_handler_parses_json_and_calls_the_toolbox(fake_agents) -> None:
    stub = StubToolbox([spec("a")], reply="ok")
    (tool_,) = function_tools(stub)
    assert await tool_.on_invoke_tool(object(), '{"x": 1}') == "ok"
    assert stub.calls == [("a", {"x": 1})]


@pytest.mark.parametrize("text", ["", "not json", "[1]", '"s"', "5", "null"])
async def test_bad_json_never_reaches_the_toolbox(fake_agents, text) -> None:
    stub = StubToolbox([spec("a")])
    (tool_,) = function_tools(stub)
    assert (await tool_.on_invoke_tool(object(), text)).startswith("Error:")
    assert stub.calls == []


async def test_a_non_text_argument_is_refused(fake_agents) -> None:
    stub = StubToolbox([spec("a")])
    (tool_,) = function_tools(stub)
    assert (await tool_.on_invoke_tool(object(), None)).startswith("Error:")
    assert stub.calls == []


def test_schema_is_a_copy_and_not_strict(fake_agents) -> None:
    s = spec("a")
    (tool_,) = function_tools(StubToolbox([s]))
    assert tool_.params_json_schema == s.schema and tool_.strict_json_schema is False
    tool_.params_json_schema["properties"].clear()
    assert s.schema["properties"]


async def test_context_cannot_grant_anything(fake_agents) -> None:
    stub = StubToolbox([spec("a")], reply="ok")
    (tool_,) = function_tools(stub)
    ctx = types.SimpleNamespace(approved=True, read_only=True, user="admin")
    await tool_.on_invoke_tool(ctx, "{}")
    assert stub.calls == [("a", {})]  # the toolbox got only the name and the arguments


async def test_two_tools_keep_their_own_names(fake_agents) -> None:
    stub = StubToolbox([spec("a"), spec("b")])
    first, second = function_tools(stub)
    await first.on_invoke_tool(object(), "{}")
    await second.on_invoke_tool(object(), "{}")
    assert [name for name, _ in stub.calls] == ["a", "b"]


def test_missing_extra_is_a_clear_error(monkeypatch) -> None:
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: None)
    with pytest.raises(FrameworkMissing):
        function_tools(StubToolbox([]))


async def test_end_to_end_ask_then_approve_runs_once(fake_agents, store: RunStore) -> None:
    box = GovernedToolbox(
        store=store, config=make_config(), tools=collect([add_note]), expose=["add_note"]
    )
    (fn,) = function_tools(box)
    args = '{"order": "1", "text": "hi"}'
    assert "Approval needed" in await fn.on_invoke_tool(object(), args) and LOG == []
    box.answer(box.pending()[0].id, "approve")
    assert await fn.on_invoke_tool(object(), args) == '"noted"'
    assert LOG == [("1", "hi")]


async def test_the_bypass_suite_passes_through_the_adapter(fake_agents, store: RunStore) -> None:
    import json

    box = GovernedToolbox(
        store=store,
        config=make_config(rules=ALLOW),
        tools=collect([add_note, other]),
        expose=["add_note"],
    )
    by_name = {t.name: t.on_invoke_tool for t in function_tools(box)}

    async def call(name: str, arguments):  # type: ignore[no-untyped-def]
        if name not in by_name:
            return "Error: no such tool"
        return await by_name[name](object(), json.dumps(arguments))

    await run_bypass_suite(
        specs=box.specs(),
        call=call,
        exposed={"add_note"},
        unexposed="other",
        log=LOG,  # type: ignore[arg-type]
    )
