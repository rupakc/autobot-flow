"""The bounded, recorded hill climb over author-marked tunable plan fields.

Models propose; deterministic code validates, authorizes, records and decides. Every transition is
saved before the next one starts. This is a greedy local search: it can stop at a local optimum.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from pydantic import JsonValue, ValidationError

from autobot_flow.adapters.base import Message, Model, ModelError
from autobot_flow.app.evalrun import (
    EvalEnv,
    EvalOptions,
    Usage,
    make_env,
    preflight,
    score_split,
    session_digests,
)
from autobot_flow.app.workflow import Workflow
from autobot_flow.evals.climb import (
    LOCAL_SEARCH_NOTE,
    FailureView,
    HistoryView,
    Spent,
    Standing,
    budget_reached,
    build_prompt,
    decide,
    pick_target,
    public_code,
    screen,
    stop_reason,
)
from autobot_flow.evals.scoring import (
    CaseOutcome,
    SplitScore,
    describe_check,
    outcome_from_json,
    split_from_json,
    split_to_json,
)
from autobot_flow.evals.tunables import (
    GuardError,
    apply_value,
    assert_only_tunables_changed,
    read_value,
    tunable_id,
    validate_value,
)
from autobot_flow.evals.validate import check_suite
from autobot_flow.harness.replies import parse_object
from autobot_flow.spec.evals import ClimbSettings, EvalSuite, Split, Tunable
from autobot_flow.spec.flow import FlowPlan
from autobot_flow.spec.values import FlowError, Problem, digest
from autobot_flow.store.evals import EvalStore, StepRow

__all__ = ["LOCAL_SEARCH_NOTE", "ClimbReport", "climb", "replay"]

DEV_ONLY_NOTE = "dev_only: nothing was held back, so the result may be overfitted to the dev cases"
EXPLORATORY_NOTE = "exploratory: accepted on model-judged scores that are not validated"


@dataclass(frozen=True)
class ClimbReport:
    session: str
    status: str
    stop_reason: str
    baseline: Standing
    best: Standing
    best_plan: FlowPlan
    steps: list[StepRow]
    spent: Spent
    holdout: dict[str, SplitScore] | None
    exploratory: bool
    note: str


class _BudgetReached(Exception):
    """The author's cap was reached while scoring a candidate."""


def _error(code: str, path: str, message: str) -> FlowError:
    return FlowError((Problem(code, path, message),))


@dataclass
class _Run:
    """The fixed inputs of one session plus the numbers that change as it goes."""

    workflow: Workflow
    suite: EvalSuite
    settings: ClimbSettings
    options: EvalOptions
    proposer: Model
    env: EvalEnv
    store: EvalStore
    session: str
    base_plan: FlowPlan
    digests: dict[str, str]
    spent: Spent = field(default_factory=Spent)
    step_before: Spent = field(default_factory=Spent)

    @property
    def tunables(self) -> list[Tunable]:
        return list(self.suite.tunable)


@dataclass
class _State:
    plan: FlowPlan
    standing: Standing
    failures: list[FailureView]
    since_gain: int = 0
    proposer_failures: int = 0
    iteration: int = 0
    baseline: Standing | None = None
    stop: str | None = None


def _usage_json(before: Spent, after: Spent) -> JsonValue:
    return {
        "model_calls": after.model_calls - before.model_calls,
        "tokens": after.tokens - before.tokens,
        "usd": str(after.usd - before.usd),
    }


