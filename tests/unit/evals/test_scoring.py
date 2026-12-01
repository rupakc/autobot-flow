from __future__ import annotations

from fractions import Fraction

import pytest

from autobot_flow.evals.scoring import (
    Observation,
    ToolCall,
    case_score,
    fraction_text,
    grade_case,
    grade_check,
    split_score,
)
from autobot_flow.spec.evals import (
    ContainsCheck,
    EqualsCheck,
    EvalCase,
    FieldEqualsCheck,
    MaxToolCallsCheck,
    NotContainsCheck,
    ReviewCheck,
    SchemaCheck,
    ToolCalledCheck,
    ToolNotCalledCheck,
)


def obs(output: object = "Refund issued", status: str = "completed", **kw: object) -> Observation:
    return Observation(status=status, output=output, **kw)  # type: ignore[arg-type]


def test_contains_is_case_insensitive_by_default() -> None:
    assert grade_check(ContainsCheck(type="contains", text="refund"), obs())[0] == "pass"
    sensitive = ContainsCheck(type="contains", text="refund", case_sensitive=True)
    assert grade_check(sensitive, obs())[0] == "fail"
    absent = NotContainsCheck(type="not_contains", text="REFUND")
    assert grade_check(absent, obs())[0] == "fail"
    assert grade_check(NotContainsCheck(type="not_contains", text="zzz"), obs())[0] == "pass"


def test_non_text_output_is_searched_as_canonical_json() -> None:
    assert grade_check(ContainsCheck(type="contains", text='"a":1'), obs({"a": 1}))[0] == "pass"


def test_equals_is_exact() -> None:
    check = EqualsCheck(type="equals", value=1)
    assert grade_check(check, obs(1))[0] == "pass"
    assert grade_check(check, obs(True))[0] == "fail"
    assert grade_check(check, obs(1.0))[0] == "fail"


def test_field_equals_walks_dicts_and_list_indexes_and_missing_path_fails() -> None:
    check = FieldEqualsCheck(type="field_equals", field="a.1.b", value=7)
    assert grade_check(check, obs({"a": [0, {"b": 7}]}))[0] == "pass"
    assert grade_check(check, obs({"a": []}))[0] == "fail"
    assert grade_check(check, obs({"a": [0, {"b": 8}]}))[0] == "fail"
    assert grade_check(check, obs({"a": "text"}))[0] == "fail"
    assert grade_check(check, obs({"a": {"x": 1}}))[0] == "fail"


def test_tool_checks_count_finished_calls() -> None:
    calls = tuple(ToolCall("lookup", {}) for _ in range(3))
    some = obs(tool_calls=calls)
    assert grade_check(ToolCalledCheck(type="tool_called", tool="lookup", min=3), some)[0] == "pass"
    assert grade_check(ToolCalledCheck(type="tool_called", tool="lookup", max=2), some)[0] == "fail"
    assert grade_check(ToolCalledCheck(type="tool_called", tool="send"), some)[0] == "fail"
    not_called = ToolNotCalledCheck(type="tool_not_called", tool="send")
    assert grade_check(not_called, some)[0] == "pass"
    assert grade_check(ToolNotCalledCheck(type="tool_not_called", tool="lookup"), some)[0] == "fail"
    assert grade_check(MaxToolCallsCheck(type="max_tool_calls", max=3), some)[0] == "pass"
    assert grade_check(MaxToolCallsCheck(type="max_tool_calls", max=2), some)[0] == "fail"


def test_schema_check_passes_and_fails_and_bad_schema_is_invalid() -> None:
    schema = {"type": "object", "required": ["a"]}
    assert (
        grade_check(SchemaCheck(type="matches_schema", schema=schema), obs({"a": 1}))[0] == "pass"
    )
    assert (
        grade_check(SchemaCheck(type="matches_schema", schema=schema), obs({"b": 1}))[0] == "fail"
    )
    bad = SchemaCheck(type="matches_schema", schema={"type": 12})
    assert grade_check(bad, obs({}))[0] == "invalid"
    unsupported = SchemaCheck(type="matches_schema", schema={"pattern": "^a"})
    assert grade_check(unsupported, obs({}))[0] == "invalid"


def test_review_check_maps_reviewer_answers() -> None:
    check = ReviewCheck(type="review", criterion="C1")
    assert grade_check(check, obs(review={"C1": True}, reviewed=True))[0] == "pass"
    assert grade_check(check, obs(review={"C1": False}, reviewed=True))[0] == "fail"
    assert grade_check(check, obs(review={"C1": None}, reviewed=True))[0] == "indeterminate"
    assert grade_check(check, obs(reviewed=False))[0] == "indeterminate"


def test_unreadable_output_is_invalid() -> None:
    nan = float("nan")
    assert grade_check(ContainsCheck(type="contains", text="x"), obs({"a": nan}))[0] == "invalid"


