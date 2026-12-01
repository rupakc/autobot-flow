#!/usr/bin/env python3
"""Check what a push would send: private terms and secrets in the full history of the refs.

REFS (space separated, from the environment) names the branches or tags to push; the default is
the current branch. The tree must be clean and the history complete and local. Each ref is resolved
once, to an object ID and its commit, and every scanner gets exactly those IDs; at the end the refs
are resolved again and any that moved fail. On success only the scanned IDs are printed. Push those:

    git push origin <object-id>:<full-destination-ref>      (for a tag, the tag object's ID)

Every file must be UTF-8 text and no path may end in .p12 or .pfx. Secrets: every blob, commit and
tag object, every tree's file names and the ref names are cut into overlapping chunks (48 KiB with
12 KiB overlap: a secret under 8 KiB lies in one chunk, a longer one can be missed). Each chunk is
written under five neutral names (.txt, .php, .tf, .yaml, nuget.config), the only names the default
gitleaks rules with a path condition care about, and scanned in one run with the pinned gitleaks.
Each file ends with a filler line and its own fake token; gitleaks must report exactly one finding
per token (so every chunk was read to its end under every name) and nothing else, and its byte count
must equal the size of the files written. The config is fixed (CONFIG), and reviewed findings are
read only from the commits being pushed. Use --gitleaks-only in CI.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import secrets
import signal
import string
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

import fetch_gitleaks
import git_safe

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAX_OBJECT = 64 << 20  # one file version; a larger one fails the check
MAX_TOTAL = 128 << 20  # object data in one run (it is written five times, with overlap)
TIMEOUT = 1800  # seconds for the gitleaks run
CHUNK_BYTES = 48 * 1024  # each chunk file stays under 64 KiB with header, filler and token
OVERLAP_BYTES = 12 * 1024
HEADER = "autobot-flow chunk\n"  # neutral first line: file-type sniffing cannot skip the file
FILLER = ". . .\n"  # keeps a trailing `API_KEY=` from reading the token as its value
NAMES = ("txt/{}.txt", "php/{}.php", "tf/{}.tf", "yaml/{}.yaml", "nuget/{}/nuget.config")
CANARY_RULE = "github-pat"
CONFIG = "[extend]\nuseDefault = true\n"  # the only config a scan ever uses
KEY_STORES = (".p12", ".pfx")  # pkcs12-file matches the name only, so it cannot be scanned for
_BYTES = re.compile(r"scanned ~(\d+) bytes")


class PrepushError(Exception):
    """The check cannot run or cannot be trusted. The message never contains user data."""


@dataclass(frozen=True)
class Chunk:
    object_id: str
    canary_line: int
    size: int
    kind: str = "blob"
    first_line: int = 1  # line of the original object where this chunk's text begins
    shift: int = 0  # bytes of that line that come before the chunk (it may start mid-line)


# -- chunks ----------------------------------------------------------------------------------


def _boundary(data: bytes, pos: int) -> int:
    while 0 < pos < len(data) and data[pos] & 0xC0 == 0x80:  # never split a UTF-8 character
        pos -= 1
    return pos


def chunk_spans(data: bytes) -> list[tuple[int, int]]:
    """Start and end of overlapping chunks of at most CHUNK_BYTES, never inside a character."""
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        end = (
            len(data) if len(data) - start <= CHUNK_BYTES else _boundary(data, start + CHUNK_BYTES)
        )
        spans.append((start, end))
        if end >= len(data):
            return spans
        start = _boundary(data, end - OVERLAP_BYTES)


def make_canary() -> str:
    """A random token the default github-pat rule always flags."""
    return "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


def write_chunks(out: Path, objects: Iterable[tuple[str, str, bytes]]) -> dict[str, Chunk]:
    """Write every chunk under every name; return what must be found, keyed by relative path."""
    manifest: dict[str, Chunk] = {}
    number = 0
    for object_id, kind, data in objects:
        for start, end in chunk_spans(data):
            text = HEADER + data[start:end].decode("utf-8")
            text += "" if text.endswith("\n") else "\n"
            text += FILLER
            where = data.count(b"\n", 0, start) + 1, start - (data.rfind(b"\n", 0, start) + 1)
            for template in NAMES:
                raw = (text + make_canary() + "\n").encode("utf-8")
                relative = template.format(f"c{number:08d}")
                folder = out
                for part in Path(relative).parent.parts:  # every level private, not just the last
                    folder = folder / part
                    folder.mkdir(mode=0o700, exist_ok=True)
                fd = os.open(out / relative, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                line = text.count("\n") + 1
                manifest[relative] = Chunk(object_id, line, len(raw), kind, *where)
            number += 1
    return manifest


Position = tuple[int, int, int, int]


def _position(chunk: Chunk, finding: dict[str, object]) -> Position:
    """Where a finding lies in the original object, whatever chunk and name it was found in."""

    def at(line: object, column: object) -> tuple[int, int]:
        relative = int(str(line)) - 2  # line 1 of a chunk file is the neutral header
        return chunk.first_line + relative, int(str(column)) + (chunk.shift if relative == 0 else 0)

    return (
        *at(finding["StartLine"], finding["StartColumn"]),
        *at(finding["EndLine"], finding["EndColumn"]),
    )


def check_report(
    out: Path,
    manifest: dict[str, Chunk],
    findings: list[dict[str, object]],
    reviewed: dict[tuple[str, str], int] | None = None,
) -> int:
    """Exactly one finding per fake token (in every chunk under every name), and nothing else.

    A plain finding's position gives the exact text it matched, so the copies reported for
    overlapping chunks and the five names count once. That is not true of a finding in decoded
    text (it has tags and the position of its whole encoded block), a position repeated in one
    file, or a match that starts in the line we added before the text. Those could be several
    secrets, so then nothing excuses that blob and rule. Otherwise a blob's findings of one rule
    are excused only if a reviewed entry has exactly that blob, rule and count. Returns how many
    were excused."""
    reviewed = reviewed or {}
    by_file: dict[str, list[dict[str, object]]] = {}
    for finding in findings:
        # realpath: Windows may report a short (RUNNER~1) or differently cased folder name
        found_at, root = os.path.realpath(str(finding["File"])), os.path.realpath(out)
        relative = Path(os.path.relpath(found_at, root)).as_posix()
        by_file.setdefault(relative, []).append(finding)
    if set(by_file) - set(manifest):
        raise PrepushError("incomplete: gitleaks reported a file that was not written")
    missing = 0
    distinct: dict[tuple[str, str], set[Position]] = {}
    uncountable: set[tuple[str, str]] = set()
    for relative, chunk in manifest.items():
        found = by_file.get(relative, [])
        canaries = [
            f for f in found if f["RuleID"] == CANARY_RULE and f["StartLine"] == chunk.canary_line
        ]
        missing += len(canaries) != 1
        seen: set[tuple[str, Position]] = set()
        for f in (f for f in found if f not in canaries):
            rule, position = str(f["RuleID"]), _position(chunk, f)
            added = (int(str(f["StartLine"])), int(str(f["StartColumn"]))) < (2, 2)
            if f.get("Tags") != [] or (rule, position) in seen or added:
                uncountable.add((chunk.object_id, rule))
            seen.add((rule, position))
            distinct.setdefault((chunk.object_id, rule), set()).add(position)
    if missing:
        raise PrepushError(f"incomplete: gitleaks did not read {missing} of {len(manifest)} files")
    blobs = {c.object_id for c in manifest.values() if c.kind == "blob"}
    used, blocked = 0, set()
    for (object_id, rule), positions in distinct.items():
        key = (object_id, rule)
        if object_id in blobs and key not in uncountable and reviewed.get(key) == len(positions):
            used += len(positions)
        else:
            blocked.add((object_id[:8], rule))
    if blocked:
        rules, ids = sorted({r for _, r in blocked}), sorted({i for i, _ in blocked})
        note = "; encoded or repeated findings cannot be counted or excused" if uncountable else ""
        raise PrepushError(f"gitleaks found secrets (rules {rules}) in {ids}{note}")
    stale = [k for k in reviewed if k[0] in blobs and (k not in distinct)]
    if stale:
        raise PrepushError(
            "a reviewed finding no longer matches its blob (remove or fix the entry)"
        )
    return used


REVIEWED_FILE = ".gitleaks-reviewed.toml"
_ENTRY_FIELDS = {"blob", "rule", "count", "reason"}


def committed_file(repo: Path, commit: str, name: str) -> bytes | None:
    """A top-level file in that commit, never the working tree or index; None if it is missing."""
    listing = git_safe.run(repo, "ls-tree", "-z", "--full-tree", commit, "--", name)
    if not listing:
        return None
    rows = listing.split(b"\0")[:-1]
    if len(rows) != 1 or not rows[0].startswith(b"100644 blob "):
        raise PrepushError(f"{name} must be one regular file (mode 100644)")
    ((_, _, body),) = git_safe.batch(repo, [rows[0].split()[2].decode()], MAX_OBJECT)
    if body is None:
        raise PrepushError(f"{name} is too large")
    return body


def load_reviewed(repo: Path, commits: Sequence[str]) -> dict[tuple[str, str], int]:
    """Reviewed false positives: exact blob ID, rule ID and finding count, each with a reason.

    They come from the commits being pushed, which must all have the same file or all lack it."""
    versions = {committed_file(repo, commit, REVIEWED_FILE) for commit in commits}
    if len(versions) != 1:
        raise PrepushError(f"{REVIEWED_FILE} must be the same in every selected ref")
    body = versions.pop()
    if body is None:
        return {}
    try:
        data = tomllib.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PrepushError(f"{REVIEWED_FILE} cannot be read") from exc
    entries = data.get("finding", [])
    if set(data) - {"finding"} or not isinstance(entries, list):
        raise PrepushError(f"{REVIEWED_FILE} must hold only [[finding]] entries")
    reviewed: dict[tuple[str, str], int] = {}
    for entry in entries:
        if not (isinstance(entry, dict) and set(entry) == _ENTRY_FIELDS):
            raise PrepushError(
                f"{REVIEWED_FILE}: each entry needs exactly blob, rule, count, reason"
            )
        blob, rule, count, reason = (entry[k] for k in ("blob", "rule", "count", "reason"))
        if not (
            isinstance(blob, str) and git_safe.OBJECT_ID.fullmatch(blob)
            and isinstance(rule, str) and re.fullmatch(r"[a-z0-9-]+", rule)
            and type(count) is int and count >= 1
            and isinstance(reason, str) and reason.strip()
        ):  # fmt: skip
            raise PrepushError(f"{REVIEWED_FILE}: an entry is invalid")
        if (blob, rule) in reviewed:
            raise PrepushError(f"{REVIEWED_FILE}: duplicate entry")
        reviewed[(blob, rule)] = count
    return reviewed


# -- gitleaks --------------------------------------------------------------------------------


def _text_objects(
    repo: Path, ids: Sequence[str], names: Sequence[str]
) -> Iterator[tuple[str, str, bytes]]:
    """Blobs, commits and tags as they are; trees as their entry names; then the ref names.

    File names and ref names are pushed too, and gitleaks never reads them as content."""
    total = 0
    for sha, kind, body in git_safe.batch(repo, ids, MAX_OBJECT):
        if body is None:
            raise PrepushError(f"{kind} {sha[:8]} is too large to scan")
        if kind == "tree":
            entries = [n for n, _, _ in git_safe.tree_entries(body, len(sha) // 2)]
            if any(n.lower().endswith(KEY_STORES) for n in entries):
                raise PrepushError(
                    f"tree {sha[:8]} has a path ending in .p12 or .pfx (not printed)"
                )
            body = "".join(f"{n}\n" for n in entries).encode("utf-8", "surrogateescape")
        problem = git_safe.text_problem(body)
        if problem:
            raise PrepushError(f"{kind} {sha[:8]} is not a text file ({problem})")
        total += len(body)
        if total > MAX_TOTAL:
            raise PrepushError("too much data to scan in one run")
        yield sha, kind, body
    yield "refs", "refs", "".join(f"{n}\n" for n in names).encode("utf-8")


def scan_objects(
    repo: Path,
    tips: Sequence[str],
    names: Sequence[str],
    gitleaks: Path,
    reviewed: dict[tuple[str, str], int] | None = None,
) -> None:
    ids = dict.fromkeys(
        [*(t for tip in tips for t in git_safe.tag_chain(repo, tip)[0]), *tips,
         *git_safe.rev_list_objects(repo, tips)]
    )  # fmt: skip
    env = git_safe.clean_env({k: v for k, v in os.environ.items() if not k.startswith("GITLEAKS_")})
    env["NO_COLOR"] = "1"
    with tempfile.TemporaryDirectory(prefix="autobot-flow-secrets-") as tmp:  # mode 0700
        root = Path(tmp)
        for folder in ("objects", "ignore"):
            (root / folder).mkdir(mode=0o700)
        manifest = write_chunks(root / "objects", _text_objects(repo, list(ids), names))
        report, config = root / "report.json", root / "config.toml"
        config.write_text(CONFIG, encoding="utf-8")
        command = [
            str(gitleaks), "dir", "--redact", "--no-banner", "--ignore-gitleaks-allow",
            "--exit-code", "2", "--config", str(config),
            "--gitleaks-ignore-path", str(root / "ignore"),
            "--report-format", "json", "--report-path", str(report), str(root / "objects"),
        ]  # fmt: skip
        try:
            done = subprocess.run(
                command, capture_output=True, text=True, env=env, cwd=root, timeout=TIMEOUT
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PrepushError(f"gitleaks could not run ({type(exc).__name__})") from exc
        output = done.stdout + done.stderr
        scanned = _BYTES.search(output)
        if done.returncode not in (0, 2):  # a tool failure; findings are never echoed
            print(output.rstrip())
        if done.returncode != 2 or not scanned or not report.is_file():
            raise PrepushError("gitleaks failed or found none of the fake tokens")
        if int(scanned.group(1)) != sum(c.size for c in manifest.values()):
            raise PrepushError("incomplete: gitleaks scanned a different number of bytes")
        found = json.loads(report.read_text(encoding="utf-8"))
        used = check_report(root / "objects", manifest, found, reviewed)
    print(f"reviewed findings used: {used}")
    print(f"object scan: passed ({len(manifest) // len(NAMES)} chunks x {len(NAMES)} names, "
          f"{len(ids)} objects and ref names)")  # fmt: skip


# -- the rest ----------------------------------------------------------------------------------


def refs_to_push(repo: Path) -> list[str]:
    refs = os.environ.get("REFS", "").split()
    if refs:
        return refs
    try:
        return [git_safe.run(repo, "symbolic-ref", "-q", "HEAD").decode().strip()]
    except git_safe.GitError as exc:
        raise PrepushError("no current branch (detached HEAD?); set REFS") from exc


def check_config(repo: Path, commits: Sequence[str]) -> None:
    """Refuse pushed gitleaks settings that differ from CONFIG, although scans never use them."""
    for commit in commits:
        if committed_file(repo, commit, ".gitleaksignore") is not None:
            raise PrepushError(".gitleaksignore is not allowed: it could hide a finding")
        body = committed_file(repo, commit, ".gitleaks.toml")
        if body is None:
            continue
        try:
            settings = tomllib.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise PrepushError("the gitleaks config cannot be read") from exc
        settings.pop("title", None)
        if settings != tomllib.loads(CONFIG):
            raise PrepushError(
                "the gitleaks config must be exactly: extend = { useDefault = true }"
            )


def scan_terms(repo: Path, resolved: Sequence[git_safe.Resolved]) -> int:
    command = [
        sys.executable, str(HERE / "check_private_terms.py"), "--require-terms", "--history",
        "--commit-messages", "--path", str(repo),
    ]  # fmt: skip
    for r in resolved:
        command += ["--ref", r.ref, "--tip", r.tip]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    print((done.stdout + done.stderr).rstrip())
    return done.returncode


def _terminate(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt  # unwinds through the context managers that delete temporary files


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", default=".", type=Path)
    parser.add_argument("--gitleaks-only", action="store_true", help="skip the term scan (CI)")
    parser.add_argument("--gitleaks", type=Path, help="gitleaks binary (default: the pinned one)")
    parser.add_argument("--tools-dir", type=Path, default=ROOT / ".tools")
    args = parser.parse_args(argv)
    repo: Path = args.repo
    handled = [s for s in (signal.SIGTERM, getattr(signal, "SIGHUP", None)) if s is not None]
    previous = {s: signal.signal(s, _terminate) for s in handled}
    try:
        if git_safe.run(repo, "status", "--porcelain", "--untracked-files=all"):
            raise PrepushError("the working tree is not clean")
        git_safe.require_complete_history(repo)
        resolved = list(dict.fromkeys(git_safe.resolve_ref(repo, n) for n in refs_to_push(repo)))
        commits = [r.commit for r in resolved]
        check_config(repo, commits)
        reviewed = load_reviewed(repo, commits)
        binary = args.gitleaks or fetch_gitleaks.ensure_gitleaks(
            args.tools_dir, platform.system(), platform.machine()
        )
        terms_failed = False if args.gitleaks_only else bool(scan_terms(repo, resolved))
        tips, names = [r.tip for r in resolved], [r.ref for r in resolved]
        scan_objects(repo, tips, names, binary, reviewed)
        if [git_safe.resolve_ref(repo, r.ref) for r in resolved] != resolved:
            raise PrepushError("a ref moved during the scan; nothing is approved")
    except KeyboardInterrupt:
        print("prepush: interrupted; temporary files were removed", file=sys.stderr)
        return 130
    except (PrepushError, git_safe.GitError, fetch_gitleaks.FetchError) as exc:
        print(f"prepush: FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    if terms_failed:
        print("prepush: FAILED: the private-term scan failed", file=sys.stderr)
        return 1
    for r in resolved:
        print(f"scanned {r.tip} (commit {r.commit})")
    print("prepush: passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
