"""Save eval sessions, hill-climb steps and case runs in the same local SQLite file as runs.

Every write commits before it returns, so a crash never loses a step that already happened. Step
index 0 is the baseline.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from autobot_flow.store.runs import RunStore

__all__ = ["CaseRunRow", "EvalStore", "SessionRecord", "StepRow"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_sessions (
  id TEXT PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, status TEXT NOT NULL,
  stop_reason TEXT NOT NULL DEFAULT '', settings TEXT NOT NULL, digests TEXT NOT NULL,
  base_plan TEXT NOT NULL, best_plan TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS eval_steps (
  session TEXT, idx INTEGER, state TEXT NOT NULL, tunable TEXT NOT NULL,
  messages TEXT NOT NULL DEFAULT 'null', code TEXT, reply TEXT, value TEXT,
  candidate_plan TEXT, candidate_digest TEXT, dev TEXT, validation TEXT, decision TEXT,
  reason TEXT, usage TEXT, PRIMARY KEY (session, idx));
CREATE TABLE IF NOT EXISTS eval_case_runs (
  session TEXT, step INTEGER, "case" TEXT, trial INTEGER, run_id TEXT, state TEXT NOT NULL,
  outcome TEXT, PRIMARY KEY (session, step, "case", trial));
"""
_TEXT_FIELDS = {"state", "code", "reply", "value", "candidate_plan", "candidate_digest", "reason"}
_JSON_FIELDS = {"dev", "validation", "decision", "usage"}
ALLOWED_FIELDS = _TEXT_FIELDS | _JSON_FIELDS


@dataclass(frozen=True)
class SessionRecord:
    id: str
    created: str
    status: str
    stop_reason: str
    settings: dict[str, JsonValue]
    digests: dict[str, str]
    base_plan: str
    best_plan: str


@dataclass(frozen=True)
class StepRow:
    session: str
    idx: int
    state: str
    tunable: str
    messages: JsonValue
    code: str | None
    reply: str | None
    value: str | None
    candidate_plan: str | None
    candidate_digest: str | None
    dev: JsonValue
    validation: JsonValue
    decision: JsonValue
    reason: str | None
    usage: JsonValue


@dataclass(frozen=True)
class CaseRunRow:
    """``state`` is ``started`` or ``finished``. ``outcome`` is the graded result once finished."""

    session: str
    step: int
    case: str
    trial: int
    run_id: str
    state: str
    outcome: JsonValue


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load(text: str | None) -> JsonValue:
    return None if text is None else json.loads(text)


class EvalStore(RunStore):
    """A ``RunStore`` that also records eval sessions."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        with self._db() as db:
            db.executescript(_SCHEMA)

    # --- sessions -----------------------------------------------------------------------------

    def create_session(
        self, settings: dict[str, JsonValue], digests: dict[str, str], base_plan: str
    ) -> str:
        session = uuid.uuid4().hex[:10]
        with self._db() as db:
            db.execute(
                "INSERT INTO eval_sessions (id, status, settings, digests, base_plan) "
                "VALUES (?, 'running', ?, ?, ?)",
                (session, _dump(settings), _dump(digests), base_plan),
            )
        return session

    @staticmethod
    def _session(row: Any) -> SessionRecord:
        return SessionRecord(
            row["id"],
            row["created"],
            row["status"],
            row["stop_reason"],
            json.loads(row["settings"]),
            json.loads(row["digests"]),
            row["base_plan"],
            row["best_plan"],
        )

    def session(self, session: str) -> SessionRecord:
        with self._db() as db:
            row = db.execute("SELECT * FROM eval_sessions WHERE id = ?", (session,)).fetchone()
        if row is None:
            raise KeyError(f"no eval session named {session!r}")
        return self._session(row)

    def sessions(self) -> list[SessionRecord]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM eval_sessions ORDER BY created DESC, rowid DESC")
            return [self._session(row) for row in rows.fetchall()]

    def finish_session(self, session: str, status: str, stop_reason: str, best_plan: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE eval_sessions SET status = ?, stop_reason = ?, best_plan = ? WHERE id = ?",
                (status, stop_reason, best_plan, session),
            )

    # --- steps --------------------------------------------------------------------------------

    def add_step(
        self, session: str, idx: int, state: str, tunable: str, messages: JsonValue
    ) -> None:
        """Create the step. If it already exists the first row is kept."""
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO eval_steps (session, idx, state, tunable, messages) "
                "VALUES (?, ?, ?, ?, ?)",
                (session, idx, state, tunable, _dump(messages)),
            )

    def update_step(self, session: str, idx: int, **fields: JsonValue | str) -> None:
        unknown = set(fields) - ALLOWED_FIELDS
        if unknown:
            raise ValueError(f"cannot update: {', '.join(sorted(unknown))}")
        if not fields:
            return
        values = [_dump(v) if k in _JSON_FIELDS else v for k, v in fields.items()]
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self._db() as db:
            db.execute(
                f"UPDATE eval_steps SET {assignments} WHERE session = ? AND idx = ?",
                (*values, session, idx),
            )

    @staticmethod
    def _step(row: Any) -> StepRow:
        return StepRow(
            row["session"],
            row["idx"],
            row["state"],
            row["tunable"],
            _load(row["messages"]),
            row["code"],
            row["reply"],
            row["value"],
            row["candidate_plan"],
            row["candidate_digest"],
            _load(row["dev"]),
            _load(row["validation"]),
            _load(row["decision"]),
            row["reason"],
            _load(row["usage"]),
        )

    def eval_steps(self, session: str) -> list[StepRow]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM eval_steps WHERE session = ? ORDER BY idx", (session,)
            ).fetchall()
        return [self._step(row) for row in rows]

    # --- case runs ----------------------------------------------------------------------------

    def start_case_run(self, session: str, step: int, case: str, trial: int, run_id: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO eval_case_runs "
                "(session, step, \"case\", trial, run_id, state) VALUES (?, ?, ?, ?, ?, 'started')",
                (session, step, case, trial, run_id),
            )

    def finish_case_run(
        self, session: str, step: int, case: str, trial: int, outcome: JsonValue
    ) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE eval_case_runs SET state = 'finished', outcome = ? "
                'WHERE session = ? AND step = ? AND "case" = ? AND trial = ?',
                (_dump(outcome), session, step, case, trial),
            )

    def case_runs(self, session: str, step: int) -> list[CaseRunRow]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM eval_case_runs WHERE session = ? AND step = ? ORDER BY rowid",
                (session, step),
            ).fetchall()
        return [
            CaseRunRow(
                row["session"],
                row["step"],
                row["case"],
                row["trial"],
                row["run_id"],
                row["state"],
                _load(row["outcome"]),
            )
            for row in rows
        ]
