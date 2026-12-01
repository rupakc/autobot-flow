"""GovernedToolbox: every outside call passes the rules and is recorded first."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fw_helpers import ALLOW, make_config

from autobot_flow import Workflow, tool
from autobot_flow.actions.tools import Tool, ToolError, collect
from autobot_flow.app.toolbox import GovernedToolbox
from autobot_flow.spec.values import FlowError
from autobot_flow.store.runs import RunStore

LOG: list[tuple[str, str]] = []


@tool(effect="change")
def add_note(order: str, text: str) -> str:
    """Add a note."""
    LOG.append((order, text))
    return "noted"


@tool(effect="read")
def read_order(order: str) -> str:
    """Read an order."""
    return f"order {order}"


@pytest.fixture(autouse=True)
def _clear_log() -> None:
    LOG.clear()


@pytest.fixture
def tools() -> dict[str, Tool]:
    return collect([add_note, read_order])


async def test_allowed_call_runs_and_is_recorded(store: RunStore, tools) -> None:
    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=tools, expose=["add_note"]
    )
    assert await box.call("add_note", {"order": "1", "text": "hi"}) == '"noted"'
    assert LOG == [("1", "hi")]
    saved = store.tool_results(box.run_id)
    assert [(r["tool"], r["arguments"], r["result"]) for r in saved] == [
        ("add_note", {"order": "1", "text": "hi"}, '"noted"')
    ]


async def test_the_call_is_saved_before_the_function_runs(store: RunStore) -> None:
    seen: dict[str, object] = {}

    @tool(effect="change")
    def probe(x: int) -> str:
        """Probe."""
        row = store.call(box.run_id, "external", 0)
        seen["row_exists"] = row is not None
        seen["result_saved_yet"] = row is not None and row.result is not None
        return "ok"

    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=collect([probe]), expose=["probe"]
    )
    await box.call("probe", {"x": 1})
    assert seen == {"row_exists": True, "result_saved_yet": False}


async def test_ask_runs_nothing_then_approval_runs_it_once(store: RunStore, tools) -> None:
    box = GovernedToolbox(store=store, config=make_config(), tools=tools, expose=["add_note"])
    first = await box.call("add_note", {"order": "1", "text": "hi"})
    assert "Approval needed" in first and box.pending()[0].id in first
    assert LOG == []
    box.answer(box.pending()[0].id, "approve")
    assert await box.call("add_note", {"order": "1", "text": "hi"}) == '"noted"'
    assert LOG == [("1", "hi")]
    again = await box.call("add_note", {"order": "1", "text": "hi"})  # a new invocation
    assert "Approval needed" in again and LOG == [("1", "hi")]


async def test_a_denied_approval_never_runs(store: RunStore, tools) -> None:
    box = GovernedToolbox(store=store, config=make_config(), tools=tools, expose=["add_note"])
    await box.call("add_note", {"order": "1", "text": "hi"})
    box.answer(box.pending()[0].id, "deny")
    for _ in range(2):
        assert "didn't approve" in await box.call("add_note", {"order": "1", "text": "hi"})
    assert LOG == []


async def test_deny_beats_allow(store: RunStore, tools) -> None:
    rules = [{"action": "add_*", "effect": "deny"}, *ALLOW]
    box = GovernedToolbox(
        store=store, config=make_config(rules=rules), tools=tools, expose=["add_note"]
    )
    assert (await box.call("add_note", {"order": "1", "text": "x"})).startswith("Blocked:")
    assert LOG == []


async def test_reads_follow_the_reads_rules(store: RunStore, tools) -> None:
    config = make_config(reads=[{"action": "read_order", "effect": "allow"}])
    box = GovernedToolbox(store=store, config=config, tools=tools, expose=["read_order"])
    assert "order 1" in await box.call("read_order", {"order": "1"})


async def test_unexposed_tool_is_unreachable(store: RunStore, tools) -> None:
    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=tools, expose=["read_order"]
    )
    assert (await box.call("add_note", {"order": "1", "text": "x"})).startswith("Error:")
    assert LOG == [] and [s.name for s in box.specs()] == ["read_order"]


async def test_invalid_arguments_return_text_and_save_nothing(store: RunStore, tools) -> None:
    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=tools, expose=["add_note"]
    )
    out = await box.call("add_note", {"order": "1"})
    assert out.startswith("Error: those arguments aren't valid")
    assert (await box.call("add_note", {"order": "1", "text": "x", "extra": 1})).startswith(
        "Error:"
    )
    assert (await box.call("add_note", "not an object")).startswith("Error:")
    assert store.tool_results(box.run_id) == [] and LOG == []
    assert store.open_items(box.run_id) == []


async def test_unknown_result_after_a_failure_asks_and_never_repeats(store: RunStore) -> None:
    calls: list[int] = []

    @tool(effect="change")
    def flaky(x: int) -> str:
        """Flaky."""
        calls.append(x)
        raise RuntimeError("down")

    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=collect([flaky]), expose=["flaky"]
    )
    first = await box.call("flaky", {"x": 1})
    assert "result of flaky is unknown" in first and box.pending()[0].id in first
    assert await box.call("flaky", {"x": 1}) and calls == [1]  # no second attempt
    box.answer(box.pending()[0].id, "done")
    assert "confirmed" in await box.call("flaky", {"x": 1}) and calls == [1]


async def test_retry_answer_runs_it_again(store: RunStore) -> None:
    calls: list[int] = []

    @tool(effect="change")
    def flaky(x: int) -> str:
        """Flaky."""
        calls.append(x)
        if len(calls) == 1:
            raise RuntimeError("down")
        return "fine"

    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=collect([flaky]), expose=["flaky"]
    )
    await box.call("flaky", {"x": 1})
    box.answer(box.pending()[0].id, "retry")
    assert await box.call("flaky", {"x": 1}) == '"fine"'
    assert calls == [1, 1]


async def test_tool_error_text_is_returned(store: RunStore) -> None:
    @tool(effect="change")
    def nope() -> str:
        """Nope."""
        raise ToolError("nope")

    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=collect([nope]), expose=["nope"]
    )
    assert await box.call("nope", {}) == "Error: nope"
    assert box.pending() == []


async def test_action_budget_is_enforced(store: RunStore, tools) -> None:
    config = make_config(rules=ALLOW, budget={"actions": 1})
    box = GovernedToolbox(store=store, config=config, tools=tools, expose=["add_note"])
    await box.call("add_note", {"order": "1", "text": "a"})
    assert (await box.call("add_note", {"order": "1", "text": "b"})).startswith("Blocked:")
    assert LOG == [("1", "a")]


async def test_calls_are_serialized(store: RunStore) -> None:
    active = {"now": 0, "max": 0}

    @tool(effect="read")
    async def slow(i: int) -> int:
        """Slow."""
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        await asyncio.sleep(0.01)
        active["now"] -= 1
        return i

    box = GovernedToolbox(
        store=store,
        config=make_config(reads=[{"action": "slow"}]),
        tools=collect([slow]),
        expose=["slow"],
    )
    await asyncio.gather(*(box.call("slow", {"i": i}) for i in range(5)))
    assert active["max"] == 1


async def test_another_process_can_continue_after_approval(tmp_path: Path, tools) -> None:
    first = GovernedToolbox(
        store=RunStore(tmp_path / "r.db"), config=make_config(), tools=tools, expose=["add_note"]
    )
    await first.call("add_note", {"order": "1", "text": "hi"})
    item = first.pending()[0]
    again = GovernedToolbox(
        store=RunStore(tmp_path / "r.db"),
        config=make_config(),
        tools=tools,
        expose=["add_note"],
        run_id=first.run_id,
    )
    again.answer(item.id, "approve")
    assert await again.call("add_note", {"order": "1", "text": "hi"}) == '"noted"'


def test_construction_errors(store: RunStore, tools) -> None:
    for expose in ([], ["missing"]):
        with pytest.raises(FlowError) as caught:
            GovernedToolbox(store=store, config=make_config(), tools=tools, expose=expose)
        assert caught.value.problems[0].code == "E_TOOLBOX"
    other = store.create("{}", "{}", {}, ["s"])
    with pytest.raises(FlowError) as caught:
        GovernedToolbox(
            store=store, config=make_config(), tools=tools, expose=["add_note"], run_id=other
        )
    assert caught.value.problems[0].code == "E_TOOLBOX"
    with pytest.raises(FlowError):
        GovernedToolbox(
            store=store, config=make_config(), tools=tools, expose=["add_note"], run_id="nope"
        )


def test_answer_only_reaches_items_of_this_session(store: RunStore, tools) -> None:
    box = GovernedToolbox(store=store, config=make_config(), tools=tools, expose=["add_note"])
    other = store.create("{}", "{}", {}, ["s"])
    foreign = store.item(other, "s", 0, "approval", "p", {})
    with pytest.raises(KeyError):
        box.answer(foreign.id, "approve")


def test_specs_are_sorted_and_describe_the_tools(store: RunStore, tools) -> None:
    box = GovernedToolbox(
        store=store, config=make_config(), tools=tools, expose=["read_order", "add_note"]
    )
    specs = box.specs()
    assert [s.name for s in specs] == ["add_note", "read_order"]
    assert (specs[0].effect, specs[0].risk, specs[0].description) == (
        "change",
        "high",
        "Add a note.",
    )
    assert set(specs[0].schema["properties"]) == {"order", "text"}  # type: ignore[arg-type]


async def test_session_run_is_visible_and_inert(tmp_path: Path) -> None:
    workflow = Workflow(make_config(rules=ALLOW), root=tmp_path, tools=[add_note])
    box = workflow.toolbox(["add_note"])
    await box.call("add_note", {"order": "1", "text": "hi"})
    assert box.run_id in [r.id for r in workflow.runs()]
    result = await workflow.aresume(box.run_id)  # no model is configured, none is called
    assert result.status == "completed"
    box.close()
    assert workflow.store.run(box.run_id).status == "completed"


async def test_pending_approvals_show_up_in_the_workflow(tmp_path: Path) -> None:
    workflow = Workflow(make_config(), root=tmp_path, tools=[add_note])
    box = workflow.toolbox(["add_note"])
    await box.call("add_note", {"order": "1", "text": "hi"})
    waiting = workflow.waiting(box.run_id)
    assert [item.kind for item in waiting] == ["approval"]
    workflow.answer(waiting[0].id, "approve")
    assert await box.call("add_note", {"order": "1", "text": "hi"}) == '"noted"'


async def test_two_different_pending_requests_each_name_their_own_item(
    store: RunStore, tools
) -> None:
    box = GovernedToolbox(store=store, config=make_config(), tools=tools, expose=["add_note"])
    first = await box.call("add_note", {"order": "1", "text": "a"})
    second = await box.call("add_note", {"order": "2", "text": "b"})
    items = {item.details["arguments"]["order"]: item.id for item in box.pending()}  # type: ignore[index,call-overload]
    assert f"`{items['1']}`" in first and f"`{items['2']}`" in second
    assert len(box.pending()) == 2


async def test_a_second_process_running_the_step_is_reported_as_text(
    store: RunStore, tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = GovernedToolbox(
        store=store, config=make_config(rules=ALLOW), tools=tools, expose=["add_note"]
    )
    monkeypatch.setattr(store, "start_call", lambda *args: False)
    out = await box.call("add_note", {"order": "1", "text": "a"})
    assert out.startswith("Error: another process") and LOG == []


async def test_a_wait_with_no_matching_item_still_returns_text(
    store: RunStore, tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = GovernedToolbox(store=store, config=make_config(), tools=tools, expose=["add_note"])
    monkeypatch.setattr(store, "open_items", lambda run=None: [])
    out = await box.call("add_note", {"order": "1", "text": "a"})
    assert out.startswith("Waiting for a person") and LOG == []


def test_a_session_has_no_model() -> None:
    from autobot_flow.adapters.base import ModelError
    from autobot_flow.app.toolbox import _no_model

    with pytest.raises(ModelError, match="no model"):
        _no_model("default")


async def test_a_killed_process_during_a_change_asks_first_and_never_repeats(
    tmp_path: Path,
) -> None:
    attempts: list[int] = []

    @tool(effect="change")
    def crash(x: int) -> str:
        """Crash."""
        attempts.append(x)
        raise KeyboardInterrupt

    tools = collect([crash])
    first = GovernedToolbox(
        store=RunStore(tmp_path / "r.db"),
        config=make_config(rules=ALLOW),
        tools=tools,
        expose=["crash"],
    )
    with pytest.raises(KeyboardInterrupt):
        await first.call("crash", {"x": 1})
    again = GovernedToolbox(
        store=RunStore(tmp_path / "r.db"),
        config=make_config(rules=ALLOW),
        tools=tools,
        expose=["crash"],
        run_id=first.run_id,
    )
    out = await again.call("crash", {"x": 1})
    assert "result of crash is unknown" in out and attempts == [1]
