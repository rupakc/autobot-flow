"""Grade eval checks and score cases with exact fractions (never floats)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import JsonValue

from autobot_flow.spec.evals import (
    Check,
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
from autobot_flow.spec.schemas import check_schema, validate
from autobot_flow.spec.values import FlowError, canonical_json

__all__ = [
    "CaseOutcome",
    "CheckResult",
    "Observation",
    "SplitScore",
    "ToolCall",
    "Verdict",
    "case_score",
    "describe_check",
    "fraction_text",
    "grade_case",
    "grade_check",
    "outcome_from_json",
    "outcome_to_json",
    "split_from_json",
    "split_score",
    "split_to_json",
]

Verdict = Literal["pass", "fail", "indeterminate", "invalid"]
VERDICTS: tuple[Verdict, ...] = ("pass", "fail", "indeterminate", "invalid")
_DETAIL_MAX = 200


@dataclass(frozen=True)
class ToolCall:
    tool: str
    arguments: JsonValue


@dataclass(frozen=True)
class Observation:
    """What one finished (or paused) run left behind. ``review`` maps criterion to the verdict."""

    status: str
    output: JsonValue
    tool_calls: tuple[ToolCall, ...] = ()
    review: Mapping[str, bool | None] = field(default_factory=dict)
    reviewed: bool = False


@dataclass(frozen=True)
class CheckResult:
    index: int
    type: str
    verdict: Verdict
    detail: str
    weight: int
    scored: bool


@dataclass(frozen=True)
class CaseOutcome:
    case_id: str
    trial: int
    run_id: str
    status: str
    results: tuple[CheckResult, ...]
    run_failed: bool


def _text(output: JsonValue) -> str:
    return output if isinstance(output, str) else canonical_json(output).decode("utf-8")


def _same(left: JsonValue, right: JsonValue) -> bool:
    """Exact equality: ``1``, ``1.0`` and ``true`` stay different."""
    return canonical_json(left) == canonical_json(right)


def _walk(value: JsonValue, path: str) -> tuple[bool, JsonValue]:
    current = value
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isascii() and part.isdigit():
            index = int(part)
            if index >= len(current):
                return False, None
            current = current[index]
        else:
            return False, None
    return True, current


def _count(obs: Observation, tool: str) -> int:
    return sum(call.tool == tool for call in obs.tool_calls)


def _contains(check: ContainsCheck | NotContainsCheck, obs: Observation) -> bool:
    haystack, needle = _text(obs.output), check.text
    if not check.case_sensitive:
        haystack, needle = haystack.lower(), needle.lower()
    return needle in haystack


def _grade(check: Check, obs: Observation) -> tuple[Verdict, str]:
    match check:
        case ContainsCheck():
            found = _contains(check, obs)
            return ("pass", "text found") if found else ("fail", "text not found")
        case NotContainsCheck():
            found = _contains(check, obs)
            return ("fail", "text found") if found else ("pass", "text absent")
        case EqualsCheck():
            same = _same(obs.output, check.value)
            return ("pass", "equal") if same else ("fail", "not equal")
        case FieldEqualsCheck():
            present, value = _walk(obs.output, check.field)
            if not present:
                return "fail", "path not found"
            return ("pass", "equal") if _same(value, check.value) else ("fail", "not equal")
        case SchemaCheck():
            if check_schema(check.json_schema):
                return "invalid", "the schema uses something the offline checker does not support"
            problems = validate(check.json_schema, obs.output)
            if any(problem.code != "E_VALUE" for problem in problems):
                return "invalid", "the schema could not be evaluated"
            return ("fail", "output does not match the schema") if problems else ("pass", "valid")
        case ToolCalledCheck():
            n = _count(obs, check.tool)
            ok = n >= check.min and (check.max is None or n <= check.max)
            return ("pass" if ok else "fail"), f"{n} finished call(s)"
        case ToolNotCalledCheck():
            n = _count(obs, check.tool)
            return ("pass" if n == 0 else "fail"), f"{n} finished call(s)"
        case MaxToolCallsCheck():
            n = len(obs.tool_calls)
            return ("pass" if n <= check.max else "fail"), f"{n} finished call(s)"
        case _:
            assert isinstance(check, ReviewCheck)
            if not obs.reviewed:
                return "indeterminate", "the reviewer did not run"
            answer = obs.review.get(check.criterion)
            if answer is None:
                return "indeterminate", "the reviewer had no usable answer"
            return ("pass", "reviewer: yes") if answer else ("fail", "reviewer: no")


def grade_check(check: Check, obs: Observation) -> tuple[Verdict, str]:
    """One verdict and a short detail that never echoes the output."""
    try:
        verdict, detail = _grade(check, obs)
    except FlowError:
        return "invalid", "the output could not be compared"
    return verdict, detail[:_DETAIL_MAX]


def grade_case(
    case: EvalCase, trial: int, run_id: str, obs: Observation, *, model_graded: str
) -> CaseOutcome:
    """Grade every check of one trial. Model-judged checks are scored only in ``score`` mode."""
    results: list[CheckResult] = []
    for index, check in enumerate(case.checks):
        if obs.status == "completed":
            verdict, detail = grade_check(check, obs)
        elif obs.status == "waiting":
            verdict, detail = "indeterminate", "the run is waiting; the harness never answers"
        elif obs.status == "failed":
            # Deliberately conservative: a failed run scores 0 so a candidate with transient
            # failures is not adopted (`more_run_failures` also guards it). Not a bug.
            verdict, detail = "fail", "the run failed"
        else:
            verdict, detail = "invalid", "the run ended in an unknown state"
        scored = model_graded == "score" or not isinstance(check, ReviewCheck)
        results.append(CheckResult(index, check.type, verdict, detail, check.weight, scored))
    return CaseOutcome(case.id, trial, run_id, obs.status, tuple(results), obs.status == "failed")


def _trial_score(outcome: CaseOutcome) -> Fraction | None:
    scored = [r for r in outcome.results if r.scored]
    total = sum(r.weight for r in scored)
    if total == 0:
        return None
    return Fraction(sum(r.weight for r in scored if r.verdict == "pass"), total)


def case_score(outcomes: Sequence[CaseOutcome]) -> Fraction | None:
    """The mean of the trial scores of one case, or None if it has no scored check."""
    scores = [s for s in (_trial_score(o) for o in outcomes) if s is not None]
    if not scores:
        return None
    return sum(scores, Fraction(0)) / len(scores)


@dataclass(frozen=True)
class SplitScore:
    score: Fraction | None
    cases: int
    counts: Mapping[str, int]
    run_failed: int
    must_passing: frozenset[str]
    valid: bool


def split_score(cases: Sequence[EvalCase], outcomes: Sequence[CaseOutcome]) -> SplitScore:
    """The mean of the case scores. Any ``invalid`` verdict makes the split invalid."""
    counts: dict[str, int] = dict.fromkeys(VERDICTS, 0)
    for outcome in outcomes:
        for result in outcome.results:
            counts[result.verdict] += 1
    scores: list[Fraction] = []
    must: set[str] = set()
    for case in cases:
        trials = [o for o in outcomes if o.case_id == case.id]
        score = case_score(trials)
        if score is None:
            continue
        scores.append(score)
        scored = [r for o in trials for r in o.results if r.scored]
        if case.must_pass and all(r.verdict == "pass" for r in scored):
            must.add(case.id)
    mean = sum(scores, Fraction(0)) / len(scores) if scores else None
    return SplitScore(
        score=mean,
        cases=len(scores),
        counts=counts,
        run_failed=sum(o.run_failed for o in outcomes),
        must_passing=frozenset(must),
        valid=counts["invalid"] == 0,
    )


def fraction_text(value: Fraction | None) -> str:
    """For people only: ``3/4 (0.75)``. Decisions use the fraction itself."""
    if value is None:
        return "n/a"
    decimal = format(Decimal(value.numerator) / Decimal(value.denominator), ".4f")
    return f"{value.numerator}/{value.denominator} ({decimal.rstrip('0').rstrip('.')})"


def outcome_to_json(outcome: CaseOutcome) -> dict[str, JsonValue]:
    """The saved form of one graded trial."""
    return {
        "case": outcome.case_id,
        "trial": outcome.trial,
        "run": outcome.run_id,
        "status": outcome.status,
        "run_failed": outcome.run_failed,
        "results": [
            {
                "index": r.index,
                "type": r.type,
                "verdict": r.verdict,
                "detail": r.detail,
                "weight": r.weight,
                "scored": r.scored,
            }
            for r in outcome.results
        ],
    }


def _obj(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    return value


def _int(value: JsonValue) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("expected an integer")
    return value


def _list(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        raise ValueError("expected a list")
    return value


def _verdict(value: JsonValue) -> Verdict:
    for known in VERDICTS:
        if value == known:
            return known
    raise ValueError("unknown verdict")


def outcome_from_json(data: JsonValue) -> CaseOutcome:
    """Read a saved trial back. Anything malformed raises ``ValueError``."""
    try:
        top = _obj(data)
        results = []
        for item in _list(top["results"]):
            r = _obj(item)
            results.append(
                CheckResult(
                    _int(r["index"]),
                    str(r["type"]),
                    _verdict(r["verdict"]),
                    str(r["detail"]),
                    _int(r["weight"]),
                    bool(r["scored"]),
                )
            )
        return CaseOutcome(
            str(top["case"]),
            _int(top["trial"]),
            str(top["run"]),
            str(top["status"]),
            tuple(results),
            bool(top["run_failed"]),
        )
    except KeyError as exc:
        raise ValueError("a saved case outcome is malformed") from exc


def split_to_json(split: SplitScore) -> dict[str, JsonValue]:
    """The saved form of a split score. Fractions are saved as ``n/d`` text."""
    return {
        "score": None
        if split.score is None
        else f"{split.score.numerator}/{split.score.denominator}",
        "cases": split.cases,
        "counts": dict(split.counts),
        "run_failed": split.run_failed,
        "must_passing": [*sorted(split.must_passing)],
        "valid": split.valid,
    }


def split_from_json(data: JsonValue) -> SplitScore:
    try:
        top = _obj(data)
        raw = top["score"]
        return SplitScore(
            None if raw is None else Fraction(str(raw)),
            _int(top["cases"]),
            {str(k): _int(v) for k, v in _obj(top["counts"]).items()},
            _int(top["run_failed"]),
            frozenset(str(x) for x in _list(top["must_passing"])),
            bool(top["valid"]),
        )
    except KeyError as exc:
        raise ValueError("a saved split score is malformed") from exc


def describe_check(check: Check) -> str:
    """A short, readable name for a check, for reports and the proposer's failure list."""
    match check:
        case ContainsCheck() | NotContainsCheck():
            return f"{check.type} {check.text!r}"
        case EqualsCheck():
            return "equals"
        case FieldEqualsCheck():
            return f"field_equals {check.field}"
        case SchemaCheck():
            return "matches_schema"
        case ToolCalledCheck() | ToolNotCalledCheck():
            return f"{check.type} {check.tool}"
        case MaxToolCallsCheck():
            return f"max_tool_calls {check.max}"
        case _:
            assert isinstance(check, ReviewCheck)
            return f"review {check.criterion!r}"
