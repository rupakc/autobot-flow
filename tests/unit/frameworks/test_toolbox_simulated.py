"""The simulated toolbox applies the real rules but never runs a function."""

from __future__ import annotations

import pytest
from fw_helpers import ALLOW, make_config

from autobot_flow import tool
from autobot_flow.actions.schema_tool import schema_tool
from autobot_flow.actions.tools import Tool, collect
from autobot_flow.app.toolbox import GovernedToolbox

LOG: list[tuple[str, str]] = []


@tool(effect="change")
def add_note(order: str, text: str) -> str:
    """Add a note."""
    LOG.append((order, text))
    return "noted"


@pytest.fixture(autouse=True)
def _clear_log() -> None:
    LOG.clear()


@pytest.fixture
def tools() -> dict[str, Tool]:
    return collect([add_note])


async def test_simulated_toolbox_never_runs_the_function_and_applies_the_rules(tools) -> None:
    box = GovernedToolbox.simulated(make_config(), tools, ["add_note"])
    out = await box.call("add_note", {"order": "1", "text": "hi"})
    assert "Approval needed" in out and LOG == []
    assert box.approvals == []
    box.close()


async def test_auto_approve_reports_what_would_have_run(tools) -> None:
    box = GovernedToolbox.simulated(make_config(), tools, ["add_note"], auto_approve=True)
    assert await box.call("add_note", {"order": "1", "text": "hi"}) == '{"simulated": true}'
    assert box.approvals == ["add_note"] and LOG == []
    box.close()


async def test_deny_rules_still_apply_in_simulation(tools) -> None:
    config = make_config(rules=[{"action": "add_note", "effect": "deny"}])
    box = GovernedToolbox.simulated(config, tools, ["add_note"], auto_approve=True)
    assert (await box.call("add_note", {"order": "1", "text": "hi"})).startswith("Blocked:")
    assert box.approvals == []
    box.close()


async def test_allowed_calls_run_the_fake_not_the_function(tools) -> None:
    box = GovernedToolbox.simulated(make_config(rules=ALLOW), tools, ["add_note"])
    assert await box.call("add_note", {"order": "1", "text": "hi"}) == '{"simulated": true}'
    assert LOG == []
    box.close()


async def test_close_removes_the_temporary_database(tools) -> None:
    box = GovernedToolbox.simulated(make_config(rules=ALLOW), tools, ["add_note"])
    folder = box._folder
    assert folder is not None and folder.exists()
    box.close()
    assert not folder.exists()


async def test_a_real_toolbox_has_no_folder_and_no_auto_approval(tools, store) -> None:
    box = GovernedToolbox(store=store, config=make_config(), tools=tools, expose=["add_note"])
    assert box._folder is None and box.approvals == []
    await box.call("add_note", {"order": "1", "text": "hi"})
    assert box.approvals == [] and LOG == []  # nothing approves by itself


async def test_a_simulated_schema_tool_never_reaches_the_foreign_object() -> None:
    reached: list[object] = []

    async def foreign(**kwargs: object) -> object:
        reached.append(kwargs)
        return "real"

    foreign_tool = schema_tool(
        name="lookup",
        description="Look up.",
        schema={"type": "object", "properties": {"id": {"type": "string"}}},
        function=foreign,
    )
    box = GovernedToolbox.simulated(
        make_config(), collect([foreign_tool]), ["lookup"], auto_approve=True
    )
    assert await box.call("lookup", {"id": "7"}) == '{"simulated": true}'
    assert reached == []
    box.close()


async def test_auto_approve_does_nothing_when_the_item_cannot_be_found(
    tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    from autobot_flow.store.runs import Item

    box = GovernedToolbox.simulated(make_config(), tools, ["add_note"], auto_approve=True)
    unrelated = Item("zzzzzzzz", box.run_id, "external", "approval", "p", {}, None)
    monkeypatch.setattr(box._store, "open_items", lambda run=None: [unrelated])
    out = await box.call("add_note", {"order": "1", "text": "hi"})
    assert out.startswith("Waiting for a person")
    assert box.approvals == [] and LOG == []
    box.close()
