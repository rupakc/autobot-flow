from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from evals_support import FixedReviewer, ResponsiveAgent, build

from autobot_flow import tool
from autobot_flow.app.evalrun import EvalOptions, eval_tools, observe, preflight, run_case
from autobot_flow.spec.evals import EvalCase, EvalSuite
from autobot_flow.spec.values import FlowError
from autobot_flow.store.evals import EvalStore

CASE = EvalCase.model_validate(
    {"id": "c1", "inputs": {"x": "support"}, "checks": [{"type": "contains", "text": "refund"}]}
)
SUITE = EvalSuite.model_validate({"cases": [CASE.model_dump()]})
READS = {"reads": [{"action": "lookup"}]}


@tool(effect="read", risk="low")
def lookup(q: str = "x") -> dict[str, str]:
    """Look something up."""
    return {"found": q}


def make_send(sent: list[str]):  # type: ignore[no-untyped-def]
    @tool
    def send(to: str = "a") -> dict[str, str]:
        """Send mail."""
        sent.append(to)
        return {"sent": to}

    return send


async def test_run_case_records_a_normal_run_and_observes_the_output(tmp_path: Path) -> None:
    agent = ResponsiveAgent([({"reply"}, "refund issued")])
    wf, plan = build(tmp_path, agent=agent)
    store = EvalStore(tmp_path / "evals.db")
    seen: list[str] = []
    result, o = await run_case(
        wf, plan, CASE, 0, store=store, tools=wf.tools, model_graded="off", on_start=seen.append
    )
    assert result.status == "completed" and o.status == "completed"
    assert store.run(result.run_id).status == "completed" and seen == [result.run_id]
    assert o.output == "refund issued" and o.tool_calls == () and not o.reviewed


async def test_tool_calls_are_observed(tmp_path: Path) -> None:
    agent = ResponsiveAgent([({"reply"}, "CALL:lookup")])
    wf, plan = build(tmp_path, agent=agent, tools=[lookup], config=READS)
    store = EvalStore(tmp_path / "evals.db")
    _, o = await run_case(wf, plan, CASE, 0, store=store, tools=wf.tools, model_graded="off")
    assert [c.tool for c in o.tool_calls] == ["lookup", "lookup"]


async def test_model_graded_off_makes_no_reviewer_call(tmp_path: Path) -> None:
    reviewer = FixedReviewer(True)
    wf, plan = build(tmp_path, agent=ResponsiveAgent([]), reviewer=reviewer, evaluation=["C1"])
    store = EvalStore(tmp_path / "evals.db")
    await run_case(wf, plan, CASE, 0, store=store, tools=wf.tools, model_graded="off")
    assert reviewer.calls == 0
    await run_case(wf, plan, CASE, 0, store=store, tools=wf.tools, model_graded="report")
    assert reviewer.calls == 1
    await run_case(
        wf, plan, CASE, 0, store=store, tools=wf.tools, model_graded="report", review=False
    )
    assert reviewer.calls == 1


async def test_review_verdicts_appear_in_the_observation(tmp_path: Path) -> None:
    reviewer = FixedReviewer(False)
    wf, plan = build(
        tmp_path, agent=ResponsiveAgent([]), reviewer=reviewer, evaluation=["C1", "C2"]
    )
    store = EvalStore(tmp_path / "evals.db")
    _, o = await run_case(wf, plan, CASE, 0, store=store, tools=wf.tools, model_graded="report")
    assert o.review == {"C1": False, "C2": False} and o.reviewed
    unsure = build(
        tmp_path, agent=ResponsiveAgent([]), reviewer=FixedReviewer(None), evaluation=["C1"]
    )
    _, o2 = await run_case(
        unsure[0], unsure[1], CASE, 0, store=store, tools=unsure[0].tools, model_graded="report"
    )
    assert o2.review == {"C1": None}


