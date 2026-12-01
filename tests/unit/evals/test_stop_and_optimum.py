from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

from climb_support import INSTR, SIM, STEP, case, make_suite
from evals_support import ResponsiveAgent, ScriptedProposer, build

from autobot_flow.app.evalrun import EvalOptions, evaluate
from autobot_flow.app.hillclimb import climb
from autobot_flow.evals.tunables import apply_value
from autobot_flow.spec.evals import AgentInstructions, StepTask
from autobot_flow.store.evals import EvalStore


def agent() -> ResponsiveAgent:
    return ResponsiveAgent([({"cite"}, "refund issued")])


async def test_iteration_cap_stops_the_loop(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer(["Be nice.", "Be kind.", "Be calm."])
    report = await climb(wf, make_suite(max_iterations=2, patience=9), plan, SIM, proposer)
    assert proposer.calls == 2 and report.stop_reason == "iterations"


async def test_model_call_cap_stops_before_the_next_run(tmp_path: Path) -> None:
    model = agent()
    wf, plan = build(tmp_path, agent=model)
    path = tmp_path / "keep" / "evals.db"
    options = EvalOptions(simulate=True, store_path=path)
    suite = make_suite(max_iterations=5, max_model_calls=6, patience=9)
    report = await climb(wf, suite, plan, options, ScriptedProposer(["Always cite."]))
    assert report.stop_reason == "budget" and report.best_plan == plan
    step = report.steps[1]
    assert (step.state, step.code) == ("interrupted", "budget")
    assert model.calls == 6
    assert len(EvalStore(path).case_runs(report.session, 1)) == 1


async def test_a_baseline_larger_than_the_cap_ends_the_session_before_any_proposal(
    tmp_path: Path,
) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer([])
    report = await climb(wf, make_suite(max_model_calls=2), plan, SIM, proposer)
    assert report.stop_reason == "budget" and proposer.calls == 0 and len(report.steps) == 1


async def test_patience_stops_after_n_tries_without_a_gain(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer(["Be nice.", "Be kind.", "Be calm."])
    report = await climb(wf, make_suite(max_iterations=10, patience=2), plan, SIM, proposer)
    assert report.stop_reason == "patience" and proposer.calls == 2


async def test_failed_tries_count_toward_patience(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    from evals_support import Raw

    proposer = ScriptedProposer([Raw("nope"), Raw("still nope"), "Be nice."])
    report = await climb(wf, make_suite(max_iterations=10, patience=2), plan, SIM, proposer)
    assert report.stop_reason == "patience" and proposer.calls == 2


async def test_target_score_stops_early(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer(["Always cite.", "Be nice."])
    suite = make_suite(max_iterations=5, target_score="0.9")
    report = await climb(wf, suite, plan, SIM, proposer)
    assert report.stop_reason == "target_reached" and proposer.calls == 1


def holdout_suite(impossible: bool = False):  # type: ignore[no-untyped-def]
    hold = case("h1", "holdout", x="HOLD-ONLY-MARKER")
    if impossible:
        hold["checks"] = [{"type": "contains", "text": "never-appears"}]
    return make_suite(cases=[case("d1"), case("v1", "validation", x="VAL"), hold], max_iterations=1)


async def test_holdout_is_scored_once_for_baseline_and_best_and_never_decides(
    tmp_path: Path,
) -> None:
    wf, plan = build(tmp_path, agent=agent())
    path = tmp_path / "keep" / "evals.db"
    options = EvalOptions(simulate=True, store_path=path)
    report = await climb(wf, holdout_suite(), plan, options, ScriptedProposer(["Always cite."]))
    assert report.holdout is not None
    assert report.holdout["baseline"].score == Fraction(0)
    assert report.holdout["best"].score == Fraction(1)
    store = EvalStore(path)
    held = [r for step in (0, -1) for r in store.case_runs(report.session, step) if r.case == "h1"]
    assert len(held) == 2
    other = await climb(
        wf,
        holdout_suite(impossible=True),
        plan,
        EvalOptions(simulate=True, store_path=tmp_path / "keep2" / "evals.db"),
        ScriptedProposer(["Always cite."]),
    )
    assert other.steps[1].code == report.steps[1].code == "improved"
    assert other.holdout is not None and other.holdout["best"].score == Fraction(0)


async def test_holdout_data_never_reaches_the_proposer(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer(["Be nice.", "Be kind."])
    suite = holdout_suite().model_copy(
        update={
            "climb": holdout_suite().climb.model_copy(update={"max_iterations": 2, "patience": 5})
        }  # type: ignore[union-attr]
    )
    report = await climb(wf, suite, plan, SIM, proposer)
    texts = json.dumps([[m.content for m in call] for call in proposer.messages])
    assert "HOLD-ONLY-MARKER" not in texts and "VAL" not in texts.replace("VALUE", "")
    assert report.holdout is not None


async def test_no_holdout_cases_means_no_holdout_report(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    report = await climb(wf, make_suite(), plan, SIM, ScriptedProposer(["Be nice."]))
    assert report.holdout is None


async def test_proposer_failing_skips_the_holdout(tmp_path: Path) -> None:
    from autobot_flow.adapters.base import ModelError

    wf, plan = build(tmp_path, agent=agent())
    suite = holdout_suite()
    suite = suite.model_copy(
        update={"climb": suite.climb.model_copy(update={"max_iterations": 5})}  # type: ignore[union-attr]
    )
    report = await climb(wf, suite, plan, SIM, ScriptedProposer([ModelError("a"), ModelError("b")]))
    assert report.stop_reason == "proposer_failing" and report.holdout is None


async def test_stuck_at_a_local_optimum_is_reported_honestly(tmp_path: Path) -> None:
    """Two fields must both change for any gain; each single change scores 0."""
    model = ResponsiveAgent([({"cite", "refund"}, "refund issued")])
    wf, plan = build(tmp_path, agent=model)
    suite = make_suite(tunable=[INSTR, STEP], max_iterations=4, patience=9)
    proposer = ScriptedProposer(
        ["Always cite.", "Mention refund.", "Always cite.!", "Mention refund.!"]
    )
    report = await climb(wf, suite, plan, SIM, proposer)
    assert report.best_plan == plan and report.stop_reason in ("patience", "iterations")
    assert report.best.validation is not None and report.best.validation.score == 0
    assert "local search" in report.note and "can miss better settings" in report.note
    assert all(s.state == "rejected" for s in report.steps[1:])
    assert len({s.tunable for s in report.steps[1:]}) == 2


async def test_the_two_field_improvement_exists_but_one_change_at_a_time_cannot_reach_it(
    tmp_path: Path,
) -> None:
    model = ResponsiveAgent([({"cite", "refund"}, "refund issued")])
    wf, plan = build(tmp_path, agent=model)
    suite = make_suite(tunable=[INSTR, STEP], max_iterations=4)
    instructions = AgentInstructions(target="agent_instructions", agent="worker")
    task = StepTask(target="step_task", step="draft")
    both = apply_value(apply_value(plan, instructions, "Always cite."), task, "Mention refund.")
    result = await evaluate(wf, suite, both, SIM)
    assert result.splits["validation"].score == Fraction(1)
