from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.retrieval import index as ix
from autobot_flow.retrieval.dense import VectorStore
from autobot_flow.retrieval.index import IndexData, read_index, write_index
from autobot_flow.retrieval.lexical import LexicalIndex
from autobot_flow.retrieval.types import Chunk, RetrievalError

CH = [Chunk("a.md#1", "a.md", "T", "refund within 30 days", 1, 1)]


def data() -> IndexData:
    return IndexData("handbook", CH, LexicalIndex.build(CH), skipped=["x.bin: not text"])


def rewrite(directory: Path, change: Any) -> str:
    """Edit index.json and return its new digest, as if the edit were honest."""
    path = directory / "index.json"
    raw = json.loads(path.read_text())
    change(raw)
    path.write_text(json.dumps(raw))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_round_trip(tmp_path: Path) -> None:
    ws = tmp_path / "run"
    d = ws / "knowledge" / "handbook"
    digest, size = write_index(d, data(), workspace=ws)
    assert size > 0 and len(digest) == 64
    back = read_index(d, digest, workspace=ws)
    assert back.chunks == CH and back.source == "handbook" and back.skipped == ["x.bin: not text"]
    assert back.lexical is not None and back.lexical.search("refund", 3)[0].chunk == 0
    assert not list(d.glob("*.tmp"))


def test_write_outside_workspace_is_refused(tmp_path: Path) -> None:
    ws = tmp_path / "run"
    with pytest.raises(RetrievalError, match="outside"):
        write_index(tmp_path / "elsewhere", data(), workspace=ws)
    with pytest.raises(RetrievalError, match="outside"):
        write_index(ws / ".." / "x", data(), workspace=ws)
    assert not (tmp_path / "elsewhere").exists() and not (tmp_path / "x").exists()
    with pytest.raises(RetrievalError, match="outside"):
        read_index(tmp_path / "elsewhere", "0" * 64, workspace=ws)


def test_tampering_is_detected(tmp_path: Path) -> None:
    ws = tmp_path / "run"
    d = ws / "k"
    digest, _ = write_index(d, data(), workspace=ws)
    (d / "index.json").write_text((d / "index.json").read_text() + " ")
    with pytest.raises(RetrievalError, match="changed"):
        read_index(d, digest, workspace=ws)


def test_missing_wrong_version_and_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "run"
    d = ws / "k"
    with pytest.raises(RetrievalError, match="missing"):
        read_index(d, "0" * 64, workspace=ws)
    digest, _ = write_index(d, data(), workspace=ws)
    new = rewrite(d, lambda raw: raw.update(version=99))
    with pytest.raises(RetrievalError, match="version"):
        read_index(d, new, workspace=ws)
    monkeypatch.setattr(ix, "MAX_INDEX_BYTES", 10)
    with pytest.raises(RetrievalError, match="too large"):
        write_index(ws / "k2", data(), workspace=ws)
    assert not (ws / "k2").exists()
    with pytest.raises(RetrievalError, match="too large"):
        read_index(d, digest, workspace=ws)


def test_size_limit_is_crossed_by_one_byte(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "run"
    _, size = write_index(ws / "a", data(), workspace=ws)
    monkeypatch.setattr(ix, "MAX_INDEX_BYTES", size)
    write_index(ws / "b", data(), workspace=ws)
    monkeypatch.setattr(ix, "MAX_INDEX_BYTES", size - 1)
    with pytest.raises(RetrievalError, match="too large"):
        write_index(ws / "c", data(), workspace=ws)


def test_bad_contents_are_errors(tmp_path: Path) -> None:
    ws = tmp_path / "run"
    d = ws / "k"
    write_index(d, data(), workspace=ws)
    (d / "index.json").write_text("{nope")
    digest = hashlib.sha256((d / "index.json").read_bytes()).hexdigest()
    with pytest.raises(RetrievalError, match="JSON"):
        read_index(d, digest, workspace=ws)
    (d / "index.json").write_text("[1]")
    digest = hashlib.sha256((d / "index.json").read_bytes()).hexdigest()
    with pytest.raises(RetrievalError, match="version"):
        read_index(d, digest, workspace=ws)
    changes = [
        lambda raw: raw.update(source=5),
        lambda raw: raw.update(skipped="x"),
        lambda raw: raw.update(skipped=[1]),
        lambda raw: raw.update(embedder=3),
        lambda raw: raw.update(chunks="x"),
        lambda raw: raw.update(chunks=["x"]),
        lambda raw: raw.update(chunks=[{"id": "a"}]),
        lambda raw: raw["chunks"][0].update(start_line="1"),
        lambda raw: raw["chunks"][0].update(end_line=True),
        lambda raw: raw.update(lexical={"lengths": "x"}),
    ]
    for change in changes:
        write_index(d, data(), workspace=ws)
        with pytest.raises(RetrievalError):
            read_index(d, rewrite(d, change), workspace=ws)
    write_index(d, data(), workspace=ws)
    digest = rewrite(d, lambda raw: raw.update(lexical=None, embedder="hashing"))
    back = read_index(d, digest, workspace=ws)
    assert back.lexical is None and back.embedder == "hashing"


def vector_data() -> IndexData:
    return IndexData(
        "handbook",
        CH,
        LexicalIndex.build(CH),
        VectorStore.from_vectors([[1, 0]], 2),
        "hashing",
    )


def test_vectors_round_trip_and_are_checked(tmp_path: Path) -> None:
    ws = tmp_path / "run"
    d = ws / "k"
    digest, size = write_index(d, vector_data(), workspace=ws)
    assert size > (d / "index.json").stat().st_size
    back = read_index(d, digest, workspace=ws)
    assert back.vectors is not None and back.vectors.count == 1 and back.embedder == "hashing"
    raw = bytearray((d / "vectors.f32").read_bytes())
    raw[0] ^= 1
    (d / "vectors.f32").write_bytes(bytes(raw))
    with pytest.raises(RetrievalError, match="changed"):
        read_index(d, digest, workspace=ws)
    (d / "vectors.f32").unlink()
    with pytest.raises(RetrievalError, match="missing"):
        read_index(d, digest, workspace=ws)


def test_vector_fields_must_be_consistent(tmp_path: Path) -> None:
    ws = tmp_path / "run"
    d = ws / "k"
    for change in (
        lambda raw: raw.update(dimensions="2"),
        lambda raw: raw.update(vectors_sha256=5),
        lambda raw: raw.update(chunks=[*raw["chunks"], raw["chunks"][0]]),
    ):
        write_index(d, vector_data(), workspace=ws)
        with pytest.raises(RetrievalError):
            read_index(d, rewrite(d, change), workspace=ws)


def test_total_size_counts_the_vectors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "run"
    _, size = write_index(ws / "a", vector_data(), workspace=ws)
    monkeypatch.setattr(ix, "MAX_INDEX_BYTES", size - 1)
    with pytest.raises(RetrievalError, match="too large"):
        write_index(ws / "b", vector_data(), workspace=ws)
    assert not (ws / "b").exists()
