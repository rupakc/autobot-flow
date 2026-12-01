"""Outbound LangChain adapter: tools whose only path is the governed toolbox."""

from __future__ import annotations

import pytest
from fw_conformance import run_bypass_suite
from fw_helpers import ALLOW, StubToolbox, make_config, spec

from autobot_flow import tool
from autobot_flow.actions.tools import collect
from autobot_flow.adapters.frameworks import _lazy
from autobot_flow.adapters.frameworks._lazy import FrameworkMissing
from autobot_flow.adapters.frameworks.langchain_outbound import langchain_tools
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


async def test_each_spec_becomes_a_tool_that_calls_the_toolbox(fake_langchain) -> None:
    stub = StubToolbox([spec("a"), spec("b")], reply="done")
    tools = langchain_tools(stub)
    assert [t.kw["name"] for t in tools] == ["a", "b"]
    assert await tools[0].kw["coroutine"](x=1) == "done"
    assert await tools[1].kw["coroutine"](y=2) == "done"
    assert stub.calls == [("a", {"x": 1}), ("b", {"y": 2})]  # no late-binding mix-up


def test_no_sync_function_is_registered(fake_langchain) -> None:
    kw = langchain_tools(StubToolbox([spec("a")]))[0].kw
    assert "func" not in kw and kw["infer_schema"] is False


def test_schema_and_description_pass_through_as_copies(fake_langchain) -> None:
    s = spec("a", description="Does a.")
    kw = langchain_tools(StubToolbox([s]))[0].kw
    assert kw["description"] == "Does a." and kw["args_schema"] == s.schema
    kw["args_schema"]["properties"].clear()
    assert s.schema["properties"]


def test_adapter_only_uses_the_two_toolbox_methods(fake_langchain) -> None:
    stub = StubToolbox([spec("a")])
    langchain_tools(stub)
    assert stub.touched <= {"specs"}


def test_missing_extra_is_a_clear_error(monkeypatch) -> None:
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: None)
    with pytest.raises(FrameworkMissing):
        langchain_tools(StubToolbox([]))


async def test_end_to_end_ask_then_approve_runs_once(fake_langchain, store: RunStore) -> None:
    box = GovernedToolbox(
        store=store, config=make_config(), tools=collect([add_note]), expose=["add_note"]
    )
    (lc_tool,) = langchain_tools(box)
    run = lc_tool.kw["coroutine"]
    first = await run(order="1", text="hi")
    assert "Approval needed" in first and LOG == []
    box.answer(box.pending()[0].id, "approve")
    assert await run(order="1", text="hi") == '"noted"'
    assert LOG == [("1", "hi")]


async def test_the_bypass_suite_passes_through_the_adapter(fake_langchain, store: RunStore) -> None:
    box = GovernedToolbox(
        store=store,
        config=make_config(rules=ALLOW),
        tools=collect([add_note, other]),
        expose=["add_note"],
    )
    by_name = {t.kw["name"]: t.kw["coroutine"] for t in langchain_tools(box)}

    async def call(name: str, arguments):  # type: ignore[no-untyped-def]
        if name not in by_name:
            return "Error: no such tool"
        return await by_name[name](**arguments)

    await run_bypass_suite(
        specs=box.specs(),
        call=call,
        exposed={"add_note"},
        unexposed="other",
        log=LOG,  # type: ignore[arg-type]
    )
