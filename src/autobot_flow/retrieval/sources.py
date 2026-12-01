"""Find and read the files of a knowledge source, safely and within limits."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from autobot_flow.retrieval.chunking import Kind
from autobot_flow.retrieval.text import normalize
from autobot_flow.retrieval.types import RetrievalError
from autobot_flow.spec.knowledge import KnowledgeSource

__all__ = [
    "MAX_FILE_BYTES",
    "Document",
    "Scan",
    "ScannedFile",
    "glob_match",
    "load_documents",
    "scan_source",
]

MAX_FILE_BYTES = 2 * 1024 * 1024
_KINDS: dict[str, Kind] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".rst": "text",
    ".html": "html",
    ".htm": "html",
}


@dataclass(frozen=True)
class ScannedFile:
    path: str
    kind: Kind
    size: int


@dataclass(frozen=True)
class Scan:
    files: list[ScannedFile]
    skipped: list[str] = field(default_factory=list)
    total_bytes: int = 0


@dataclass(frozen=True)
class Document:
    path: str
    kind: Kind
    text: str
    sha256: str


def _regex(pattern: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("(?:/.*)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def glob_match(pattern: str, path: str) -> bool:
    """Match a ``/`` separated path. ``**/`` spans folders; ``*`` and ``?`` stay in one."""
    return _regex(pattern).fullmatch(path) is not None


def _base(root: Path, source: KnowledgeSource) -> Path:
    """The resolved source path. It must exist and stay inside the workflow folder."""
    base = (root / source.path).resolve()
    if not base.is_relative_to(root.resolve()):
        raise RetrievalError(f"source {source.name!r}: the path is outside the workflow folder")
    if not base.exists():
        raise RetrievalError(f"source {source.name!r}: the path doesn't exist")
    return base


def _wanted(source: KnowledgeSource, rel: str) -> bool:
    return any(glob_match(p, rel) for p in source.include) and not any(
        glob_match(p, rel) for p in source.exclude
    )


def _candidates(base: Path, skipped: list[str]) -> list[tuple[str, str]]:
    """Sorted ``(relative POSIX path, full path)`` pairs. Hidden entries are never visited."""
    if base.is_file():
        return [(base.name, str(base))]
    found: list[tuple[str, str]] = []
    for folder, dirs, names in os.walk(base, followlinks=False):
        here = Path(folder)
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for d in dirs:
            if (here / d).is_symlink():
                skipped.append(f"{(here / d).relative_to(base).as_posix()}: symlinked folder")
        for name in sorted(names):
            if not name.startswith("."):
                full = here / name
                found.append((full.relative_to(base).as_posix(), str(full)))
    return sorted(found)


def scan_source(root: Path, source: KnowledgeSource) -> Scan:
    """List the files a source would index, from file metadata only. Reads no file content."""
    base = _base(root, source)
    skipped: list[str] = []
    files: list[ScannedFile] = []
    total = 0
    for rel, full in _candidates(base, skipped):
        kind = _KINDS.get(Path(rel).suffix.lower())
        if kind is None or not _wanted(source, rel):
            continue
        info = os.lstat(full)
        if stat.S_ISLNK(info.st_mode):
            skipped.append(f"{rel}: symlink")
            continue
        if info.st_size > MAX_FILE_BYTES:
            skipped.append(f"{rel}: too large (over {MAX_FILE_BYTES} bytes)")
            continue
        files.append(ScannedFile(rel, kind, info.st_size))
        total += info.st_size
        if len(files) > source.max_files:
            raise RetrievalError(f"source {source.name!r}: more than {source.max_files} files")
        if total > source.max_bytes:
            raise RetrievalError(f"source {source.name!r}: more than {source.max_bytes} bytes")
    return Scan(files, skipped, total)


def load_documents(
    root: Path, source: KnowledgeSource, scan: Scan
) -> tuple[list[Document], list[str]]:
    """Read the scanned files. Files that changed or can't be decoded are skipped and noted."""
    base = _base(root, source)
    documents: list[Document] = []
    notes: list[str] = []
    total = 0
    for item in scan.files:
        full = base if base.is_file() else base / item.path
        if full.is_symlink() or not full.resolve().is_relative_to(base):
            notes.append(f"{item.path}: changed since the scan, skipped")
            continue
        with full.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            notes.append(f"{item.path}: too large, skipped")
            continue
        total += len(raw)
        if total > source.max_bytes:
            raise RetrievalError(f"source {source.name!r}: more than {source.max_bytes} bytes")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            notes.append(f"{item.path}: not valid UTF-8, skipped")
            continue
        documents.append(
            Document(item.path, item.kind, normalize(text), hashlib.sha256(raw).hexdigest())
        )
    return documents, notes
