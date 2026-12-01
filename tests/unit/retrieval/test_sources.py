from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from knowledge_fixtures import MakeSource

from autobot_flow.retrieval import sources
from autobot_flow.retrieval.sources import MAX_FILE_BYTES, glob_match, load_documents, scan_source
from autobot_flow.retrieval.types import RetrievalError

Docs = tuple[Path, MakeSource]


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("**/*.md", "a.md", True),
        ("**/*.md", "x/y/a.md", True),
        ("*.md", "x/a.md", False),
        ("docs/**", "docs/a/b.txt", True),
        ("a?.md", "ab.md", True),
        ("a?.md", "a/.md", False),
        ("**/drafts/**", "x/drafts/y.md", True),
        ("**/drafts/**", "x/final/y.md", False),
        ("a/**/b.md", "a/b.md", True),
        ("a/**/b.md", "a/x/y/b.md", True),
        ("**", "any/thing.md", True),
        ("a.b", "axb", False),
    ],
)
def test_glob(pattern: str, path: str, expected: bool) -> None:
    assert glob_match(pattern, path) is expected


def test_scan_is_sorted_hidden_skipped_and_typed(docs: Docs) -> None:
    root, make = docs
    scan = scan_source(root, make())
    assert [f.path for f in scan.files] == [
        "page.html",
        "refunds.md",
        "shipping.md",
        "sub/notes.txt",
    ]
    assert [f.kind for f in scan.files] == ["html", "markdown", "markdown", "text"]
    assert scan.total_bytes == sum(f.size for f in scan.files)


def test_include_and_exclude(docs: Docs) -> None:
    root, make = docs
    scan = scan_source(root, make(include=["**/*.md"], exclude=["**/shipping.md"]))
    assert [f.path for f in scan.files] == ["refunds.md"]


def test_single_file_source(docs: Docs) -> None:
    root, make = docs
    source = make(path="kb/refunds.md")
    assert [f.path for f in scan_source(root, source).files] == ["refunds.md"]
    loaded, notes = load_documents(root, source, scan_source(root, source))
    assert [d.path for d in loaded] == ["refunds.md"] and notes == []


def test_missing_and_outside_paths_fail(docs: Docs, tmp_path: Path) -> None:
    root, make = docs
    with pytest.raises(RetrievalError, match="doesn't exist"):
        scan_source(root, make(path="nope"))
    outside = tmp_path.parent / "outside_kb"
    outside.mkdir(exist_ok=True)
    (outside / "x.md").write_text("x")
    link = root / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(RetrievalError, match="outside"):
        scan_source(root, make(path="linked"))
    with pytest.raises(RetrievalError, match="outside"):
        scan_source(root, make().model_copy(update={"path": "kb/../../outside_kb"}))


@pytest.mark.posix_only(reason="symlink creation needs privileges on Windows")
def test_symlinks_are_skipped_and_listed(docs: Docs) -> None:
    root, make = docs
    os.symlink(root / "kb" / "refunds.md", root / "kb" / "alias.md")
    outside = root.parent / "outside_dir"
    outside.mkdir(exist_ok=True)
    (outside / "leak.md").write_text("leak")
    os.symlink(outside, root / "kb" / "folder_link", target_is_directory=True)
    scan = scan_source(root, make())
    paths = [f.path for f in scan.files]
    assert "alias.md" not in paths and not any("leak" in p for p in paths)
    assert any("alias.md" in s and "symlink" in s for s in scan.skipped)
    assert any("folder_link" in s and "symlink" in s for s in scan.skipped)


def test_limits(docs: Docs) -> None:
    root, make = docs
    with pytest.raises(RetrievalError, match="more than 2 files"):
        scan_source(root, make(max_files=2))
    assert len(scan_source(root, make(max_files=4)).files) == 4  # exactly at the limit
    with pytest.raises(RetrievalError, match="bytes"):
        scan_source(root, make(max_bytes=10))
    total = scan_source(root, make()).total_bytes
    assert scan_source(root, make(max_bytes=total)).total_bytes == total
    with pytest.raises(RetrievalError, match="bytes"):
        scan_source(root, make(max_bytes=total - 1))
    (root / "kb" / "big.md").write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    (root / "kb" / "edge.md").write_bytes(b"a" * MAX_FILE_BYTES)
    scan = scan_source(root, make())
    assert "big.md" not in [f.path for f in scan.files]
    assert "edge.md" in [f.path for f in scan.files]
    assert any("big.md" in s and "too large" in s for s in scan.skipped)


def test_load_skips_invalid_utf8_and_hashes(docs: Docs) -> None:
    root, make = docs
    (root / "kb" / "bad.txt").write_bytes(b"\xff\xfe\x00bad")
    (root / "kb" / "bom.md").write_bytes(b"\xef\xbb\xbf# Title\r\n\r\nbody")
    source = make()
    loaded, notes = load_documents(root, source, scan_source(root, source))
    assert "bad.txt" not in [d.path for d in loaded]
    assert any("bad.txt" in n and "UTF-8" in n for n in notes)
    refund = next(d for d in loaded if d.path == "refunds.md")
    assert refund.sha256 == hashlib.sha256((root / "kb/refunds.md").read_bytes()).hexdigest()
    assert "30 days" in refund.text
    bom = next(d for d in loaded if d.path == "bom.md")
    assert bom.text == "# Title\n\nbody"


def test_load_notices_files_that_changed_after_the_scan(docs: Docs) -> None:
    root, make = docs
    source = make()
    scan = scan_source(root, source)
    (root / "kb" / "refunds.md").write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    loaded, notes = load_documents(root, source, scan)
    assert "refunds.md" not in [d.path for d in loaded]
    assert any("refunds.md" in n and "too large" in n for n in notes)


def test_load_stops_when_files_grew_past_the_byte_limit(docs: Docs) -> None:
    root, make = docs
    source = make()
    scan = scan_source(root, source)
    (root / "kb" / "shipping.md").write_text("x" * 5000)
    with pytest.raises(RetrievalError, match="bytes"):
        load_documents(root, make(max_bytes=scan.total_bytes), scan)


@pytest.mark.posix_only(reason="symlink creation needs privileges on Windows")
def test_load_refuses_a_file_swapped_for_a_symlink(docs: Docs) -> None:
    root, make = docs
    source = make()
    scan = scan_source(root, source)
    outside = root.parent / "swap_target.md"
    outside.write_text("private")
    (root / "kb" / "shipping.md").unlink()
    os.symlink(outside, root / "kb" / "shipping.md")
    loaded, notes = load_documents(root, source, scan)
    assert "shipping.md" not in [d.path for d in loaded]
    assert any("shipping.md" in n and "changed" in n for n in notes)


def test_load_refuses_a_path_that_resolves_outside(
    docs: Docs, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, make = docs
    source = make()
    scan = scan_source(root, source)
    real = Path.resolve

    def fake(self: Path, strict: bool = False) -> Path:
        if self.name == "refunds.md":
            return Path("/elsewhere/refunds.md")
        return real(self, strict=strict)

    monkeypatch.setattr(sources.Path, "resolve", fake)
    loaded, notes = load_documents(root, source, scan)
    assert "refunds.md" not in [d.path for d in loaded] and any("refunds.md" in n for n in notes)
