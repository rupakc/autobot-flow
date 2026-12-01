from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from autobot_flow.store.runs import RunStore


def make(tmp_path: Path) -> tuple[RunStore, str]:
    store = RunStore(tmp_path / ".autobot-flow" / "runs.db")
    return store, store.create("{}", "{}", {}, ["s"])


def test_building_then_ready(tmp_path: Path) -> None:
    store, run = make(tmp_path)
    assert store.index(run, "handbook") is None
    store.start_index(run, "handbook", "lexical", False)
    r = store.index(run, "handbook")
    assert r is not None and r.status == "building" and r.sha256 is None and not r.remote
    store.finish_index(run, "handbook", sha256="ab", file="index.json", files=2, chunks=5, bytes=99)
    r = store.index(run, "handbook")
    assert r is not None
    assert (r.status, r.sha256, r.files, r.chunks, r.bytes) == ("ready", "ab", 2, 5, 99)
    assert [x.source for x in store.indexes(run)] == ["handbook"]


def test_restart_resets_and_finish_needs_a_start(tmp_path: Path) -> None:
    store, run = make(tmp_path)
    with pytest.raises(KeyError):
        store.finish_index(run, "x", sha256="a", file="f", files=1, chunks=1, bytes=1)
    store.start_index(run, "x", "dense", True)
    store.finish_index(run, "x", sha256="a", file="f", files=1, chunks=1, bytes=1)
    with pytest.raises(KeyError):  # a ready index can't be finished twice
        store.finish_index(run, "x", sha256="b", file="f", files=1, chunks=1, bytes=1)
    store.start_index(run, "x", "dense", True)
    r = store.index(run, "x")
    assert r is not None and r.status == "building" and r.sha256 is None and r.remote


def test_indexes_are_listed_by_source_and_run(tmp_path: Path) -> None:
    store, run = make(tmp_path)
    other = store.create("{}", "{}", {}, ["s"])
    store.start_index(run, "b", "lexical", False)
    store.start_index(run, "a", "lexical", False)
    store.start_index(other, "c", "lexical", False)
    assert [x.source for x in store.indexes(run)] == ["a", "b"]


def test_workspace_path_is_derived_and_not_created(tmp_path: Path) -> None:
    store, run = make(tmp_path)
    assert store.workspace(run) == tmp_path / ".autobot-flow" / "runs" / run
    assert not store.workspace(run).exists()


def test_old_database_without_the_table_still_opens(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE runs (id TEXT PRIMARY KEY, created TEXT, status TEXT NOT NULL, "
        "config TEXT NOT NULL, plan TEXT NOT NULL, inputs TEXT NOT NULL, "
        "usage TEXT NOT NULL DEFAULT '{}', review TEXT)"
    )
    db.commit()
    db.close()
    assert RunStore(path).indexes("none") == []