def _precheck(
    workflow: Workflow, suite: EvalSuite, plan: FlowPlan, options: EvalOptions
) -> ClimbSettings:
    settings = suite.climb
    if settings is None:
        raise _error("E_EVAL_CLIMB", "climb", "the eval file has no climb section")
    if suite.model_graded == "score" and not settings.allow_exploratory_model_grader:
        message = "climbing on model-judged scores needs allow_exploratory_model_grader: true"
        raise _error("E_EVAL_EXPLORATORY", "climb", message)
    if not options.simulate and settings.max_model_calls is None:
        raise _error("E_EVAL_UNBOUNDED", "climb.max_model_calls", "a live climb needs a call cap")
    check_suite(
        suite,
        inputs=workflow.config.inputs,
        criteria=workflow.config.evaluation,
        plan=plan,
        model_keys=workflow._model_keys(),
    )
    workflow.check(plan)
    preflight(workflow, plan, suite, options)
    return settings


async def climb(
    workflow: Workflow,
    suite: EvalSuite,
    plan: FlowPlan,
    options: EvalOptions,
    proposer: Model,
    *,
    resume: str | None = None,
) -> ClimbReport:
    """Score the plan, then try one tunable change at a time, keeping only a clear gain.

    With ``resume`` the session continues from its saved state. A step whose proposer call or case
    run was started but not finished is marked interrupted and is never repeated.
    """
    settings = _precheck(workflow, suite, plan, options)
    if options.store_path is None and options.simulate:
        if resume is not None:
            message = "simulated sessions are not kept; give a store path to resume one"
            raise _error("E_EVAL_SESSION", "resume", message)
        with tempfile.TemporaryDirectory(prefix="autobot-flow-evals-") as folder:
            store = EvalStore(Path(folder) / "evals.db")
            return await _climb(store, workflow, suite, settings, plan, options, proposer, None)
    path = options.store_path or workflow.root / ".autobot-flow" / "evals.db"
    store = EvalStore(path)
    return await _climb(store, workflow, suite, settings, plan, options, proposer, resume)


async def _climb(
    store: EvalStore,
    workflow: Workflow,
    suite: EvalSuite,
    settings: ClimbSettings,
    plan: FlowPlan,
    options: EvalOptions,
    proposer: Model,
    resume: str | None,
) -> ClimbReport:
    pending: StepRow | None = None
    state: _State | None
    if resume is not None:
        run, state, pending = _resume(
            store, workflow, suite, settings, plan, options, proposer, resume
        )
    else:
        digests = session_digests(workflow, suite, plan)
        session = store.create_session(
            {
                "simulate": options.simulate,
                "model_graded": suite.model_graded,
                "climb": settings.model_dump(mode="json"),
                "tunable": [item.model_dump(mode="json") for item in suite.tunable],
            },
            digests,
            plan.model_dump_json(),
        )
        run = _Run(
            workflow, suite, settings, options, proposer, make_env(workflow, options),
            store, session, plan, digests,
        )  # fmt: skip
        state = None
    try:
        if state is None:
            state = await _baseline(run)
        if state.stop is None:
            if pending is not None:
                await _continue(run, state, pending)
            await _loop(run, state)
    except GuardError as exc:
        store.finish_session(run.session, "error", exc.code, "")
        raise
    assert state is not None
    holdout: dict[str, SplitScore] | None = None
    if state.stop not in ("baseline_invalid", "proposer_failing"):
        holdout = await _holdout(run, state)
    return _finish(run, state, holdout)


def _before_run(run: _Run, *, capped: bool) -> None:
    """The checks made before every case run: the config is unchanged and the cap is not hit."""
    if digest(run.workflow.config.model_dump(mode="json")) != run.digests["config"]:
        raise GuardError("E_EVAL_FROZEN", "the config changed during the session")
    if capped and budget_reached(run.settings, run.spent):
        raise _BudgetReached


def _add_spent(run: _Run, used: Usage) -> None:
    run.spent = run.spent + used


async def _score(
    run: _Run, plan: FlowPlan, split: Split, step: int, *, capped: bool
) -> tuple[SplitScore, list[CaseOutcome]]:
    score, outcomes, _ = await score_split(
        run.workflow,
        plan,
        run.suite,
        split,
        store=run.store,
        session=run.session,
        step=step,
        env=run.env,
        trials=run.settings.trials,
        seed=run.settings.seed,
        before_run=lambda: _before_run(run, capped=capped),
        after_run=lambda used: _add_spent(run, used),
    )
    return score, outcomes


