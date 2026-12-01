"""Attempts to get around the gate through the toolbox. Each one must fail."""

from __future__ import annotations

import asyncio

import pytest
from fw_helpers import ALLOW, make_config

from autobot_flow import tool
from autobot_flow.actions.tools import Tool, collect
from autobot_flow.app.toolbox import GovernedToolbox
from autobot_flow.store.runs import RunStore

LOG: list[tuple[str, str]] = []


@tool(effect="change")
def add_note(order: str, text: str) -> str:
    """Add a note."""
    LOG.append((order, text))
    return "noted"


@tool(effect="change")
def set_count(n: int) -> int:
    """Set a count."""
    return n


@pytest.fixture(autouse=True)
def _clear_log() -> None:
    LOG.clear()


@pytest.fixture
def tools() -> dict[str, Tool]:
    return collect([add_note, set_count])


@pytest.fixture
def box(store: RunStore, tools: dict[str, Tool]) -> GovernedToolbox:
    return GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=tools, expose=["add_note"]
    )


@pytest.mark.parametrize(
    "name",
    [
        "Add_Note",
        "add_note ",
        " add_note",
        "add_note​",
        "../add_note",
        "add_*",
        "",
        "add_note\n",
    ],
)
async def test_lookalike_names_do_not_reach_the_tool(box: GovernedToolbox, name: str) -> None:
    assert (await box.call(name, {"order": "1", "text": "x"})).startswith("Error:")
    assert LOG == []


async def test_rules_see_the_parsed_values_that_are_recorded(store: RunStore, tools) -> None:
    rules = [{"action": "set_count", "when": {"n": 5}, "effect": "allow", "approval": "never"}]
    box = GovernedToolbox(
        store=store, config=make_config(rules=rules), tools=tools, expose=["set_count"]
    )
    assert await box.call("set_count", {"n": "5"}) == "5"  # "5" is parsed to 5, which matches
    assert store.tool_results(box.run_id)[0]["arguments"] == {"n": 5}
    assert "Approval needed" in await box.call("set_count", {"n": 6})  # no rule matches: ask


async def test_a_tool_cannot_call_back_into_the_toolbox(store: RunStore) -> None:
    @tool(effect="change")
    async def outer(x: int) -> str:
        """Outer."""
        return await box.call("inner", {"x": x})

    @tool(effect="change")
    def inner(x: int) -> str:
        """Inner."""
        return "ran"

    box = GovernedToolbox(
        store=store,
        config=make_config(rules=ALLOW),
        tools=collect([outer, inner]),
        expose=["outer", "inner"],
    )
    out = await asyncio.wait_for(box.call("outer", {"x": 1}), timeout=2)
    assert "can't call other tools" in out


async def test_a_closed_toolbox_refuses(box: GovernedToolbox) -> None:
    box.close()
    assert (await box.call("add_note", {"order": "1", "text": "x"})).startswith(
        "Error: this session is closed"
    )
    assert LOG == []


def test_specs_are_copies(box: GovernedToolbox) -> None:
    box.specs()[0].schema["properties"].clear()  # type: ignore[attr-defined]
    assert box.specs()[0].schema["properties"]


def test_public_surface_exposes_no_raw_function(box: GovernedToolbox) -> None:
    for attribute in ("tools", "function", "store", "policy", "runner", "host"):
        assert not hasattr(box, attribute)
    public = {name for name in dir(box) if not name.startswith("_")}
    assert public == {
        "run_id",
        "specs",
        "call",
        "pending",
        "answer",
        "close",
        "approvals",
        "simulated",
    }


async def test_the_suite_passes_for_the_toolbox_itself(box: GovernedToolbox) -> None:
    from fw_conformance import run_bypass_suite

    await run_bypass_suite(
        specs=box.specs(),
        call=box.call,
        exposed={"add_note"},
        unexposed="set_count",
        log=LOG,  # type: ignore[arg-type]
    )
