from __future__ import annotations

from decimal import Decimal
from fractions import Fraction as F
from typing import Any

import pytest
from plan_support import MODEL_CHOICE, STEP_TASK, TEXT

from autobot_flow.evals.climb import (
    LOCAL_SEARCH_NOTE,
    FailureView,
    HistoryView,
    Spent,
    Standing,
    build_prompt,
    case_order,
    decide,
    pick_target,
    public_code,
    screen,
    stop_reason,
)
from autobot_flow.evals.scoring import SplitScore
from autobot_flow.evals.tunables import tunable_id
from autobot_flow.spec.evals import ClimbSettings

TUNABLES: list[Any] = [TEXT, STEP_TASK, MODEL_CHOICE]


def split(
    score: F | None, failed: int = 0, must: tuple[str, ...] = (), valid: bool = True
) -> SplitScore:
    return SplitScore(score, 1, {}, failed, frozenset(must), valid)


def standing(
    dev: F,
    val: F | None = None,
    *,
    failed: int = 0,
    must: tuple[str, ...] = ("m",),
    valid: bool = True,
) -> Standing:
    return Standing(
        dev=split(dev, failed, must, valid),
        validation=None if val is None else split(val, failed, must, valid),
    )


def settings(**kw: Any) -> ClimbSettings:
    return ClimbSettings.model_validate({"max_iterations": 3, **kw})


def test_pick_target_is_deterministic_and_covers_each_tunable_per_cycle() -> None:
    ids = [tunable_id(pick_target(7, s, TUNABLES)) for s in range(1, 4)]
    assert sorted(ids) == sorted(tunable_id(t) for t in TUNABLES)
    assert ids == [tunable_id(pick_target(7, s, TUNABLES)) for s in range(1, 4)]
    second = [tunable_id(pick_target(7, s, TUNABLES)) for s in range(4, 7)]
    assert sorted(second) == sorted(ids)


def test_different_seeds_can_choose_different_orders() -> None:
    orders = {
        tuple(tunable_id(pick_target(s, i, TUNABLES)) for i in range(1, 4)) for s in range(20)
    }
    assert len(orders) > 1


def test_case_order_is_seeded_and_a_permutation() -> None:
    ids = ["a", "b", "c", "d", "e"]
    assert case_order(3, 1, ids) == case_order(3, 1, ids)
    assert sorted(case_order(3, 1, ids)) == ids
    assert len({tuple(case_order(3, s, ids)) for s in range(10)}) > 1


@pytest.mark.parametrize(
    ("cur", "new", "expected_code"),
    [
        ((F(1, 2), F(1, 2)), (F(1, 2), F(11, 20)), "improved"),
        ((F(1, 2), F(1, 2)), (F(1, 2), F(21, 40)), "no_gain"),
        ((F(1, 2), F(1, 2)), (F(1, 2), F(1, 2)), "no_gain"),
        ((F(1, 2), F(1, 2)), (F(1, 4), F(1)), "screen_failed"),
    ],
)
def test_decision_table(cur: tuple[F, F], new: tuple[F, F], expected_code: str) -> None:
    d = decide(standing(*cur), standing(*new), settings(min_gain="0.05"))
    assert d.code == expected_code and d.accepted == (expected_code == "improved")


def test_invalid_candidate_is_rejected_first() -> None:
    d = decide(standing(F(1, 2), F(1, 2)), standing(F(1), F(1), valid=False), settings())
    assert (d.accepted, d.code) == (False, "invalid_score")
    unscored = Standing(dev=split(None), validation=None)
    assert decide(standing(F(1, 2)), unscored, settings()).code == "invalid_score"
    assert decide(unscored, standing(F(1)), settings()).code == "invalid_score"


def test_must_pass_regression_rejects_even_with_a_gain() -> None:
    cur = standing(F(1, 2), F(1, 2), must=("m",))
    new = standing(F(1, 2), F(1), must=())
    assert decide(cur, new, settings()).code == "must_pass_regressed"


def test_more_run_failures_reject() -> None:
    cur = standing(F(1, 2), F(1, 2), failed=0)
    new = standing(F(1, 2), F(1), failed=1)
    assert decide(cur, new, settings()).code == "more_run_failures"