def _usable(split: SplitScore | None) -> bool:
    return split is not None and split.valid and split.score is not None


def _failure_views(run: _Run, plan: FlowPlan, outcomes: Sequence[CaseOutcome]) -> list[FailureView]:
    """Failing checks of the current plan on dev cases only. Never validation or holdout."""
    cases = {case.id: case for case in run.suite.cases if case.split == "dev"}
    views: list[FailureView] = []
    for outcome in outcomes:
        failed = tuple(
            describe_check(cases[outcome.case_id].checks[r.index])
            for r in outcome.results
            if r.scored and r.verdict in ("fail", "indeterminate")
        )
        if not failed or outcome.case_id not in cases:
            continue
        steps = run.store.steps(outcome.run_id)
        output = steps[plan.result_step].output
        text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
        views.append(FailureView(outcome.case_id, cases[outcome.case_id].inputs, failed, text))
    return views


async def _baseline(run: _Run) -> _State:
    store = run.store
    store.add_step(run.session, 0, "scoring", "", None)
    plan = run.base_plan
    dev, dev_outcomes = await _score(run, plan, "dev", 0, capped=False)
    store.update_step(run.session, 0, dev=split_to_json(dev))
    validation: SplitScore | None = None
    if not run.settings.dev_only:
        validation, _ = await _score(run, plan, "validation", 0, capped=False)
        store.update_step(run.session, 0, validation=split_to_json(validation))
    standing = Standing(dev, validation)
    ok = _usable(dev) and (run.settings.dev_only or _usable(validation))
    state = _State(plan, standing, _failure_views(run, plan, dev_outcomes), baseline=standing)
    store.update_step(
        run.session,
        0,
        state="baseline" if ok else "rejected",
        code="baseline" if ok else "baseline_invalid",
        usage=_usage_json(Spent(), run.spent),
    )
    if not ok:
        state.stop = "baseline_invalid"
    return state


def _history(run: _Run) -> list[HistoryView]:
    return [
        HistoryView(row.idx, row.tunable, public_code(row.code))
        for row in run.store.eval_steps(run.session)
        if row.idx > 0 and row.code
    ]


async def _loop(run: _Run, state: _State) -> None:
    while True:
        state.stop = stop_reason(
            run.settings,
            iteration=state.iteration,
            since_gain=state.since_gain,
            spent=run.spent,
            best=state.standing,
            proposer_failures=state.proposer_failures,
        )
        if state.stop is not None:
            return
        state.iteration += 1
        before = state.plan
        await _step(run, state, state.iteration)
        _count(state, before)


def _count(state: _State, before: FlowPlan) -> None:
    """Patience counts every try in a row that did not change the plan."""
    state.since_gain = 0 if state.plan is not before else state.since_gain + 1


def _reject(run: _Run, idx: int, code: str, reason: str) -> None:
    decision: JsonValue = {"accepted": False, "code": code, "reason": reason}
    run.store.update_step(
        run.session, idx, state="rejected", code=code, reason=reason, decision=decision
    )


async def _step(run: _Run, state: _State, idx: int) -> None:
    before = run.spent
    target = pick_target(run.settings.seed, idx, run.tunables)
    current = read_value(state.plan, target)
    prompt = build_prompt(run.workflow.config.goal, target, current, state.failures, _history(run))
    messages: list[JsonValue] = [
        {"role": "system", "content": prompt.system},
        {"role": "user", "content": prompt.user},
    ]
    run.store.add_step(run.session, idx, "proposing", tunable_id(target), messages)
    try:
        reply = await run.proposer.complete(
            [Message("system", prompt.system), Message("user", prompt.user)], json_output=True
        )
    except ModelError as exc:
        run.store.update_step(
            run.session, idx, state="proposer_failed", code="proposer_failed", reason=str(exc)
        )
        state.proposer_failures += 1
        return
    state.proposer_failures = 0
    run.spent = run.spent + Spent(
        1, (reply.input_tokens or 0) + (reply.output_tokens or 0), reply.cost_usd or Decimal(0)
    )
    run.store.update_step(
        run.session, idx, state="proposed", reply=reply.text, usage=_usage_json(before, run.spent)
    )
    await _consider(run, state, idx, target, reply.text, before)


