from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from climb_support import make_suite
from evals_support import ResponsiveAgent, ScriptedProposer, build

from autobot_flow.adapters.base import Completion, Message
from autobot_flow.app import hillclimb
from autobot_flow.app.evalrun import EvalOptions
from autobot_flow.app.hillclimb import climb, replay
from autobot_flow.evals.tunables import apply_value
from autobot_flow.spec.evals import AgentInstructions
from autobot_flow.spec.values import FlowError
from autobot_flow.store.evals import EvalStore


class Crash(BaseException):
    """A process dying: nothing in the code catches it."""


class CrashingAgent(ResponsiveAgent):
    """Raises Crash on one numbered call (counting from 1), once."""

    def __init__(self, crash_on: int) -> None:
        super().__init__([({"cite"}, "refund issued")])
        self.crash_on = crash_on

    async def complete(
        self, messages: Sequence[Message], *, json_output: bool = False, timeout: float = 300
    ) -> Completion:
        if self.calls + 1 == self.crash_on:
            self.calls += 1
            raise Crash
        return await super().complete(messages, json_output=json_output, timeout=timeout)


def agent() -> ResponsiveAgent:
    return ResponsiveAgent([({"cite"}, "refund issued")])


def setup(tmp_path: Path, model: Any = None, **climb_settings: Any):  # type: ignore[no-untyped-def]
    wf, plan = build(tmp_path, agent=model or agent())
    suite = make_suite(**{"max_iterations": 2, "patience": 5, **climb_settings})
    options = EvalOptions(simulate=True, store_path=tmp_path / "keep" / "evals.db")
    return wf, plan, suite, options


def session_id(options: EvalOptions) -> str:
    assert options.store_path is not None
    return EvalStore(options.store_path).sessions()[0].id


async def test_crash_while_waiting_for_the_proposer_marks_the_step_interrupted(
    tmp_path: Path,
) -> None:
    model = agent()
    wf, plan, suite, options = setup(tmp_path, model)
    with pytest.raises(Crash):
        await climb(wf, suite, plan, options, ScriptedProposer([Crash()]))
    sid = session_id(options)
    second = ScriptedProposer(["Always cite."])
    report = await climb(wf, suite, plan, options, second, resume=sid)
    states = [(s.idx, s.state) for s in report.steps]
    assert (1, "interrupted") in states and second.calls == 1
    assert (2, "accepted") in states
    assert report.steps[1].code == "interrupted"
    assert report.spent.model_calls >= 1
    assert model.calls == 8


async def test_saved_reply_is_used_without_asking_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = agent()
    wf, plan, suite, options = setup(tmp_path, model, max_iterations=1)
    first = ScriptedProposer(["Always cite."])

    async def crash(*args: Any, **kwargs: Any) -> None:
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(hillclimb, "_consider", crash)
        with pytest.raises(Crash):
            await climb(wf, suite, plan, options, first)
    sid = session_id(options)
    assert EvalStore(options.store_path).eval_steps(sid)[1].state == "proposed"  # type: ignore[arg-type]
    again = ScriptedProposer([])
    report = await climb(wf, suite, plan, options, again, resume=sid)
    assert again.calls == 0 and first.calls == 1
    assert report.steps[1].state == "accepted" and report.status == "finished"
    assert report.steps[1].usage is not None


async def test_a_started_but_unfinished_case_run_makes_the_step_interrupted_and_is_not_rerun(
    tmp_path: Path,
) -> None:
    model = CrashingAgent(crash_on=6)
    wf, plan, suite, options = setup(tmp_path, model)
    with pytest.raises(Crash):
        await climb(wf, suite, plan, options, ScriptedProposer(["Always cite."]))
    sid = session_id(options)
    store = EvalStore(options.store_path)  # type: ignore[arg-type]
    assert [r.state for r in store.case_runs(sid, 1)] == ["started"]
    report = await climb(wf, suite, plan, options, ScriptedProposer(["Be nice."]), resume=sid)
    assert report.steps[1].state == "interrupted" and report.steps[1].code == "interrupted"
    assert [r.state for r in store.case_runs(sid, 1)] == ["started"]
    assert report.steps[2].code in ("no_gain", "screen_failed", "improved")
    assert model.calls == 4 + 2 + 4
    assert report.steps[1].usage is not None