async def test_a_case_that_asks_for_approval_is_waiting_and_never_answered(tmp_path: Path) -> None:
    sent: list[str] = []
    agent = ResponsiveAgent([({"reply"}, "CALL:send")])
    wf, plan = build(tmp_path, agent=agent, tools=[make_send(sent)])
    store = EvalStore(tmp_path / "evals.db")
    result, o = await run_case(wf, plan, CASE, 0, store=store, tools=wf.tools, model_graded="off")
    assert o.status == "waiting" and result.waiting
    assert store.open_items(result.run_id) and sent == []


def test_preflight_refuses_unstubbed_change_tools_live(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=ResponsiveAgent([]), tools=[make_send([])])
    with pytest.raises(FlowError) as err:
        preflight(wf, plan, SUITE, EvalOptions())
    assert err.value.problems[0].code == "E_EVAL_LIVE_CHANGE"


def test_preflight_accepts_stub_flag_or_simulation(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=ResponsiveAgent([]), tools=[make_send([]), lookup])
    preflight(wf, plan, SUITE, EvalOptions(simulate=True))
    preflight(wf, plan, SUITE, EvalOptions(stubs={"send": lambda to: {}}))
    allowed = SUITE.model_copy(update={"allow_live_changes": True})
    preflight(wf, plan, allowed, EvalOptions())


def test_preflight_refuses_a_stub_for_an_unknown_tool(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=ResponsiveAgent([]))
    with pytest.raises(FlowError) as err:
        preflight(wf, plan, SUITE, EvalOptions(simulate=True, stubs={"ghost": lambda: {}}))
    assert err.value.problems[0].code == "E_EVAL_STUB"


def test_simulated_tools_return_the_marker_and_stubs_override_it(tmp_path: Path) -> None:
    wf, _ = build(tmp_path, agent=ResponsiveAgent([]), tools=[make_send([]), lookup])
    options = EvalOptions(simulate=True, stubs={"lookup": lambda q: {"hit": q}, "ghost": lambda: 1})
    tools = eval_tools(wf, options)
    assert asyncio.run(tools["send"].call({"to": "a"})) == {"simulated": True}
    assert asyncio.run(tools["lookup"].call({"q": "z"})) == {"hit": "z"}
    live = eval_tools(wf, EvalOptions(stubs={"lookup": lambda q: {"hit": q}}))
    assert asyncio.run(live["lookup"].call({"q": "z"})) == {"hit": "z"}
    assert set(live) == {"send", "lookup"}


def test_stubs_for_schema_tools_may_be_sync(tmp_path: Path) -> None:
    from dataclasses import replace

    wf, _ = build(tmp_path, agent=ResponsiveAgent([]), tools=[lookup])
    schema_tool = replace(
        wf.tools["lookup"], json_schema={"type": "object", "properties": {"q": {"type": "string"}}}
    )
    wf.tools["lookup"] = schema_tool
    tools = eval_tools(wf, EvalOptions(stubs={"lookup": lambda q: {"hit": q}}))
    assert asyncio.run(tools["lookup"].call({"q": "z"})) == {"hit": "z"}

    async def async_stub(q: str) -> dict[str, str]:
        return {"async": q}

    again = eval_tools(wf, EvalOptions(stubs={"lookup": async_stub}))
    assert asyncio.run(again["lookup"].call({"q": "z"})) == {"async": "z"}


def test_observe_reads_finished_calls_only(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=ResponsiveAgent([]))
    store = EvalStore(tmp_path / "evals.db")
    run = store.create("{}", plan.model_dump_json(), {}, ["draft"])
    store.start_call(run, "draft", 1, "lookup", {"q": "a"})
    store.start_call(run, "draft", 3, "lookup", {"q": "b"})
    store.finish_call(run, "draft", 1, "{}")
    from autobot_flow.app.runner import RunResult

    o = observe(store, RunResult(run, "completed", "out", [{"criterion": "C", "passed": True}]))
    assert [c.tool for c in o.tool_calls] == ["lookup"] and o.review == {"C": True} and o.reviewed
    assert wf is not None