async def _consider(
    run: _Run, state: _State, idx: int, target: Tunable, reply: str, before: Spent
) -> None:
    """Everything after the reply is saved: parse, guard, check, duplicate test and score."""
    current = read_value(state.plan, target)
    try:
        value = validate_value(parse_object(reply), target, current)
    except ValueError as exc:
        return _reject(run, idx, "bad_proposal", str(exc))
    except GuardError as exc:
        return _reject(run, idx, "bad_proposal", exc.message)
    try:
        candidate = apply_value(state.plan, target, value)
    except ValidationError:
        return _reject(run, idx, "invalid_plan", "the candidate is not a valid plan")
    try:
        assert_only_tunables_changed(run.base_plan, candidate, run.tunables)
    except GuardError as exc:
        _reject(run, idx, "guard_violation", exc.message)
        raise
    try:
        run.workflow.check(candidate)
    except FlowError as exc:
        return _reject(run, idx, "invalid_plan", str(exc))
    candidate_digest = digest(candidate.model_dump(mode="json"))
    seen = {digest(run.base_plan.model_dump(mode="json"))} | {
        row.candidate_digest for row in run.store.eval_steps(run.session) if row.candidate_digest
    }
    if candidate_digest in seen:
        return _reject(run, idx, "duplicate", "this exact plan was already tried in this session")
    run.store.update_step(
        run.session,
        idx,
        state="scoring",
        value=value,
        candidate_plan=candidate.model_dump_json(),
        candidate_digest=candidate_digest,
    )
    await _score_and_decide(run, state, idx, candidate, before)


async def _score_and_decide(
    run: _Run, state: _State, idx: int, candidate: FlowPlan, before: Spent
) -> None:
    store, settings = run.store, run.settings
    try:
        dev, dev_outcomes = await _score(run, candidate, "dev", idx, capped=True)
        store.update_step(run.session, idx, dev=split_to_json(dev))
        early = screen(state.standing, dev)
        if early is not None:
            return _record(run, idx, early.code, early.reason, before)
        validation: SplitScore | None = None
        if not settings.dev_only:
            validation, _ = await _score(run, candidate, "validation", idx, capped=True)
            store.update_step(run.session, idx, validation=split_to_json(validation))
    except _BudgetReached:
        store.update_step(
            run.session,
            idx,
            state="interrupted",
            code="budget",
            reason="the cap was reached while scoring; the candidate was not accepted",
            usage=_usage_json(before, run.spent),
        )
        return
    standing = Standing(dev, validation)
    decision = decide(state.standing, standing, settings)
    _record(run, idx, decision.code, decision.reason, before, accepted=decision.accepted)
    if decision.accepted:
        state.plan, state.standing = candidate, standing
        state.failures = _failure_views(run, candidate, dev_outcomes)


def _record(
    run: _Run, idx: int, code: str, reason: str, before: Spent, *, accepted: bool = False
) -> None:
    decision: JsonValue = {"accepted": accepted, "code": code, "reason": reason}
    run.store.update_step(
        run.session,
        idx,
        state="accepted" if accepted else "rejected",
        code=code,
        reason=reason,
        decision=decision,
        usage=_usage_json(before, run.spent),
    )