async def test_unstarted_cases_continue_after_a_crash_between_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = agent()
    wf, plan, suite, options = setup(tmp_path, model, max_iterations=1)
    real = hillclimb._before_run
    count = {"n": 0}

    def flaky(run: Any, *, capped: bool) -> None:
        count["n"] += 1
        if count["n"] == 4:
            raise Crash
        real(run, capped=capped)

    with monkeypatch.context() as patch:
        patch.setattr(hillclimb, "_before_run", flaky)
        with pytest.raises(Crash):
            await climb(wf, suite, plan, options, ScriptedProposer(["Always cite."]))
    sid = session_id(options)
    assert model.calls == 6
    proposer = ScriptedProposer([])
    report = await climb(wf, suite, plan, options, proposer, resume=sid)
    assert proposer.calls == 0 and model.calls == 8
    assert report.steps[1].state == "accepted" and report.best_plan != plan
    store = EvalStore(options.store_path)  # type: ignore[arg-type]
    assert [r.state for r in store.case_runs(sid, 1)] == ["finished", "finished"]
    assert report.steps[1].usage is not None


async def test_finished_steps_are_not_redone(tmp_path: Path) -> None:
    model = agent()
    wf, plan, suite, options = setup(tmp_path, model)
    with pytest.raises(Crash):
        await climb(wf, suite, plan, options, ScriptedProposer(["Be nice.", Crash()]))
    sid = session_id(options)
    calls = model.calls
    report = await climb(wf, suite, plan, options, ScriptedProposer([]), resume=sid)
    assert model.calls == calls and report.stop_reason == "iterations"
    assert [s.state for s in report.steps] == ["baseline", "rejected", "interrupted"]


async def test_resume_rebuilds_the_current_plan_from_accepted_steps(tmp_path: Path) -> None:
    model = agent()
    wf, plan, suite, options = setup(tmp_path, model)
    with pytest.raises(Crash):
        await climb(wf, suite, plan, options, ScriptedProposer(["Always cite.", Crash()]))
    sid = session_id(options)
    report = await climb(wf, suite, plan, options, ScriptedProposer([]), resume=sid)
    assert report.best_plan.agents[0].instructions == "Always cite."
    assert report.best.validation is not None and report.best.validation.score == 1
    store = EvalStore(options.store_path)  # type: ignore[arg-type]
    assert store.session(sid).best_plan.count("Always cite.") == 1


async def test_resume_with_a_changed_suite_config_or_plan_is_refused(tmp_path: Path) -> None:
    wf, plan, suite, options = setup(tmp_path)
    with pytest.raises(Crash):
        await climb(wf, suite, plan, options, ScriptedProposer([Crash()]))
    sid = session_id(options)
    p = ScriptedProposer([])
    changed_suite = make_suite(max_iterations=2, patience=4)
    with pytest.raises(FlowError) as err:
        await climb(wf, changed_suite, plan, options, p, resume=sid)
    assert err.value.problems[0].code == "E_EVAL_CHANGED"
    other_plan = apply_value(
        plan, AgentInstructions(target="agent_instructions", agent="worker"), "Changed."
    )
    with pytest.raises(FlowError) as err:
        await climb(wf, suite, other_plan, options, p, resume=sid)
    assert err.value.problems[0].code == "E_EVAL_CHANGED"
    wf.config.rules.append({"action": "x", "effect": "deny"})
    with pytest.raises(FlowError) as err:
        await climb(wf, suite, plan, options, p, resume=sid)
    assert err.value.problems[0].code == "E_EVAL_CHANGED"


async def test_unknown_session_and_unkept_simulations_are_refused(tmp_path: Path) -> None:
    wf, plan, suite, options = setup(tmp_path)
    with pytest.raises(FlowError) as err:
        await climb(wf, suite, plan, options, ScriptedProposer([]), resume="nope")
    assert err.value.problems[0].code == "E_EVAL_SESSION"
    with pytest.raises(FlowError) as err:
        await climb(wf, suite, plan, EvalOptions(simulate=True), ScriptedProposer([]), resume="x")
    assert err.value.problems[0].code == "E_EVAL_SESSION"
    with pytest.raises(FlowError):
        replay(EvalStore(options.store_path), "nope", suite)  # type: ignore[arg-type]
    with pytest.raises(FlowError):
        replay(EvalStore(options.store_path), "nope", suite.model_copy(update={"climb": None}))  # type: ignore[arg-type]