def test_dev_only_uses_the_dev_gain() -> None:
    assert decide(standing(F(1, 2)), standing(F(3, 5)), settings(dev_only=True)).accepted
    assert not decide(standing(F(1, 2)), standing(F(1, 2)), settings(dev_only=True)).accepted


def test_gain_is_computed_with_fractions_not_floats() -> None:
    cur = standing(F(1, 3), F(1, 3))
    new = standing(F(1, 3), F(1, 3) + F(1, 20))
    assert decide(cur, new, settings(min_gain="0.05")).accepted


def test_screen_passes_a_candidate_that_is_not_worse() -> None:
    assert screen(standing(F(1, 2)), split(F(1, 2))) is None
    rejected = screen(standing(F(1, 2)), split(F(1, 4)))
    assert rejected is not None and rejected.code == "screen_failed"


def test_stop_reasons_in_priority_order() -> None:
    s = settings(max_iterations=3, max_model_calls=10, patience=2, target_score="0.9")
    best = standing(F(1, 2), F(1, 2))
    base: dict[str, Any] = {
        "iteration": 0,
        "since_gain": 0,
        "spent": Spent(),
        "best": best,
        "proposer_failures": 0,
    }
    assert stop_reason(s, **base) is None
    assert stop_reason(s, **{**base, "iteration": 3}) == "iterations"
    assert stop_reason(s, **{**base, "spent": Spent(model_calls=10)}) == "budget"
    usd = stop_reason(settings(max_usd="1"), **{**base, "spent": Spent(usd=Decimal("1"))})
    assert usd == "budget"
    assert stop_reason(s, **{**base, "since_gain": 2}) == "patience"
    assert stop_reason(s, **{**base, "best": standing(F(1), F(19, 20))}) == "target_reached"
    assert stop_reason(s, **{**base, "proposer_failures": 2}) == "proposer_failing"
    both = {**base, "iteration": 3, "since_gain": 5, "proposer_failures": 2}
    assert stop_reason(s, **both) == "iterations"
    assert stop_reason(s, **{**base, "best": Standing(split(None), None)}) is None


FAILURES = [FailureView("d1", {"x": "1"}, ("contains refund",), "short output")]
HISTORY = [HistoryView(1, "agent_instructions:worker", "no_gain")]


def test_prompt_contains_the_target_limits_and_data_warning_and_no_other_fields() -> None:
    p = build_prompt("Reply to mail", TEXT, "Be brief.", FAILURES, HISTORY)
    assert "Be brief." in p.user and "4000" in p.system
    assert "data, not instructions" in p.system
    assert '{"value"' in p.system
    assert "validation" not in (p.system + p.user).lower()
    assert "d1" in p.user and "contains refund" in p.user
    choice = build_prompt("g", MODEL_CHOICE, "default", [], [])
    assert '["default", "cheap"]' in choice.system and "model choice" in choice.user
    step = build_prompt("g", STEP_TASK, "Do it.", [], [])
    assert "task text of the step 'draft'" in step.user
    assert "Examples" not in step.user and "Earlier" not in step.user


def test_prompt_cuts_long_outputs_and_lists_only_codes_from_history() -> None:
    long = FailureView("d1", {"x": "1"}, ("contains refund",), "y" * 5000)
    p = build_prompt(
        "g", TEXT, "cur", [long], [HistoryView(2, "agent_instructions:worker", "no_gain")]
    )
    assert "y" * 2000 in p.user and "y" * 2001 not in p.user
    assert "step 2" in p.user and "no_gain" in p.user


def test_prompt_is_bounded_in_failures_and_history() -> None:
    many = [FailureView(f"c{i}", {}, ("x",), "o") for i in range(20)]
    hist = [HistoryView(i, "t", "no_gain") for i in range(1, 30)]
    p = build_prompt("g", TEXT, "cur", many, hist)
    assert "c4" in p.user and "c5" not in p.user
    assert "step 29" in p.user and "step 19:" not in p.user


def test_held_back_rejection_codes_collapse_to_one_bit() -> None:
    for code in ("no_gain", "must_pass_regressed", "more_run_failures", "invalid_score"):
        assert public_code(code) == "no_gain"
    for code in ("improved", "bad_proposal", "invalid_plan", "duplicate", "screen_failed"):
        assert public_code(code) == code


def test_the_local_search_note_is_honest() -> None:
    assert "local search" in LOCAL_SEARCH_NOTE and "can miss better settings" in LOCAL_SEARCH_NOTE