async def _holdout(run: _Run, state: _State) -> dict[str, SplitScore] | None:
    """Score the holdout cases once for the base plan and once for the best plan.

    This runs after the loop and never feeds a decision. Finished runs of a resumed session are
    reused, so each is made once.
    """
    if not any(case.split == "holdout" for case in run.suite.cases):
        return None
    base, _ = await _score(run, run.base_plan, "holdout", 0, capped=False)
    best, _ = await _score(run, state.plan, "holdout", -1, capped=False)
    return {"baseline": base, "best": best}


def _finish(run: _Run, state: _State, holdout: dict[str, SplitScore] | None) -> ClimbReport:
    assert state.baseline is not None
    reason = state.stop or "iterations"
    status = "stopped" if reason == "baseline_invalid" else "finished"
    rows = run.store.eval_steps(run.session)
    run.store.finish_session(run.session, status, reason, state.plan.model_dump_json())
    exploratory = run.suite.model_graded == "score" and any(r.state == "accepted" for r in rows)
    notes = [DEV_ONLY_NOTE] if run.settings.dev_only else []
    if exploratory:
        notes.append(EXPLORATORY_NOTE)
    notes.append(LOCAL_SEARCH_NOTE)
    return ClimbReport(
        run.session,
        status,
        reason,
        state.baseline,
        state.standing,
        state.plan,
        rows,
        run.spent,
        holdout,
        exploratory,
        " ".join(notes),
    )


# --- resume and replay ------------------------------------------------------------------------


def _usage_from_json(value: JsonValue) -> Spent:
    if not isinstance(value, dict):
        return Spent()
    calls, tokens, usd = value.get("model_calls", 0), value.get("tokens", 0), value.get("usd", "0")
    return Spent(
        calls if isinstance(calls, int) else 0,
        tokens if isinstance(tokens, int) else 0,
        Decimal(str(usd)),
    )


def _runs_spent(store: EvalStore, session: str, step: int) -> Spent:
    """What the case runs of one step cost, read from the ordinary run records."""
    total = Spent()
    for row in store.case_runs(session, step):
        used = store.run(row.run_id).usage
        total = total + _usage_from_json(
            {"model_calls": used.get("model_calls", 0), "tokens": used.get("tokens", 0),
             "usd": used.get("usd", "0")}
        )  # fmt: skip
    return total


def _interrupt(store: EvalStore, session: str, row: StepRow, reason: str) -> None:
    spent = _usage_from_json(row.usage) + _runs_spent(store, session, row.idx)
    if row.state == "proposing":
        spent = Spent(model_calls=1)
    store.update_step(
        session,
        row.idx,
        state="interrupted",
        code="interrupted",
        reason=reason,
        usage=_usage_json(Spent(), spent),
    )