async def test_a_baseline_that_never_finished_cannot_be_resumed(tmp_path: Path) -> None:
    wf, plan, suite, options = setup(tmp_path, CrashingAgent(crash_on=1))
    with pytest.raises(Crash):
        await climb(wf, suite, plan, options, ScriptedProposer([]))
    with pytest.raises(FlowError) as err:
        await climb(wf, suite, plan, options, ScriptedProposer([]), resume=session_id(options))
    assert err.value.problems[0].code == "E_EVAL_SESSION"


async def test_an_invalid_baseline_session_resumes_as_stopped(tmp_path: Path) -> None:
    from climb_support import case

    wf, plan = build(tmp_path, agent=agent())
    bad = case("d1", checks=[{"type": "matches_schema", "schema": {"pattern": "^a"}}])
    suite = make_suite(cases=[bad, case("v1", "validation")], max_iterations=2)
    options = EvalOptions(simulate=True, store_path=tmp_path / "keep" / "evals.db")
    first = await climb(wf, suite, plan, options, ScriptedProposer([]))
    again = await climb(wf, suite, plan, options, ScriptedProposer([]), resume=first.session)
    assert again.stop_reason == "baseline_invalid" and again.status == "stopped"


async def test_interrupted_steps_count_against_iterations(tmp_path: Path) -> None:
    wf, plan, suite, options = setup(tmp_path)
    with pytest.raises(Crash):
        await climb(wf, suite, plan, options, ScriptedProposer([Crash()]))
    proposer = ScriptedProposer(["Be nice."])
    report = await climb(wf, suite, plan, options, proposer, resume=session_id(options))
    assert proposer.calls == 1 and len(report.steps) == 3


async def test_replay_matches_recorded_decisions(tmp_path: Path) -> None:
    wf, plan, suite, options = setup(tmp_path)
    proposals = ["Be nice.", "Always cite."]
    report = await climb(wf, suite, plan, options, ScriptedProposer(proposals))
    store = EvalStore(options.store_path)  # type: ignore[arg-type]
    found = replay(store, report.session, suite)
    assert found and all(recorded == again for _, recorded, again in found)
    assert [i for i, _, _ in found] == [1, 2]


async def test_replay_detects_a_tampered_decision(tmp_path: Path) -> None:
    wf, plan, suite, options = setup(tmp_path)
    report = await climb(wf, suite, plan, options, ScriptedProposer(["Be nice.", "Be kind."]))
    store = EvalStore(options.store_path)  # type: ignore[arg-type]
    store.update_step(report.session, 1, code="improved")
    assert any(rec != new for _, rec, new in replay(store, report.session, suite))


async def test_replay_covers_screen_rejections_and_dev_only(tmp_path: Path) -> None:
    from climb_support import case

    both = ResponsiveAgent([({"reply politely"}, "refund issued")])
    wf, plan = build(tmp_path, agent=both)
    options = EvalOptions(simulate=True, store_path=tmp_path / "keep" / "evals.db")
    suite = make_suite(max_iterations=1)
    report = await climb(wf, suite, plan, options, ScriptedProposer(["Be rude."]))
    store = EvalStore(options.store_path)  # type: ignore[arg-type]
    assert report.steps[1].code == "screen_failed"
    assert replay(store, report.session, suite) == [(1, "screen_failed", "screen_failed")]
    store.update_step(report.session, 1, validation=None, code="no_gain")
    dev_suite = make_suite(cases=[case("d1")], dev_only=True, max_iterations=1)
    assert replay(store, report.session, dev_suite)[0][1] == "no_gain"
    wrong = make_suite(max_iterations=1)
    store.update_step(report.session, 1, code="screen_failed")
    assert replay(store, report.session, wrong)[0][2] == "screen_failed"


async def test_a_started_case_run_is_never_silently_repeated_by_the_scorer(tmp_path: Path) -> None:
    from autobot_flow.app.evalrun import make_env, score_split

    wf, plan = build(tmp_path, agent=agent())
    suite = make_suite()
    store = EvalStore(tmp_path / "evals.db")
    sid = store.create_session({}, {}, "{}")
    store.start_case_run(sid, 1, "d1", 0, "run-x")
    with pytest.raises(FlowError) as err:
        await score_split(
            wf, plan, suite, "dev", store=store, session=sid, step=1,
            env=make_env(wf, EvalOptions(simulate=True)), trials=1, seed=0,
        )  # fmt: skip
    assert err.value.problems[0].code == "E_EVAL_INTERRUPTED"
