#!/usr/bin/env python3
"""Look for private terms in files, archives and git history without ever printing them.

Terms come from, in order: the file named by AUTOBOT_FLOW_PRIVATE_TERMS_FILE, the
newline-separated AUTOBOT_FLOW_PRIVATE_TERMS, then ~/.autobot-flow-private/terms.txt.
Output names only locations (path and line); a path component that itself matches is
replaced by a short hash. Exit codes: 0 clean or not_run, 1 findings or unreadable
content, 2 configuration or usage error.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import bz2
import gzip
import hashlib
import html
import io
import lzma
import os
import re
import stat
import subprocess
import sys
import tarfile
import threading
import unicodedata
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

ENV_FILE = "AUTOBOT_FLOW_PRIVATE_TERMS_FILE"
ENV_TERMS = "AUTOBOT_FLOW_PRIVATE_TERMS"
DEFAULT_TERMS_DIR = ".autobot-flow-private"

SKIP_ANYWHERE = frozenset({".git", "__pycache__"})
SKIP_AT_ROOT_PREFIXES = (".venv", ".tools", ".superpowers", ".mypy_cache", ".ruff_cache")
SKIP_AT_ROOT = frozenset({".pytest_cache", "htmlcov"})

MAX_DEPTH = 8
MAX_EXPANDED_BYTES = 1 << 30
MAX_MEMBERS = 100_000
MAX_DECODE_DEPTH = 3

ARCHIVE_SUFFIXES = (
    ".zip", ".whl", ".jar", ".egg", ".tar", ".tgz", ".gz", ".bz2", ".tbz2", ".xz", ".txz",
    ".7z", ".rar", ".zst", ".deb", ".rpm",
)  # fmt: skip
UNSUPPORTED_MAGIC = (
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!\x1a\x07",
    b"\x28\xb5\x2f\xfd",  # zstandard
    b"!<arch>\n",  # ar / deb
    b"\xed\xab\xee\xdb",  # rpm
)

_BASE64 = re.compile(r"[A-Za-z0-9+/_-]{8,}={0,2}")
_ESCAPE = re.compile(r"\\(?:x([0-9A-Fa-f]{2})|u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8}))")
_HEX = re.compile(r"(?:[0-9A-Fa-f]{2}){4,}")


class ConfigError(Exception):
    """Bad configuration or usage; the scan cannot be trusted to run."""


class LimitError(Exception):
    """Content nests or expands beyond what the scanner will open."""


_NON_ASCII = re.compile(r"[^\x00-\x7f]+")


def _drop_format_chars(match: re.Match[str]) -> str:
    return "".join(c for c in match.group(0) if unicodedata.category(c) != "Cf")


def _norm(text: str) -> str:
    """Fold case and width, and drop invisible format characters such as zero-width spaces."""
    if text.isascii():
        return text.casefold()
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _NON_ASCII.sub(_drop_format_chars, folded)


def load_terms(env: Mapping[str, str] | None = None) -> list[str]:
    """Return the configured terms, or an empty list when none are configured."""
    env = os.environ if env is None else env
    explicit = env.get(ENV_FILE, "")
    if explicit:
        return _read_terms_file(Path(explicit))
    inline = env.get(ENV_TERMS, "")
    if inline.strip():
        return _clean_terms(inline.splitlines())
    default = _default_terms_file(env)
    if default.is_file():
        return _read_terms_file(default)
    return []


def _default_terms_file(env: Mapping[str, str]) -> Path:
    """The default list lives under the home folder given by this environment."""
    home = env.get("HOME") or env.get("USERPROFILE")
    base = Path(home) if home else Path.home()
    return base / DEFAULT_TERMS_DIR / "terms.txt"


def _read_terms_file(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        raise ConfigError(f"term list is configured but unreadable ({type(exc).__name__})") from exc
    return _clean_terms(text.splitlines())


def _clean_terms(lines: Iterable[str]) -> list[str]:
    cleaned = (line.strip() for line in lines)
    return [line for line in cleaned if line and not line.startswith("#")]


def scan_text(text: str, terms: Sequence[str]) -> list[int]:
    """Return the 1-based numbers of lines that contain a term. Never returns the term."""
    return sorted(Scanner(terms).text_hits(text))


@dataclass
class Report:
    findings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def hit(self, location: str, lines: Iterable[int] = ()) -> None:
        numbers = sorted(set(lines))
        if numbers:
            self.findings.extend(f"{location}:{n}" for n in numbers[:20])
            if len(numbers) > 20:
                self.findings.append(f"{location}: {len(numbers) - 20} more lines")
        else:
            self.findings.append(location)

    def error(self, location: str, reason: str) -> None:
        self.errors.append(f"{location}: {reason}")


@dataclass
class Budget:
    expanded: int = 0
    members: int = 0

    def take(self, size: int) -> None:
        self.expanded += size
        if self.expanded > MAX_EXPANDED_BYTES:
            raise LimitError("expands too much")

    def member(self) -> None:
        self.members += 1
        if self.members > MAX_MEMBERS:
            raise LimitError("has too many members")


class Scanner:
    def __init__(self, terms: Sequence[str]) -> None:
        self.terms = [t for t in (_norm(term.strip()) for term in terms) if t]

    # -- text ---------------------------------------------------------------------

    def _match(self, text: str) -> bool:
        folded = _norm(text)
        return any(term in folded for term in self.terms)

    def text_hits(self, text: str, depth: int = 0) -> set[int]:
        if not self.terms:
            return set()
        hits = set()
        for number, line in enumerate(text.split("\n"), 1):
            if self._match(line) or any(self._variant_match(v, depth) for v in _variants(line)):
                hits.add(number)
        return hits

    def _variant_match(self, candidate: str | bytes, depth: int) -> bool:
        if isinstance(candidate, bytes):
            texts = [candidate.decode("utf-8", errors="replace")]
            if b"\x00" in candidate:
                texts += [candidate.decode(e, errors="replace") for e in ("utf-16-le", "utf-16-be")]
            # Only text that is itself plain ASCII is worth decoding again (layered encodings).
            return any(
                self._match(t) or (t.isascii() and self._variant_match(t, depth + 1)) for t in texts
            )
        return self._match(candidate) or (
            depth < MAX_DECODE_DEPTH
            and any(self._variant_match(v, depth + 1) for v in _variants(candidate))
        )

    def bytes_hits(self, data: bytes, depth: int = 0) -> set[int]:
        if not self.terms or not data or depth > MAX_DECODE_DEPTH:
            return set()
        hits = self.text_hits(data.decode("utf-8", errors="replace"), depth)
        if b"\x00" in data:
            for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
                for offset in (0, 1):
                    hits |= self.text_hits(data[offset:].decode(encoding, errors="replace"), depth)
        return hits

    def name_hit(self, name: str) -> bool:
        return bool(self.text_hits(name))

    def safe(self, name: str) -> str:
        """Return a printable version of a path, hiding any component that matches."""
        parts = name.replace("\\", "/").split("/")
        shown = [
            f"<redacted:{hashlib.sha256(p.encode('utf-8', 'replace')).hexdigest()[:8]}>"
            if self.name_hit(p)
            else p
            for p in parts
        ]
        return "/".join(shown)

    # -- blobs and archives ---------------------------------------------------------

    def scan_blob(
        self, rep: Report, loc: str, name: str, data: bytes, depth: int, budget: Budget
    ) -> None:
        lines = self.bytes_hits(data)
        if lines:
            rep.hit(loc, lines)
        try:
            self._open_container(rep, loc, name, data, depth, budget)
        except LimitError as exc:
            rep.error(loc, f"archive {exc}")
        except (
            OSError,
            EOFError,
            ValueError,
            zipfile.BadZipFile,
            tarfile.TarError,
            lzma.LZMAError,
        ) as exc:
            rep.error(loc, f"unreadable archive ({type(exc).__name__})")

    def _open_container(
        self, rep: Report, loc: str, name: str, data: bytes, depth: int, budget: Budget
    ) -> None:
        kind = _sniff(name, data)
        if kind is None:
            return
        if depth >= MAX_DEPTH:
            raise LimitError("nests too deep")
        if kind == "unsupported":
            rep.error(loc, "unsupported archive format")
        elif kind == "unreadable":
            rep.error(loc, "unreadable archive (not a valid archive)")
        elif kind in ("gzip", "bz2", "xz"):
            opener = {"gzip": gzip.GzipFile, "bz2": bz2.BZ2File, "xz": lzma.LZMAFile}[kind]
            with opener(fileobj=io.BytesIO(data)) as stream:  # type: ignore[operator]
                inner = stream.read(MAX_EXPANDED_BYTES + 1)
            budget.take(len(inner))
            self.scan_blob(rep, f"{loc}!{kind}", "", inner, depth + 1, budget)
        elif kind == "zip":
            self._scan_zip(rep, loc, data, depth, budget)
        else:
            self._scan_tar(rep, loc, data, depth, budget)

    def _member(self, rep: Report, loc: str, member: str) -> str:
        shown = f"{loc}!{self.safe(member)}"
        if self.name_hit(member):
            rep.hit(shown)
        return shown

    def _scan_zip(self, rep: Report, loc: str, data: bytes, depth: int, budget: Budget) -> None:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            extra = archive.comment
            if extra and self.bytes_hits(extra):
                rep.hit(f"{loc} (archive comment)")
            for info in archive.infolist():
                budget.member()
                shown = self._member(rep, loc, info.filename)
                if info.comment and self.bytes_hits(info.comment):
                    rep.hit(f"{shown} (comment)")
                if info.extra and self.bytes_hits(info.extra):
                    rep.hit(f"{shown} (extra field)")
                if info.is_dir():
                    continue
                if info.flag_bits & 0x1:
                    rep.error(shown, "encrypted archive member")
                    continue
                budget.take(info.file_size)
                with archive.open(info) as stream:
                    content = stream.read(info.file_size + 1)
                if len(content) > info.file_size:
                    raise LimitError("member is larger than declared")
                self.scan_blob(rep, shown, info.filename, content, depth + 1, budget)

    def _scan_tar(self, rep: Report, loc: str, data: bytes, depth: int, budget: Budget) -> None:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for info in archive:
                budget.member()
                shown = self._member(rep, loc, info.name)
                if info.linkname and self.name_hit(info.linkname):
                    rep.hit(f"{shown} (link target)")
                if not info.isfile():
                    continue
                budget.take(info.size)
                stream = archive.extractfile(info)
                content = stream.read() if stream else b""
                self.scan_blob(rep, shown, info.name, content, depth + 1, budget)

    # -- working tree ----------------------------------------------------------------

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
                rel = path.relative_to(root).as_posix()
                shown = self.safe(rel)
                if self.name_hit(entry):
                    rep.hit(shown)
                self._scan_entry(rep, path, shown, entry)

    def _scan_entry(self, rep: Report, path: Path, shown: str, entry: str) -> None:
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                if self.name_hit(os.readlink(path)):
                    rep.hit(f"{shown} (link target)")
            elif stat.S_ISREG(info.st_mode):
                if info.st_size > MAX_EXPANDED_BYTES:
                    rep.error(shown, "file too large to scan")
                else:
                    self.scan_blob(rep, shown, entry, path.read_bytes(), 0, Budget())
        except OSError as exc:
            rep.error(shown, f"unreadable ({type(exc).__name__})")

    # -- git history -----------------------------------------------------------------

    def scan_git(
        self, rep: Report, repo: Path, refs: Sequence[str], *, history: bool, messages: bool
    ) -> None:
        shas = [_resolve(repo, ref) for ref in refs]
        selectors = shas if refs else ["--all"]
        seen: set[str] = set()
        if messages:
            self._scan_ref_names(rep, repo, refs)
            for sha in shas or _all_tag_shas(repo):
                self._scan_tag_chain(rep, repo, sha, seen)
        if not (history or messages):
            return
        listing = _git(repo, "rev-list", "--objects", *selectors)
        wanted: dict[str, str] = {}
        for line in listing.decode("utf-8", "surrogateescape").splitlines():
            sha, _, path = line.partition(" ")
            wanted[sha] = path
        hash_len = len(next(iter(wanted), "")) // 2 or 20
        for sha, kind, body in _cat_file(repo, list(wanted)):
            short = sha[:8]
            if kind == "commit" and messages:
                self._scan_object(rep, f"commit {short}", body)
            elif kind == "tag" and messages and sha not in seen:
                seen.add(sha)
                self._scan_object(rep, f"tag object {short}", body)
            elif kind == "tree" and history:
                for entry in _tree_names(body, hash_len):
                    if self.name_hit(entry):
                        rep.hit(f"history path {self.safe(entry)} (tree {short})")
            elif kind == "blob" and history:
                path = wanted[sha]
                label = f"history {self.safe(path)}@{short}" if path else f"history blob {short}"
                if path and self.name_hit(path):
                    rep.hit(label)
                budget = Budget()
                self.scan_blob(rep, label, os.path.basename(path), body, 0, budget)

    def _scan_object(self, rep: Report, label: str, body: bytes) -> None:
        lines = self.bytes_hits(body)
        if lines:
            rep.hit(label, lines)

    def _scan_ref_names(self, rep: Report, repo: Path, refs: Sequence[str]) -> None:
        names = list(refs)
        if not refs:
            out = _git(repo, "for-each-ref", "--format=%(refname)")
            names = out.decode("utf-8", "surrogateescape").splitlines()
        for name in names:
            if self.name_hit(name):
                rep.hit(f"ref name {self.safe(name)}")

    def _scan_tag_chain(self, rep: Report, repo: Path, sha: str, seen: set[str]) -> None:
        while sha and sha not in seen:
            kind = _git(repo, "cat-file", "-t", sha).decode().strip()
            if kind != "tag":
                return
            seen.add(sha)
            body = _git(repo, "cat-file", "tag", sha)
            self._scan_object(rep, f"tag object {sha[:8]}", body)
            first = body.split(b"\n", 1)[0]
            sha = first[7:].decode("ascii", "replace") if first.startswith(b"object ") else ""


# -- helpers --------------------------------------------------------------------------


def _variants(line: str) -> Iterable[str | bytes]:
    """Yield decoded forms of a line (only forms that differ from it)."""
    for marker, decode in (
        ("%", unquote),
        ("\\", lambda t: _ESCAPE.sub(_unescape, t)),
        ("&", html.unescape),
    ):
        if marker in line:
            changed = decode(line)
            if changed != line:
                yield changed
    for token in _BASE64.findall(line):
        decoded = _b64(token)
        if decoded:
            yield decoded
    for token in _HEX.findall(line):
        yield bytes.fromhex(token)


def _unescape(match: re.Match[str]) -> str:
    digits = next(group for group in match.groups() if group)
    try:
        return chr(int(digits, 16))
    except ValueError:
        return match.group(0)


def _b64(token: str) -> bytes | None:
    raw = token.rstrip("=").replace("-", "+").replace("_", "/")
    raw += "=" * (-len(raw) % 4)
    try:
        return base64.b64decode(raw)
    except (binascii.Error, ValueError):
        return None


def _sniff(name: str, data: bytes) -> str | None:
    lowered = name.lower()
    hinted = lowered.endswith(ARCHIVE_SUFFIXES)
    if data.startswith(UNSUPPORTED_MAGIC):
        return "unsupported"
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06") or (
        hinted and lowered.endswith((".zip", ".whl", ".jar", ".egg"))
    ):
        return "zip" if zipfile.is_zipfile(io.BytesIO(data)) else "unreadable"
    for kind, magic, suffixes in (
        ("gzip", b"\x1f\x8b", (".gz", ".tgz")),
        ("bz2", b"BZh", (".bz2", ".tbz2")),
        ("xz", b"\xfd7zXZ\x00", (".xz", ".txz")),
    ):
        if data.startswith(magic) or lowered.endswith(suffixes):
            return kind if data.startswith(magic) else "unreadable"
    if data[257:262] == b"ustar" or lowered.endswith(".tar"):
        return "tar"
    return "unreadable" if hinted else None


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            input=stdin,
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ConfigError(f"git {args[0]} failed ({type(exc).__name__})") from exc
    return done.stdout


def _resolve(repo: Path, ref: str) -> str:
    if not ref or ref.startswith("-"):
        raise ConfigError("a ref must be a non-empty name that does not start with '-'")
    probe = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{object}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0 or not probe.stdout.strip():
        raise ConfigError("a ref to scan does not exist (an unborn branch also fails)")
    return probe.stdout.strip()


def _all_tag_shas(repo: Path) -> list[str]:
    out = _git(repo, "for-each-ref", "--format=%(objectname)", "refs/tags")
    return out.decode().split()


def _cat_file(repo: Path, shas: list[str]) -> Iterable[tuple[str, str, bytes]]:
    if not shas:
        return
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None

    def feed() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(("\n".join(shas) + "\n").encode())
        finally:
            proc.stdin.close()

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    try:
        for _ in shas:
            header = proc.stdout.readline().split()
            if len(header) != 3:
                raise ConfigError("git cat-file returned an unexpected answer")
            sha, kind, size = header[0].decode(), header[1].decode(), int(header[2])
            body = proc.stdout.read(size)
            proc.stdout.read(1)
            yield sha, kind, body
    finally:
        writer.join()
        proc.stdout.close()
        if proc.wait() != 0:
            raise ConfigError("git cat-file failed")


def _tree_names(body: bytes, hash_len: int) -> Iterable[str]:
    position = 0
    while position < len(body):
        space = body.index(b" ", position)
        nul = body.index(b"\x00", space)
        yield body[space + 1 : nul].decode("utf-8", "surrogateescape")
        position = nul + 1 + hash_len


def _git_dir_check(repo: Path) -> None:
    probe = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--git-dir"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        raise ConfigError("--history and --commit-messages need a git repository")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--path", default=".", help="folder (or git repository) to scan")
    parser.add_argument(
        "--history", action="store_true", help="scan file contents and names in history"
    )
    parser.add_argument(
        "--commit-messages",
        action="store_true",
        help="scan commit and tag objects (messages, author, committer) and ref names",
    )
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        help="ref whose history to scan (repeatable; default: all refs)",
    )
    parser.add_argument(
        "--require-terms", action="store_true", help="fail when no term list exists"
    )
    args = parser.parse_args(argv)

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
        scanner = Scanner(terms)
        report = Report()
        scanner.scan_tree(report, root)
        if args.history or args.commit_messages:
            _git_dir_check(root)
            scanner.scan_git(
                report, root, args.ref, history=args.history, messages=args.commit_messages
            )
        elif args.ref:
            raise ConfigError("--ref needs --history or --commit-messages")
    except ConfigError as exc:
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
