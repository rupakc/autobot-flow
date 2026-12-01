from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest
from climb_support import SIM, STEP, case, make_suite
from evals_support import Raw, ResponsiveAgent, ScriptedProposer, build

from autobot_flow.adapters.base import ModelError
from autobot_flow.app.evalrun import EvalOptions
from autobot_flow.app.hillclimb import LOCAL_SEARCH_NOTE, climb
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.values import FlowError
from autobot_flow.store.evals import EvalStore


def agent() -> ResponsiveAgent:
    return ResponsiveAgent([({"cite"}, "refund issued")])


async def test_an_improving_proposal_is_accepted_and_everything_is_recorded(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer(["Always cite the help article."])
    report = await climb(wf, make_suite(), plan, SIM, proposer)
    assert report.best_plan.agents[0].instructions == "Always cite the help article."
    assert report.baseline.validation is not None and report.best.validation is not None
    assert report.baseline.validation.score == 0 and report.best.validation.score == 1
    row = report.steps[1]
    assert (row.state, row.code, row.tunable) == (
        "accepted",
        "improved",
        "agent_instructions:worker",
    )
    assert isinstance(row.reply, str) and json.loads(row.reply) == {
        "value": "Always cite the help article."
    }
    assert row.candidate_digest and isinstance(row.messages, list)
    assert isinstance(row.messages[0], dict) and row.messages[0]["role"] == "system"
    assert report.note.endswith(LOCAL_SEARCH_NOTE)
    assert (report.status, report.stop_reason, report.exploratory) == (
        "finished",
        "iterations",
        False,
    )
    assert report.steps[0].state == "baseline" and report.holdout is None
    assert report.spent.model_calls >= 9


async def test_a_non_improving_proposal_is_rejected_and_the_plan_is_unchanged(
    tmp_path: Path,
) -> None:
    wf, plan = build(tmp_path, agent=agent())
    report = await climb(wf, make_suite(), plan, SIM, ScriptedProposer(["Be nice."]))
    assert report.best_plan == plan and report.steps[1].code == "no_gain"
    assert report.steps[1].state == "rejected"
    assert report.steps[1].dev is not None and report.steps[1].validation is not None


async def test_a_worse_dev_score_is_rejected_at_the_screen(tmp_path: Path) -> None:
    both = ResponsiveAgent([({"reply politely"}, "refund issued")])
    wf, plan = build(tmp_path, agent=both)
    report = await climb(wf, make_suite(), plan, SIM, ScriptedProposer(["Be rude."]))
    assert report.steps[1].code == "screen_failed" and report.steps[1].validation is None


@pytest.mark.parametrize(
    "reply",
    [
        Raw("not json"),
        Raw('{"value": "x", "tools": ["send"]}'),
        Raw('{"value": 5}'),
        Raw('{"value": ""}'),
    ],
)
async def test_bad_replies_are_rejected_without_running_cases(tmp_path: Path, reply: Raw) -> None:
    fake = agent()
    wf, plan = build(tmp_path, agent=fake)
    report = await climb(wf, make_suite(), plan, SIM, ScriptedProposer([reply]))
    assert report.steps[1].code == "bad_proposal" and report.steps[1].state == "rejected"
    assert fake.calls == 4 and report.best_plan == plan


async def test_a_candidate_failing_the_existing_validator_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = agent()
    wf, plan = build(tmp_path, agent=fake)
    real = wf.check

    def check(candidate: FlowPlan) -> None:
        if candidate != plan:
            from autobot_flow.spec.values import Problem

            raise FlowError([Problem("E_PLAN", "agents[0]", "refused for the test")])
        real(candidate)

    monkeypatch.setattr(wf, "check", check)
    report = await climb(wf, make_suite(), plan, SIM, ScriptedProposer(["Always cite."]))
    assert report.steps[1].code == "invalid_plan" and "refused for the test" in str(
        report.steps[1].reason
    )
    assert fake.calls == 4


async def test_a_repeated_proposal_is_rejected_as_duplicate_and_not_rerun(tmp_path: Path) -> None:
    fake = agent()
    wf, plan = build(tmp_path, agent=fake)
    path = tmp_path / "keep" / "evals.db"
    options = EvalOptions(store_path=path)
    suite = make_suite(max_iterations=2, max_model_calls=1000)
    report = await climb(wf, suite, plan, options, ScriptedProposer(["Be nice.", "Be nice."]))
    assert [s.code for s in report.steps] == ["baseline", "no_gain", "duplicate"]
    store = EvalStore(path)
    assert store.case_runs(report.session, 2) == [] and len(store.case_runs(report.session, 1)) == 2


async def test_proposer_error_is_recorded_and_not_retried(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer([ModelError("down")])
    report = await climb(wf, make_suite(), plan, SIM, proposer)
    assert (report.steps[1].state, report.steps[1].code) == ("proposer_failed", "proposer_failed")
    assert proposer.calls == 1 and report.stop_reason == "iterations"


async def test_two_proposer_failures_in_a_row_stop_the_session(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer([ModelError("down"), ModelError("down")])
    report = await climb(wf, make_suite(max_iterations=5), plan, SIM, proposer)
    assert report.stop_reason == "proposer_failing" and proposer.calls == 2


async def test_a_proposer_success_resets_the_failure_count(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer([ModelError("x"), "Be nice.", ModelError("x"), "Be kind."])
    report = await climb(wf, make_suite(max_iterations=4, patience=9), plan, SIM, proposer)
    assert report.stop_reason == "iterations" and proposer.calls == 4


async def test_the_proposer_prompt_never_contains_validation_data(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer(["Be nice.", "Be kind."])
    report = await climb(wf, make_suite(max_iterations=2, patience=5), plan, SIM, proposer)
    texts = [m.content for call in proposer.messages for m in call]
    assert any("support" in t for t in texts) and not any("VAL-ONLY-MARKER" in t for t in texts)
    for row in report.steps:
        assert "VAL-ONLY-MARKER" not in json.dumps(row.messages)
    assert "step 1" in texts[-1] and "no_gain" in texts[-1]


async def test_hidden_rejection_reasons_reach_the_proposer_as_one_code(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    proposer = ScriptedProposer(["Be nice.", "Be kind."])
    await climb(wf, make_suite(max_iterations=2, patience=5), plan, SIM, proposer)
    second = proposer.messages[1][1].content
    assert "must_pass" not in second and "more_run_failures" not in second


async def test_choice_target_accepts_only_listed_options(tmp_path: Path) -> None:
    fixed = ResponsiveAgent([], default="refund from the cheap model")
    wf, plan = build(tmp_path, agent=ResponsiveAgent([]), extra_models={"cheap": fixed})
    choice = {"target": "agent_model", "agent": "worker", "options": ["default", "cheap"]}
    suite = make_suite(tunable=[choice], max_iterations=2, patience=5)
    proposer = ScriptedProposer(["expensive", "cheap"])
    report = await climb(wf, suite, plan, SIM, proposer)
    assert [s.code for s in report.steps] == ["baseline", "bad_proposal", "improved"]
    assert report.best_plan.agents[0].model == "cheap"


async def test_a_step_task_target_changes_only_that_task(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=ResponsiveAgent([({"cite"}, "refund issued cite")]))
    suite = make_suite(tunable=[STEP])
    report = await climb(wf, suite, plan, SIM, ScriptedProposer(["Draft it, and cite."]))
    assert report.steps[1].code == "improved"
    assert report.best_plan.steps[0].task == "Draft it, and cite."
    assert report.best_plan.steps[1] == plan.steps[1] and report.best_plan.agents == plan.agents


async def test_dev_only_session_is_recorded_with_the_warning(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    suite = make_suite(cases=[case("d1")], dev_only=True)
    report = await climb(wf, suite, plan, SIM, ScriptedProposer(["Always cite."]))
    assert report.steps[1].code == "improved" and report.best.validation is None
    assert "dev_only" in report.note and "overfitted" in report.note
    assert report.steps[1].validation is None


async def test_an_invalid_baseline_stops_before_any_proposal(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    bad = case("d1", checks=[{"type": "matches_schema", "schema": {"pattern": "^a"}}])
    proposer = ScriptedProposer([])
    report = await climb(wf, make_suite(cases=[bad, case("v1", "validation")]), plan, SIM, proposer)
    assert (report.status, report.stop_reason) == ("stopped", "baseline_invalid")
    assert proposer.calls == 0 and report.steps[0].code == "baseline_invalid"


async def test_unbounded_live_climb_is_refused(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    with pytest.raises(FlowError) as err:
        await climb(wf, make_suite(), plan, EvalOptions(), ScriptedProposer([]))
    assert err.value.problems[0].code == "E_EVAL_UNBOUNDED"


async def test_a_suite_without_a_climb_section_is_refused(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    suite = make_suite().model_copy(update={"climb": None})
    with pytest.raises(FlowError) as err:
        await climb(wf, suite, plan, SIM, ScriptedProposer([]))
    assert err.value.problems[0].code == "E_EVAL_CLIMB"


async def test_scoring_model_judged_checks_needs_the_flag_even_from_python(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    suite = make_suite().model_copy(update={"model_graded": "score"})
    with pytest.raises(FlowError) as err:
        await climb(wf, suite, plan, SIM, ScriptedProposer([]))
    assert err.value.problems[0].code == "E_EVAL_EXPLORATORY"


async def test_accepted_steps_under_a_model_grader_are_marked_exploratory(tmp_path: Path) -> None:
    from evals_support import FixedReviewer

    wf, plan = build(tmp_path, agent=agent(), reviewer=FixedReviewer(True), evaluation=["C1"])
    cases = [case("d1"), case("v1", "validation")]
    for c in cases:
        c["checks"] = [
            {"type": "contains", "text": "refund"},
            {"type": "review", "criterion": "C1"},
        ]
    suite = make_suite(cases=cases, allow_exploratory_model_grader=True, model_graded="score")
    report = await climb(wf, suite, plan, SIM, ScriptedProposer(["Always cite."]))
    assert report.exploratory and "not validated" in report.note
    assert report.best.dev.score == Fraction(1)


async def test_the_guard_runs_against_the_session_base_plan(tmp_path: Path) -> None:
    wf, plan = build(tmp_path, agent=agent())
    report = await climb(wf, make_suite(), plan, SIM, ScriptedProposer(["Always cite."]))
    assert report.best_plan.source == plan.source and report.best_plan.steps == plan.steps
