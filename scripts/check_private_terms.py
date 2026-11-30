#!/usr/bin/env python3
"""Look for private terms in files, archives and git history without ever printing them.

Terms come from, in order: the file named by AUTOBOT_FLOW_PRIVATE_TERMS_FILE, the
newline-separated AUTOBOT_FLOW_PRIVATE_TERMS, then ~/.autobot-flow-private/terms.txt (taken from
the HOME or USERPROFILE variable only). Output names locations (path and line) and never a term:
a path or ref name that matches is replaced by a numbered placeholder.

Matching is case-insensitive, NFKC-normalized and ignores zero-width characters. Contents are
read as UTF-8, Latin-1, Windows-1252, UTF-16 and UTF-32. Encoded terms (base64, hex, percent,
escapes, entities) are NOT detected. Archives (zip, tar, gzip, bzip2, xz, lzma) are opened
recursively within fixed limits; other archive formats and any limit reached are errors.

Exit codes: 0 clean or not_run, 1 findings or errors, 2 configuration or usage error.
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import io
import lzma
import os
import stat
import sys
import tarfile
import time
import unicodedata
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import git_safe

ENV_FILE = "AUTOBOT_FLOW_PRIVATE_TERMS_FILE"
ENV_TERMS = "AUTOBOT_FLOW_PRIVATE_TERMS"

SKIP_ANYWHERE = frozenset({".git", "__pycache__"})
SKIP_AT_ROOT_PREFIXES = (".venv", ".tools", ".superpowers", ".mypy_cache", ".ruff_cache")
SKIP_AT_ROOT = frozenset({".pytest_cache", "htmlcov"})

# Limits. Reaching any of them is an error (exit 1), never a pass.
CHUNK = 1 << 20  # bytes decoded and searched at a time
OVERLAP = 1 << 16  # a term may straddle a chunk boundary if it spans less than this
MAX_OBJECT = 64 << 20  # one file, blob, or the total expanded size of one archive
MAX_TOTAL = 1 << 30  # everything read in one run, including history and archive contents
MAX_SECONDS = 900  # wall-clock time for one run
MAX_MEMBERS = 10_000  # entries in one archive
MAX_DEPTH = 5  # archives inside archives

UNSUPPORTED_MAGIC = (
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!\x1a\x07",
    b"\x28\xb5\x2f\xfd",  # zstandard
    b"\x04\x22\x4d\x18",  # lz4
    b"LZIP",
    b"\x1f\x9d",  # compress
    b"MSCF",  # cab
    b"!<arch>\n",  # ar / deb
    b"\xed\xab\xee\xdb",  # rpm
)
UNSUPPORTED_SUFFIXES = (".7z", ".rar", ".zst", ".lz4", ".lz", ".z", ".cab", ".cpio", ".deb", ".rpm")
STREAM_FORMATS = {
    "zip": ((b"PK\x03\x04", b"PK\x05\x06"), (".zip", ".whl", ".jar", ".egg")),
    "gzip": ((b"\x1f\x8b",), (".gz", ".tgz")),
    "bz2": ((b"BZh",), (".bz2", ".tbz2")),
    "xz": ((b"\xfd7zXZ\x00",), (".xz", ".txz", ".lzma")),  # lzma.open also reads legacy .lzma
}
OPENERS: dict[str, Callable[[IO[bytes]], IO[bytes]]] = {
    "gzip": gzip.open,  # type: ignore[dict-item]
    "bz2": bz2.open,  # type: ignore[dict-item]
    "xz": lzma.open,  # type: ignore[dict-item]
}


class ConfigError(Exception):
    """Bad configuration or usage; the scan cannot be trusted to run."""


class LimitError(Exception):
    """A scan limit was reached; the scan stops and fails."""


def _norm(text: str) -> str:
    """Fold case and width, and drop invisible format characters such as zero-width spaces."""
    if text.isascii():
        return text.casefold()
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in folded if unicodedata.category(c) != "Cf")


# -- term list ---------------------------------------------------------------------------


def load_terms(env: Mapping[str, str] | None = None) -> list[str]:
    """Return the configured terms, or an empty list when none are configured."""
    env = os.environ if env is None else env
    if env.get(ENV_FILE):
        return _read_terms_file(Path(env[ENV_FILE]))
    if env.get(ENV_TERMS, "").strip():
        return _clean_terms(env[ENV_TERMS])
    home = env.get("HOME") or env.get("USERPROFILE")  # never the OS user database
    default = Path(home) / ".autobot-flow-private" / "terms.txt" if home else None
    return _read_terms_file(default) if default and default.is_file() else []


def _read_terms_file(path: Path) -> list[str]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"term list is configured but unreadable ({type(exc).__name__})") from exc
    try:
        return _clean_terms(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise ConfigError("term list is not valid UTF-8") from exc


def _clean_terms(text: str) -> list[str]:
    if "\x00" in text or "�" in text:
        raise ConfigError("term list contains NUL or replacement characters (wrong encoding?)")
    lines = (line.strip() for line in text.splitlines())
    terms = [line for line in lines if line and not line.startswith("#")]
    if any(not _norm(term) for term in terms):
        raise ConfigError("a term is empty after normalization")
    return terms


def scan_text(text: str, terms: Sequence[str]) -> list[int]:
    """Return the 1-based numbers of lines that contain a term. Never returns the term."""
    return sorted(Scanner(terms).text_hits(text))


# -- results -----------------------------------------------------------------------------


@dataclass
class Report:
    findings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def hit(self, location: str, lines: Iterable[int] = ()) -> None:
        numbers = sorted(set(lines))
        if not numbers:
            self.findings.append(location)
        else:
            self.findings.extend(f"{location}:{n}" for n in numbers[:20])
            if len(numbers) > 20:
                self.findings.append(f"{location}: {len(numbers) - 20} more lines")

    def error(self, location: str, reason: str) -> None:
        self.errors.append(f"{location}: {reason}")


# -- scanner -----------------------------------------------------------------------------


class Scanner:
    def __init__(self, terms: Sequence[str]) -> None:
        self.terms = [t for t in (_norm(term.strip()) for term in terms) if t]
        self.total = self.local = self.members = self.redactions = 0
        self.deadline = time.monotonic() + MAX_SECONDS

    # budget

    def begin(self) -> None:
        """Start a new top-level object (file or history blob)."""
        self.local = self.members = 0

    def charge(self, size: int) -> None:
        self.total += size
        self.local += size
        if self.total > MAX_TOTAL:
            raise LimitError("whole-scan size limit reached")
        if self.local > MAX_OBJECT:
            raise LimitError("archive expands too much")
        if time.monotonic() > self.deadline:
            raise LimitError("time limit reached")

    def read_capped(self, stream: IO[bytes]) -> bytes:
        out = bytearray()
        while chunk := stream.read(CHUNK):
            self.charge(len(chunk))
            out += chunk
        return bytes(out)

    # text and bytes

    def text_hits(self, text: str) -> set[int]:
        if not self.terms:
            return set()
        lines = _norm(text).split("\n")
        return {n for n, line in enumerate(lines, 1) if any(t in line for t in self.terms)}

    def _window_hits(self, window: bytes) -> set[int]:
        texts = [window.decode("utf-8", "replace")]
        if not window.isascii():
            texts += [window.decode("latin-1"), window.decode("cp1252", "replace")]
        if b"\x00" in window:
            for encoding, offsets in (("utf-16-le", (0, 1)), ("utf-16-be", (0, 1))):
                texts += [window[o:].decode(encoding, "replace") for o in offsets]
            texts += [window.decode(e, "replace") for e in ("utf-32-le", "utf-32-be")]
        return set().union(*(self.text_hits(t) for t in texts))

    def bytes_hits(self, data: bytes) -> set[int]:
        hits: set[int] = set()
        base = 0
        for pos in range(0, max(len(data), 1), CHUNK):
            window = data[pos : pos + CHUNK + OVERLAP]
            hits |= {base + n for n in self._window_hits(window)}
            base += data.count(b"\n", pos, pos + CHUNK)
        return hits

    def name_hit(self, name: str) -> bool:
        return bool(self.text_hits(name))

    def named(self, rep: Report, name: str, prefix: str = "") -> str:
        """Return a printable name; a matching name is recorded and shown as a placeholder."""
        if not self.name_hit(name):
            return prefix + name
        self.redactions += 1
        shown = f"{prefix}<redacted-{self.redactions}>"
        rep.hit(shown)
        return shown

    # blobs and archives

    def scan_blob(self, rep: Report, loc: str, name: str, data: bytes, depth: int) -> None:
        lines = self.bytes_hits(data)
        if lines:
            rep.hit(loc, lines)
        try:
            self._open_container(rep, loc, name, data, depth)
        except LimitError:
            raise
        except Exception as exc:
            rep.error(loc, f"unreadable archive ({type(exc).__name__})")

    def _open_container(self, rep: Report, loc: str, name: str, data: bytes, depth: int) -> None:
        kind = _sniff(name, data)
        if kind is None:
            return
        if depth >= MAX_DEPTH:
            raise LimitError("archive nests too deep")
        if kind == "unsupported":
            rep.error(loc, "unsupported archive format")
        elif kind in OPENERS:
            with OPENERS[kind](io.BytesIO(data)) as stream:
                inner = self.read_capped(stream)
            self.scan_blob(rep, f"{loc}!{kind}", "", inner, depth + 1)
        elif kind == "zip":
            self._scan_zip(rep, loc, data, depth)
        else:
            self._scan_tar(rep, loc, data, depth)

    def _count_member(self) -> None:
        self.members += 1
        if self.members > MAX_MEMBERS:
            raise LimitError("archive has too many members")

    def _member(
        self, rep: Report, shown: str, name: str, depth: int, opener: Callable[[], IO[bytes]]
    ) -> None:
        try:
            with opener() as stream:
                content = self.read_capped(stream)
        except LimitError:
            raise
        except Exception as exc:
            rep.error(shown, f"unreadable archive member ({type(exc).__name__})")
            return
        self.scan_blob(rep, shown, name, content, depth + 1)

    def _scan_zip(self, rep: Report, loc: str, data: bytes, depth: int) -> None:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.comment and self.bytes_hits(archive.comment):
                rep.hit(f"{loc} (archive comment)")
            for info in archive.infolist():
                self._count_member()
                shown = self.named(rep, info.filename, f"{loc}!")
                if info.comment and self.bytes_hits(info.comment):
                    rep.hit(f"{shown} (comment)")
                if info.flag_bits & 0x1:
                    rep.error(shown, "encrypted archive member")
                elif not info.is_dir():
                    self._member(rep, shown, info.filename, depth, lambda i=info: archive.open(i))  # type: ignore[misc]

    def _scan_tar(self, rep: Report, loc: str, data: bytes, depth: int) -> None:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for info in archive:
                self._count_member()
                shown = self.named(rep, info.name, f"{loc}!")
                if info.linkname and self.name_hit(info.linkname):
                    rep.hit(f"{shown} (link target)")
                if info.isfile():
                    self._member(
                        rep, shown, info.name, depth, lambda i=info: archive.extractfile(i)
                    )  # type: ignore[misc,arg-type,return-value]

    # working tree

    def scan_tree(self, rep: Report, root: Path) -> None:
        for current, dirs, files in os.walk(root, followlinks=False):
            at_root = Path(current) == root
            dirs[:] = sorted(
                d
                for d in dirs
                if d not in SKIP_ANYWHERE
                and not (at_root and (d in SKIP_AT_ROOT or d.startswith(SKIP_AT_ROOT_PREFIXES)))
            )
            for entry in [*dirs, *sorted(files)]:
                path = Path(current) / entry
                shown = self.named(rep, path.relative_to(root).as_posix())
                self._scan_entry(rep, path, shown, entry)

    def _scan_entry(self, rep: Report, path: Path, shown: str, entry: str) -> None:
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                if self.name_hit(os.readlink(path)):
                    rep.hit(f"{shown} (link target)")
            elif not stat.S_ISREG(info.st_mode):
                return  # folders, fifos, sockets: never opened
            elif info.st_size > MAX_OBJECT:
                rep.error(shown, "file too large to scan")
            else:
                self.begin()
                data = path.read_bytes()
                self.charge(len(data))
                self.scan_blob(rep, shown, entry, data, 0)
        except OSError as exc:
            rep.error(shown, f"unreadable ({type(exc).__name__})")

    # git history

    def scan_git(
        self, rep: Report, repo: Path, refs: Sequence[str], *, history: bool, messages: bool
    ) -> None:
        tips = [git_safe.resolve(repo, ref) for ref in refs] or git_safe.all_tips(repo)
        if messages:
            for name in refs or git_safe.ref_names(repo):
                self.named(rep, name, "ref name ")
        first_path = dict(git_safe.rev_list_objects(repo, tips))
        wanted = dict.fromkeys(
            [*(c for t in tips for c in git_safe.tag_chain(repo, t)), *first_path]
        )
        trees: dict[str, list[tuple[str, bytes, str]]] = {}
        roots: list[str] = []
        for sha, kind, body in git_safe.batch(repo, list(wanted), MAX_OBJECT):
            self.begin()
            if body is None:
                rep.error(f"history {kind} {sha[:8]}", "object too large to scan")
                continue
            self.charge(len(body))
            if kind == "commit":
                roots.append(body[5 : 5 + len(sha)].decode())
            if kind in ("commit", "tag") and messages:
                lines = self.bytes_hits(body)
                if lines:
                    rep.hit(f"{kind} {sha[:8]}", lines)
            elif kind == "tree" and history:
                trees[sha] = list(_tree_entries(body, len(sha) // 2))
            elif kind == "blob" and history:
                path = first_path.get(sha, "")
                shown = f"history blob {sha[:8]}"
                if path and not self.name_hit(path):
                    shown += f" ({path})"
                self.scan_blob(rep, shown, os.path.basename(path), body, 0)
        if history:
            self._walk_trees(rep, roots, trees)

    def _walk_trees(
        self, rep: Report, roots: list[str], trees: dict[str, list[tuple[str, bytes, str]]]
    ) -> None:
        """Check the full path of every entry of every tree reachable from the commits."""
        visited: set[tuple[str, str]] = set()
        checked: set[str] = set()
        stack = [(root, "") for root in roots]
        while stack:
            tree, prefix = stack.pop()
            if (tree, prefix) in visited:
                continue
            visited.add((tree, prefix))
            for name, mode, sha in trees.get(tree, ()):
                path = prefix + name
                if path not in checked:
                    checked.add(path)
                    self.named(rep, path, "history path ")
                if mode == b"40000":
                    stack.append((sha, path + "/"))


# -- helpers -----------------------------------------------------------------------------


def _sniff(name: str, data: bytes) -> str | None:
    lowered = name.lower()
    if data.startswith(UNSUPPORTED_MAGIC) or lowered.endswith(UNSUPPORTED_SUFFIXES):
        return "unsupported"
    for kind, (magic, suffixes) in STREAM_FORMATS.items():
        if data.startswith(magic) or lowered.endswith(suffixes):
            return kind
    if data[257:262] == b"ustar" or lowered.endswith(".tar"):
        return "tar"
    return None


def _tree_entries(body: bytes, hash_len: int) -> Iterator[tuple[str, bytes, str]]:
    position = 0
    while position < len(body):
        space = body.index(b" ", position)
        nul = body.index(b"\x00", space)
        name = body[space + 1 : nul].decode("utf-8", "surrogateescape")
        yield name, body[position:space], body[nul + 1 : nul + 1 + hash_len].hex()
        position = nul + 1 + hash_len


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--path", default=".", help="folder (or git repository) to scan")
    parser.add_argument("--history", action="store_true", help="scan contents and paths in history")
    parser.add_argument(
        "--commit-messages",
        action="store_true",
        help="scan commit and tag objects (messages, author, committer) and ref names",
    )
    parser.add_argument("--ref", action="append", default=[], help="ref to scan (default: all)")
    parser.add_argument("--require-terms", action="store_true", help="fail when no list exists")
    args = parser.parse_args(argv)

    report = Report()
    try:
        terms = load_terms()
        if not terms:
            if args.require_terms:
                raise ConfigError("no private term list is configured")
            print("private-terms: not_run (no term list configured; nothing was checked)")
            return 0
        root = Path(args.path)
        if not root.is_dir():
            raise ConfigError("--path is not a folder")
        if args.ref and not (args.history or args.commit_messages):
            raise ConfigError("--ref needs --history or --commit-messages")
        scanner = Scanner(terms)
        try:
            scanner.scan_tree(report, root)
            if args.history or args.commit_messages:
                scanner.scan_git(
                    report, root, args.ref, history=args.history, messages=args.commit_messages
                )
        except LimitError as exc:
            report.error("scan", f"{exc}; the scan was stopped")
    except (ConfigError, git_safe.GitError) as exc:
        print(f"private-terms: error: {exc}", file=sys.stderr)
        return 2

    for line in report.findings:
        print(f"FOUND {line}")
    for line in report.errors:
        print(f"ERROR {line}")
    if report.findings or report.errors:
        print(
            f"private-terms: FAILED ({len(report.findings)} locations, {len(report.errors)} errors)"
        )
        return 1
    scope = ["working tree"]
    if args.history:
        scope.append("history")
    if args.commit_messages:
        scope.append("commit and tag metadata")
    print(f"private-terms: passed ({', '.join(scope)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
