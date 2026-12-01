from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from evals_support import FixedReviewer, ResponsiveAgent, build

from autobot_flow import Workflow
from autobot_flow.app.evalrun import EvalOptions, evaluate, make_env
from autobot_flow.evals.climb import case_order
from autobot_flow.evals.scoring import outcome_from_json, split_from_json, split_to_json
from autobot_flow.evals.tunables import apply_value
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.evals import AgentInstructions, EvalSuite
from autobot_flow.spec.flow import FlowPlan, plan_source
from autobot_flow.spec.values import FlowError
from autobot_flow.store.evals import EvalStore

INSTR = AgentInstructions(target="agent_instructions", agent="worker")


def case(case_id: str, split: str = "dev", **extra: Any) -> dict[str, Any]:
    return {
        "id": case_id,
        "split": split,
        "inputs": {"x": "support"},
        "checks": [{"type": "contains", "text": "refund"}],
        **extra,
    }


def suite(cases: list[dict[str, Any]] | None = None, **extra: Any) -> EvalSuite:
    return EvalSuite.model_validate(
        {"cases": cases or [case("d1"), case("v1", "validation")], **extra}
    )


def agent() -> ResponsiveAgent:
    return ResponsiveAgent([({"cite"}, "refund issued")])


async def test_baseline_score_reflects_what_the_fake_agent_does(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    options = EvalOptions(simulate=True)
    report = await evaluate(wf, suite(), plan, options)
    assert report.splits["dev"].score == Fraction(0) and report.simulated
    assert report.note == "simulated: says nothing about real quality"
    better = apply_value(plan, INSTR, "Always cite.")
    again = await evaluate(wf, suite(), better, options)
    assert again.splits["dev"].score == Fraction(1)
    assert again.splits["validation"].score == Fraction(1)
    assert {o.case_id for o in again.outcomes} == {"d1", "v1"}


async def test_trials_and_case_order_are_recorded(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    cases = [case(f"d{i}") for i in range(4)]
    climb = {"max_iterations": 2, "trials": 3, "seed": 9, "dev_only": True}
    s = suite(cases, climb=climb, tunable=[{"target": "agent_instructions", "agent": "worker"}])
    path = tmp_path / "keep" / "evals.db"
    report = await evaluate(wf, s, plan, EvalOptions(store_path=path))
    store = EvalStore(path)
    rows = store.case_runs(report.session, 0)
    assert len(rows) == 12 and all(r.state == "finished" for r in rows)
    expected = [c for c in case_order(9, 0, [f"d{i}" for i in range(4)]) for _ in range(3)]
    assert [r.case for r in rows] == expected
    assert [r.trial for r in rows[:3]] == [0, 1, 2]
    assert store.run(rows[0].run_id).status == "completed"
    assert outcome_from_json(rows[0].outcome).case_id == rows[0].case
    record = store.session(report.session)
    assert set(record.digests) == {"suite", "config", "plan"} and record.status == "finished"
    assert store.eval_steps(report.session)[0].idx == 0


async def test_simulation_leaves_no_database_behind_and_live_keeps_one(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    await evaluate(wf, suite(), plan, EvalOptions(simulate=True))
    assert not (tmp_path / ".autobot-flow" / "evals.db").exists()
    await evaluate(wf, suite(), plan, EvalOptions())
    assert (tmp_path / ".autobot-flow" / "evals.db").is_file()


async def test_usage_is_summed_from_runs(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=ResponsiveAgent([], tokens=(10, 5)))
    report = await evaluate(wf, suite(), plan, EvalOptions(simulate=True))
    assert (report.usage.model_calls, report.usage.tokens) == (4, 60)


async def test_invalid_suite_is_refused_before_any_run(tmp_path: Path) -> None:
    fake = agent()
    wf, plan = build(tmp_path, agent=fake)
    bad = suite([case("d1", inputs={})])
    with pytest.raises(FlowError):
        await evaluate(wf, bad, plan, EvalOptions(simulate=True))
    assert fake.calls == 0


async def test_holdout_cases_are_scored_in_evaluate_but_reported_separately(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    s = suite([case("d1"), case("h1", "holdout")])
    report = await evaluate(wf, s, plan, EvalOptions(simulate=True))
    assert set(report.splits) == {"dev", "holdout"}


async def test_the_generic_fake_is_used_for_models_the_caller_did_not_pass(tmp_path: Path) -> None:
    config = WorkflowConfig.model_validate(
        {
            "goal": "Answer",
            "inputs": {"x": "m"},
            "models": {"default": "claude-code:default"},
            "evaluation": ["C1"],
        }
    )
    wf = Workflow(config, root=tmp_path)
    plan = FlowPlan.model_validate(
        {
            "summary": "s",
            "agents": [{"name": "worker", "instructions": "Do.", "tools": []}],
            "steps": [{"id": "one", "agent": "worker", "task": "Go."}],
            "result_step": "one",
            "source": plan_source(config),
        }
    )
    s = suite(
        [
            {
                **case("d1"),
                "checks": [
                    {"type": "contains", "text": "simulated"},
                    {"type": "review", "criterion": "C1"},
                ],
            }
        ]
    )
    report = await evaluate(wf, s, plan, EvalOptions(simulate=True))
    assert report.splits["dev"].score == Fraction(1)
    assert report.outcomes[0].results[1].verdict == "indeterminate"
    assert not wf._models


async def test_model_judged_checks_are_labelled_and_a_supplied_reviewer_runs(
    tmp_path: Path,
) -> None:
    reviewer = FixedReviewer(True)
    wf, plan = build(tmp_path, agent=agent(), reviewer=reviewer, evaluation=["C1"])
    review = {"type": "review", "criterion": "C1"}
    s = suite([{**case("d1"), "checks": [review]}], model_graded="score")
    report = await evaluate(wf, s, plan, EvalOptions(simulate=True))
    assert reviewer.calls == 1 and report.splits["dev"].score == Fraction(1)
    assert "not validated against human labels" in report.note
    assert make_env(wf, EvalOptions(simulate=True)).review is True
    assert make_env(wf, EvalOptions()).review is True


def test_saved_split_scores_round_trip() -> None:
    from autobot_flow.evals.scoring import SplitScore

    for score in (None, Fraction(1, 3)):
        split = SplitScore(score, 2, {"pass": 1}, 1, frozenset({"b", "a"}), True)
        assert split_from_json(split_to_json(split)) == split
    for bad in (None, {"score": None}, {"score": "x/y", "counts": {}, "cases": 0}):
        with pytest.raises(ValueError):
            split_from_json(bad)  # type: ignore[arg-type]
    for bad in (
        None,
        {"case": "c"},
        {"results": [1], "case": "c"},
        {"results": "x"},
        {"results": [], "case": "c", "trial": True},
    ):
        with pytest.raises(ValueError):
            outcome_from_json(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        outcome_from_json(
            {
                "case": "c",
                "trial": 0,
                "run": "r",
                "status": "completed",
                "run_failed": False,
                "results": [
                    {
                        "index": 0,
                        "type": "t",
                        "verdict": "maybe",
                        "detail": "",
                        "weight": 1,
                        "scored": True,
                    }
                ],
            }
        )