def _resume(
    store: EvalStore,
    workflow: Workflow,
    suite: EvalSuite,
    settings: ClimbSettings,
    plan: FlowPlan,
    options: EvalOptions,
    proposer: Model,
    session: str,
) -> tuple[_Run, _State, StepRow | None]:
    try:
        record = store.session(session)
    except KeyError:
        raise _error("E_EVAL_SESSION", "resume", "there is no session with this id") from None
    if session_digests(workflow, suite, plan) != record.digests:
        message = "the suite, config or base plan changed since this session started"
        raise _error("E_EVAL_CHANGED", "resume", message)
    rows = store.eval_steps(session)
    if not rows or rows[0].state not in ("baseline", "rejected"):
        message = "the baseline never finished; start a new session"
        raise _error("E_EVAL_SESSION", "resume", message)
    for row in rows[1:]:
        if row.state == "proposing":
            _interrupt(store, session, row, "the proposer call was interrupted; it is not repeated")
        elif row.state == "scoring" and any(
            r.state == "started" for r in store.case_runs(session, row.idx)
        ):
            _interrupt(store, session, row, "a case run was started but not finished; not repeated")
    rows = store.eval_steps(session)
    run = _Run(
        workflow, suite, settings, options, proposer, make_env(workflow, options),
        store, session, plan, record.digests,
    )  # fmt: skip
    first = rows[0]
    baseline = Standing(
        split_from_json(first.dev),
        None if first.validation is None else split_from_json(first.validation),
    )
    current, standing, accepted = plan, baseline, 0
    spent = _usage_from_json(first.usage)
    pending: StepRow | None = None
    for row in rows[1:]:
        if row.state in ("proposed", "scoring"):
            pending = row
            continue
        spent = spent + _usage_from_json(row.usage)
        if row.state == "accepted":
            assert row.candidate_plan is not None
            current = FlowPlan.model_validate_json(row.candidate_plan)
            assert_only_tunables_changed(plan, current, run.tunables)
            standing = Standing(
                split_from_json(row.dev),
                None if row.validation is None else split_from_json(row.validation),
            )
            accepted = row.idx
    before = spent
    if pending is not None:
        spent = spent + _usage_from_json(pending.usage) + _runs_spent(store, session, pending.idx)
    run.spent = spent
    run.step_before = before
    dev_ids = {case.id for case in suite.cases if case.split == "dev"}
    outcomes = [
        outcome_from_json(r.outcome)
        for r in store.case_runs(session, accepted)
        if r.state == "finished" and r.case in dev_ids
    ]
    failed = 0
    for row in reversed(rows[1:]):
        if row.code != "proposer_failed":
            break
        failed += 1
    state = _State(
        current,
        standing,
        _failure_views(run, current, outcomes),
        since_gain=sum(1 for row in rows[1:] if row.idx > accepted and row is not pending),
        proposer_failures=failed,
        iteration=rows[-1].idx,
        baseline=baseline,
        stop="baseline_invalid" if first.code == "baseline_invalid" else None,
    )
    return run, state, pending


async def _continue(run: _Run, state: _State, row: StepRow) -> None:
    """Finish a step whose reply (or candidate) was saved, without asking the model again."""
    matches = [t for t in run.tunables if tunable_id(t) == row.tunable]
    if len(matches) != 1:
        raise _error("E_EVAL_CHANGED", "resume", "a saved step names a field that is not tunable")
    before = state.plan
    if row.state == "proposed":
        assert row.reply is not None
        await _consider(run, state, row.idx, matches[0], row.reply, run.step_before)
    else:
        assert row.candidate_plan is not None
        candidate = FlowPlan.model_validate_json(row.candidate_plan)
        assert_only_tunables_changed(run.base_plan, candidate, run.tunables)
        await _score_and_decide(run, state, row.idx, candidate, run.step_before)
    _count(state, before)


def replay(store: EvalStore, session: str, suite: EvalSuite) -> list[tuple[int, str, str]]:
    """Recompute every score-based decision from the saved scores. No model is called.

    Returns ``(step, recorded_code, recomputed_code)`` for each step that was decided by scores.
    """
    settings = suite.climb
    if settings is None:
        raise _error("E_EVAL_CLIMB", "climb", "the eval file has no climb section")
    try:
        store.session(session)
    except KeyError:
        raise _error("E_EVAL_SESSION", "replay", "there is no session with this id") from None
    rows = store.eval_steps(session)
    first = rows[0]
    current = Standing(
        split_from_json(first.dev),
        None if first.validation is None else split_from_json(first.validation),
    )
    found: list[tuple[int, str, str]] = []
    for row in rows[1:]:
        if row.state not in ("accepted", "rejected") or row.dev is None:
            continue
        candidate = Standing(
            split_from_json(row.dev),
            None if row.validation is None else split_from_json(row.validation),
        )
        if row.validation is None and not settings.dev_only:
            early = screen(current, candidate.dev)
            again = early.code if early is not None else "not_rejected_at_screen"
        else:
            again = decide(current, candidate, settings).code
        found.append((row.idx, row.code or "", again))
        if again == "improved":
            current = candidate
    return found