def test_waiting_run_is_indeterminate_and_failed_run_is_fail_with_flag() -> None:
    case = EvalCase(id="a", inputs={}, checks=[ContainsCheck(type="contains", text="x")])
    waiting = grade_case(case, 0, "r", obs(status="waiting"), model_graded="report")
    failed = grade_case(case, 0, "r", obs(status="failed"), model_graded="report")
    odd = grade_case(case, 0, "r", obs(status="running"), model_graded="report")
    assert waiting.results[0].verdict == "indeterminate" and not waiting.run_failed
    assert failed.results[0].verdict == "fail" and failed.run_failed
    assert odd.results[0].verdict == "invalid"


def test_weights_and_model_graded_modes_change_the_score_exactly() -> None:
    case = EvalCase(
        id="a",
        inputs={},
        checks=[
            ContainsCheck(type="contains", text="refund", weight=3),
            ReviewCheck(type="review", criterion="C1", weight=1),
        ],
    )
    o = obs(review={"C1": False}, reviewed=True)
    assert case_score([grade_case(case, 0, "r", o, model_graded="report")]) == Fraction(1)
    assert case_score([grade_case(case, 0, "r", o, model_graded="score")]) == Fraction(3, 4)


def test_case_score_is_the_mean_of_trials_and_none_without_scored_checks() -> None:
    case = EvalCase(id="a", inputs={}, checks=[ContainsCheck(type="contains", text="refund")])
    hit = grade_case(case, 0, "r1", obs("refund"), model_graded="off")
    miss = grade_case(case, 1, "r2", obs("nope"), model_graded="off")
    assert case_score([hit, miss]) == Fraction(1, 2)
    only_review = EvalCase(id="b", inputs={}, checks=[ReviewCheck(type="review", criterion="C1")])
    assert case_score([grade_case(only_review, 0, "r", obs(), model_graded="report")]) is None
    assert split_score([only_review], []).score is None


def test_split_score_counts_verdicts_run_failures_and_must_pass() -> None:
    good = EvalCase(
        id="g", must_pass=True, inputs={}, checks=[ContainsCheck(type="contains", text="a")]
    )
    bad = EvalCase(
        id="b", must_pass=True, inputs={}, checks=[ContainsCheck(type="contains", text="z")]
    )
    outcomes = [
        grade_case(good, 0, "r1", obs("a"), model_graded="off"),
        grade_case(bad, 0, "r2", obs("a"), model_graded="off"),
    ]
    s = split_score([good, bad], outcomes)
    assert s.score == Fraction(1, 2) and s.must_passing == frozenset({"g"})
    assert s.counts["fail"] == 1 and s.counts["pass"] == 1 and s.valid and s.run_failed == 0


def test_any_invalid_verdict_makes_the_split_invalid() -> None:
    case = EvalCase(
        id="a", inputs={}, checks=[SchemaCheck(type="matches_schema", schema={"type": 12})]
    )
    outcome = grade_case(case, 0, "r", obs({}), model_graded="off")
    assert split_score([case], [outcome]).valid is False


def test_fraction_text() -> None:
    assert fraction_text(Fraction(3, 4)) == "3/4 (0.75)"
    assert fraction_text(Fraction(1)) == "1/1 (1)"
    assert fraction_text(Fraction(1, 3)) == "1/3 (0.3333)"
    assert fraction_text(None) == "n/a"


def test_an_engine_failure_while_validating_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    from autobot_flow.evals import scoring
    from autobot_flow.spec.values import Problem

    monkeypatch.setattr(scoring, "validate", lambda s, v: (Problem("E_SCHEMA", "", "engine"),))
    check = SchemaCheck(type="matches_schema", schema={"type": "object"})
    assert grade_check(check, obs({}))[0] == "invalid"


def test_describe_check_names_each_kind_briefly() -> None:
    from autobot_flow.evals.scoring import describe_check

    checks = [
        ContainsCheck(type="contains", text="a"),
        EqualsCheck(type="equals", value=1),
        FieldEqualsCheck(type="field_equals", field="a.b", value=1),
        SchemaCheck(type="matches_schema", schema={"type": "object"}),
        ToolCalledCheck(type="tool_called", tool="t"),
        MaxToolCallsCheck(type="max_tool_calls", max=2),
        ReviewCheck(type="review", criterion="C1"),
    ]
    assert [describe_check(c) for c in checks] == [
        "contains 'a'", "equals", "field_equals a.b", "matches_schema", "tool_called t",
        "max_tool_calls 2", "review 'C1'",
    ]  # fmt: skip


def test_spent_subtracts() -> None:
    from decimal import Decimal

    from autobot_flow.evals.climb import Spent

    assert Spent(3, 10, Decimal(2)) - Spent(1, 4, Decimal(1)) == Spent(2, 6, Decimal(1))
