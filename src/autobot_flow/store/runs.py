"""Save runs in one local SQLite file, so they can pause and resume."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

from pydantic import JsonValue

from autobot_flow.adapters.base import Message
from autobot_flow.spec.values import digest

__all__ = [
    "CallRecord",
    "IndexRecord",
    "Item",
    "JournalEntry",
    "RunRecord",
    "RunStore",
    "RunSummary",
    "StepRecord",
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, status TEXT NOT NULL,
  config TEXT NOT NULL, plan TEXT NOT NULL, inputs TEXT NOT NULL,
  usage TEXT NOT NULL DEFAULT '{}', review TEXT);
CREATE TABLE IF NOT EXISTS steps (
  run TEXT, id TEXT, status TEXT NOT NULL, output TEXT, error TEXT,
  messages TEXT NOT NULL DEFAULT '[]', PRIMARY KEY (run, id));
CREATE TABLE IF NOT EXISTS calls (
  run TEXT, step TEXT, idx INTEGER, tool TEXT, arguments TEXT, result TEXT,
  PRIMARY KEY (run, step, idx));
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY, run TEXT, step TEXT, idx INTEGER, kind TEXT, prompt TEXT,
  details TEXT, answer TEXT, UNIQUE (run, step, idx, kind));
CREATE TABLE IF NOT EXISTS indexes (
  run TEXT, source TEXT, status TEXT NOT NULL, retriever TEXT NOT NULL,
  remote INTEGER NOT NULL DEFAULT 0, sha256 TEXT, file TEXT, files INTEGER, chunks INTEGER,
  bytes INTEGER, PRIMARY KEY (run, source));
CREATE TABLE IF NOT EXISTS sandbox_events (
  run TEXT, step TEXT, idx INTEGER, seq INTEGER, phase TEXT NOT NULL, data TEXT NOT NULL,
  created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (run, step, idx, seq));
CREATE TABLE IF NOT EXISTS submissions (
  key TEXT PRIMARY KEY, run TEXT, inputs_digest TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS journal (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP,
  kind TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '', detail TEXT);
"""
_SANDBOX_PHASES = ("planned", "outcome")
_CHOICES = {"approval": ("approve", "deny"), "uncertain": ("done", "retry")}


@dataclass(frozen=True)
class RunRecord:
    id: str
    created: str
    status: str
    config: str
    plan: str
    inputs: dict[str, JsonValue]
    usage: dict[str, JsonValue]
    review: JsonValue


@dataclass(frozen=True)
class StepRecord:
    id: str
    status: str
    output: JsonValue
    error: str


@dataclass(frozen=True)
class CallRecord:
    """``result`` is None if the call started but its result was never saved."""

    result: str | None


@dataclass(frozen=True)
class Item:
    """Something the user needs to approve, answer or resolve."""

    id: str
    run: str
    step: str
    kind: str
    prompt: str
    details: JsonValue
    answer: str | None


@dataclass(frozen=True)
class IndexRecord:
    """A knowledge index for one source of one run. ``building`` rows have no digest yet."""

    run: str
    source: str
    status: str
    retriever: str
    remote: bool
    sha256: str | None
    file: str | None
    files: int | None
    chunks: int | None
    bytes: int | None


@dataclass(frozen=True)
class RunSummary:
    """A run without its config, plan or inputs."""

    id: str
    created: str
    status: str


@dataclass(frozen=True)
class JournalEntry:
    """One service event. Details never hold inputs, arguments, free text or tokens."""

    id: int
    run: str
    at: str
    kind: str
    actor: str
    detail: JsonValue


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _canonical_text(text: str) -> str:
    return _canonical(json.loads(text))


class RunStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        ignore = path.parent / ".gitignore"
        if path.parent.name == ".autobot-flow" and not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        with self._db() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(
        self, config: str, plan: str, inputs: dict[str, JsonValue], steps: Sequence[str]
    ) -> str:
        run = uuid.uuid4().hex[:10]
        with self._db() as db:
            db.execute(
                "INSERT INTO runs (id, status, config, plan, inputs) "
                "VALUES (?, 'running', ?, ?, ?)",
                (run, config, plan, _dump(inputs)),
            )
            db.executemany(
                "INSERT INTO steps (run, id, status) VALUES (?, ?, 'pending')",
                [(run, step) for step in steps],
            )
        return run

    def create_once(
        self,
        config: str,
        plan: str,
        inputs: dict[str, JsonValue],
        steps: Sequence[str],
        *,
        key: str,
        actor: str,
    ) -> tuple[str, bool]:
        """Create a run once per key. Returns the run id and whether it was just created."""
        run = uuid.uuid4().hex[:10]
        try:
            with self._db() as db:
                db.execute(
                    "INSERT INTO submissions (key, run, inputs_digest) VALUES (?, ?, ?)",
                    (key, run, digest(inputs)),
                )
                db.execute(
                    "INSERT INTO runs (id, status, config, plan, inputs) "
                    "VALUES (?, 'running', ?, ?, ?)",
                    (run, config, plan, _dump(inputs)),
                )
                db.executemany(
                    "INSERT INTO steps (run, id, status) VALUES (?, ?, 'pending')",
                    [(run, step) for step in steps],
                )
                db.execute(
                    "INSERT INTO journal (run, kind, actor) VALUES (?, 'submitted', ?)",
                    (run, actor),
                )
        except sqlite3.IntegrityError:
            with self._db() as db:
                row = db.execute("SELECT run FROM submissions WHERE key = ?", (key,)).fetchone()
            return str(row["run"]), False
        return run, True

    def submission_digest(self, key: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT inputs_digest FROM submissions WHERE key = ?", (key,)
            ).fetchone()
        return None if row is None else str(row["inputs_digest"])

    def log(self, run: str, kind: str, actor: str = "", detail: JsonValue = None) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO journal (run, kind, actor, detail) VALUES (?, ?, ?, ?)",
                (run, kind, actor, _dump(detail)),
            )

    def journal(self, run: str) -> list[JournalEntry]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM journal WHERE run = ? ORDER BY id", (run,)).fetchall()
        return [
            JournalEntry(
                row["id"],
                row["run"],
                row["at"],
                row["kind"],
                row["actor"],
                json.loads(row["detail"]) if row["detail"] else None,
            )
            for row in rows
        ]

    def summaries(self, limit: int = 50) -> list[RunSummary]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, created, status FROM runs ORDER BY created DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [RunSummary(row["id"], row["created"], row["status"]) for row in rows]

    def resumable(self) -> list[str]:
        """Runs that are running (or stopped before saving their status), or waiting with no
        open item left."""
        with self._db() as db:
            rows = db.execute(
                "SELECT id FROM runs WHERE status = 'running' OR (status = 'waiting' AND "
                "NOT EXISTS (SELECT 1 FROM items WHERE run = runs.id AND answer IS NULL)) "
                "ORDER BY rowid"
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def claims_since_progress(self, run: str) -> int:
        """Count ``claimed`` entries after the latest ``finished`` or ``resumed`` entry."""
        with self._db() as db:
            row = db.execute(
                "SELECT COUNT(*) AS n FROM journal WHERE run = ? AND kind = 'claimed' AND id > "
                "COALESCE((SELECT MAX(id) FROM journal WHERE run = ? "
                "AND kind IN ('finished', 'resumed')), 0)",
                (run, run),
            ).fetchone()
        return int(row["n"])

    def runs(self) -> list[RunRecord]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM runs ORDER BY created DESC, rowid DESC").fetchall()
        return [self._run(row) for row in rows]

    def run(self, run: str) -> RunRecord:
        with self._db() as db:
            row = db.execute("SELECT * FROM runs WHERE id = ?", (run,)).fetchone()
        if row is None:
            raise KeyError(f"no run named {run!r}")
        return self._run(row)

    @staticmethod
    def _run(row: Any) -> RunRecord:
        return RunRecord(
            id=row["id"],
            created=row["created"],
            status=row["status"],
            config=row["config"],
            plan=row["plan"],
            inputs=json.loads(row["inputs"]),
            usage=json.loads(row["usage"]),
            review=json.loads(row["review"]) if row["review"] else None,
        )

    def finish(self, run: str, status: str, review: JsonValue = None) -> None:
        with self._db() as db:
            saved = _dump(review) if review is not None else None
            db.execute(
                "UPDATE runs SET status = ?, review = COALESCE(?, review) WHERE id = ?",
                (status, saved, run),
            )

    def save_usage(self, run: str, usage: dict[str, JsonValue]) -> None:
        with self._db() as db:
            db.execute("UPDATE runs SET usage = ? WHERE id = ?", (_dump(usage), run))

    def steps(self, run: str) -> dict[str, StepRecord]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM steps WHERE run = ?", (run,)).fetchall()
        return {
            row["id"]: StepRecord(
                row["id"],
                row["status"],
                json.loads(row["output"]) if row["output"] is not None else None,
                row["error"] or "",
            )
            for row in rows
        }

    def set_step(
        self, run: str, step: str, status: str, output: JsonValue = None, error: str = ""
    ) -> None:
        saved = _dump(output) if status == "done" else None
        with self._db() as db:
            db.execute(
                "UPDATE steps SET status = ?, output = ?, error = ? WHERE run = ? AND id = ?",
                (status, saved, error, run, step),
            )

    def messages(self, run: str, step: str) -> list[Message]:
        with self._db() as db:
            row = db.execute(
                "SELECT messages FROM steps WHERE run = ? AND id = ?", (run, step)
            ).fetchone()
        return [Message(**message) for message in json.loads(row["messages"])]

    def save_messages(self, run: str, step: str, messages: Sequence[Message]) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE steps SET messages = ? WHERE run = ? AND id = ?",
                (_dump([asdict(message) for message in messages]), run, step),
            )

    def call(self, run: str, step: str, index: int) -> CallRecord | None:
        with self._db() as db:
            row = db.execute(
                "SELECT result FROM calls WHERE run = ? AND step = ? AND idx = ?",
                (run, step, index),
            ).fetchone()
        return CallRecord(row["result"]) if row else None

    def start_call(self, run: str, step: str, index: int, tool: str, arguments: JsonValue) -> bool:
        """Save a call before making it. Returns False if it was already started."""
        with self._db() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO calls (run, step, idx, tool, arguments) "
                "VALUES (?, ?, ?, ?, ?)",
                (run, step, index, tool, _dump(arguments)),
            )
            return cursor.rowcount == 1

    def forget_call(self, run: str, step: str, index: int) -> None:
        """Clear an unfinished call, and any answer about it, so it can be made again."""
        with self._db() as db:
            key = (run, step, index)
            db.execute(
                "DELETE FROM calls WHERE run = ? AND step = ? AND idx = ? AND result IS NULL", key
            )
            db.execute(
                "DELETE FROM items WHERE run = ? AND step = ? AND idx = ? AND kind = 'uncertain'",
                key,
            )

    def external_index(self, run: str, step: str, tool: str, arguments: JsonValue) -> int:
        """The call index for a request that arrives from outside the runner.

        In order: an unfinished call with the same tool and arguments; else an approval for the
        same tool and arguments that has no call yet; else the next free index. A finished call
        is never matched, so the same request made again is a new invocation.
        """
        wanted = _canonical(arguments)
        with self._db() as db:
            calls = db.execute(
                "SELECT idx, tool, arguments, result FROM calls "
                "WHERE run = ? AND step = ? ORDER BY idx",
                (run, step),
            ).fetchall()
            items = db.execute(
                "SELECT idx, kind, details FROM items WHERE run = ? AND step = ? ORDER BY idx",
                (run, step),
            ).fetchall()
        for row in calls:
            if (
                row["result"] is None
                and row["tool"] == tool
                and _canonical_text(row["arguments"]) == wanted
            ):
                return int(row["idx"])
        started = {row["idx"] for row in calls}
        for row in items:
            if row["kind"] != "approval" or row["idx"] in started:
                continue
            details = json.loads(row["details"])
            if (
                isinstance(details, dict)
                and details.get("tool") == tool
                and _canonical(details.get("arguments")) == wanted
            ):
                return int(row["idx"])
        used = [row["idx"] for row in calls] + [row["idx"] for row in items]
        return max(used) + 1 if used else 0

    def finish_call(self, run: str, step: str, index: int, result: str) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE calls SET result = ? WHERE run = ? AND step = ? AND idx = ?",
                (result, run, step, index),
            )

    def record_sandbox(self, run: str, step: str, index: int, phase: str, data: JsonValue) -> None:
        """Append a sandbox event for one call. Rows are never changed or deleted."""
        if phase not in _SANDBOX_PHASES:
            raise ValueError(f"phase must be one of: {', '.join(_SANDBOX_PHASES)}")
        with self._db() as db:
            db.execute(
                "INSERT INTO sandbox_events (run, step, idx, seq, phase, data) VALUES (?, ?, ?, "
                "(SELECT COALESCE(MAX(seq), 0) + 1 FROM sandbox_events "
                "WHERE run = ? AND step = ? AND idx = ?), ?, ?)",
                (run, step, index, run, step, index, phase, _dump(data)),
            )

    def sandbox_events(self, run: str, step: str | None = None) -> list[dict[str, JsonValue]]:
        """Sandbox events in the order they were saved, for a run or one step of it."""
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM sandbox_events WHERE run = ? AND (? IS NULL OR step = ?) "
                "ORDER BY rowid",
                (run, step, step),
            ).fetchall()
        return [
            {
                "step": row["step"],
                "idx": row["idx"],
                "seq": row["seq"],
                "phase": row["phase"],
                "data": json.loads(row["data"]),
                "created": row["created"],
            }
            for row in rows
        ]

    def tool_results(self, run: str, limit: int = 10_000) -> list[dict[str, JsonValue]]:
        """Finished tool calls. Each result is cut to ``limit`` characters."""
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM calls WHERE run = ? AND result IS NOT NULL ORDER BY rowid", (run,)
            ).fetchall()
        return [
            {
                "step": row["step"],
                "tool": row["tool"],
                "arguments": json.loads(row["arguments"]),
                "result": row["result"][:limit],
                "result_was_cut": len(row["result"]) > limit,
            }
            for row in rows
        ]

    def item(
        self, run: str, step: str, index: int, kind: str, prompt: str, details: JsonValue = None
    ) -> Item:
        """Return the matching item, or create it."""
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO items (id, run, step, idx, kind, prompt, details) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uuid.uuid4().hex[:8], run, step, index, kind, prompt, _dump(details)),
            )
            row = db.execute(
                "SELECT * FROM items WHERE run = ? AND step = ? AND idx = ? AND kind = ?",
                (run, step, index, kind),
            ).fetchone()
        return self._item(row)

    def open_items(self, run: str | None = None) -> list[Item]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM items WHERE answer IS NULL AND (? IS NULL OR run = ?) "
                "ORDER BY rowid",
                (run, run),
            ).fetchall()
        return [self._item(row) for row in rows]

    @staticmethod
    def _item(row: Any) -> Item:
        return Item(
            row["id"],
            row["run"],
            row["step"],
            row["kind"],
            row["prompt"],
            cast("JsonValue", json.loads(row["details"])),
            row["answer"],
        )

    def answer(self, item: str, answer: str, actor: str | None = None) -> Item:
        """Answer an open item once. With an actor, the answer is also journaled."""
        with self._db() as db:
            row = db.execute("SELECT * FROM items WHERE id = ?", (item,)).fetchone()
            if row is None:
                raise KeyError(f"no item named {item!r}")
            choices = _CHOICES.get(row["kind"])
            if choices and answer not in choices:
                raise ValueError(f"answer this with one of: {', '.join(choices)}")
            if not answer.strip():
                raise ValueError("the answer can't be empty")
            changed = db.execute(
                "UPDATE items SET answer = ? WHERE id = ? AND answer IS NULL", (answer, item)
            ).rowcount
            if not changed:
                raise ValueError("this was already answered")
            row = db.execute("SELECT * FROM items WHERE id = ?", (item,)).fetchone()
            if actor is not None:
                detail: dict[str, JsonValue] = {"item": item, "kind": row["kind"]}
                if choices:
                    detail["choice"] = answer
                else:
                    detail["length"] = len(answer)
                db.execute(
                    "INSERT INTO journal (run, kind, actor, detail) VALUES (?, 'answered', ?, ?)",
                    (row["run"], actor, _dump(detail)),
                )
        return self._item(row)

    def workspace(self, run: str) -> Path:
        """The folder for a run's own files. It's derived, not created."""
        return self.path.parent / "runs" / run

    def start_index(self, run: str, source: str, retriever: str, remote: bool) -> None:
        """Record that an index is about to be built. Do this before writing or sending anything."""
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO indexes (run, source, status, retriever, remote) "
                "VALUES (?, ?, 'building', ?, ?)",
                (run, source, retriever, int(remote)),
            )

    def finish_index(
        self, run: str, source: str, *, sha256: str, file: str, files: int, chunks: int, bytes: int
    ) -> None:
        with self._db() as db:
            changed = db.execute(
                "UPDATE indexes SET status = 'ready', sha256 = ?, file = ?, files = ?, "
                "chunks = ?, bytes = ? WHERE run = ? AND source = ? AND status = 'building'",
                (sha256, file, files, chunks, bytes, run, source),
            ).rowcount
        if not changed:
            raise KeyError(f"no index is being built for {source!r}")

    def index(self, run: str, source: str) -> IndexRecord | None:
        with self._db() as db:
            row = db.execute(
                "SELECT * FROM indexes WHERE run = ? AND source = ?", (run, source)
            ).fetchone()
        return None if row is None else self._index(row)

    def indexes(self, run: str) -> list[IndexRecord]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM indexes WHERE run = ? ORDER BY source", (run,)
            ).fetchall()
        return [self._index(row) for row in rows]

    @staticmethod
    def _index(row: Any) -> IndexRecord:
        return IndexRecord(
            row["run"],
            row["source"],
            row["status"],
            row["retriever"],
            bool(row["remote"]),
            row["sha256"],
            row["file"],
            row["files"],
            row["chunks"],
            row["bytes"],
        )
