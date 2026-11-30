#!/usr/bin/env python3
"""Check what a push would send: private terms and secrets in the full history of the refs.

REFS (environment variable, space separated) names the branches or tags to push; the default is
the current branch. The working tree must be clean and the history complete and local (no shallow
clone, grafts, partial clone or alternates). Each ref is resolved once, to an object ID and its
commit, and both scanners get exactly those IDs. At the end the refs are resolved again and any
that moved fail the check. On success only the scanned IDs are printed. Push exactly those:

    git push origin <object-id>:<full-destination-ref>      (for a tag, the tag object's ID)

Every file in the repository must be UTF-8 text. Secrets are checked twice with the pinned
gitleaks, and both scans must pass:
1. history: `gitleaks git` over the resolved commits, with real paths (path-based rules apply).
   gitleaks must report scanning exactly as many commits as `git rev-list --count` expects.
2. objects: every blob, commit and tag object, every tree's file names and the ref names (gitleaks
   reads neither from history) are cut into overlapping chunks under 64 KiB, each
   with a neutral name and first line and a unique fake token on its last line. gitleaks must
   report exactly one finding for each fake token (proving the whole chunk was read) and none
   other, and its byte count must equal the size of the chunks written.

Secrets inside compressed archives or images are not found (such files are refused anyway).
Use --gitleaks-only in CI.
"""

from __future__ import annotations

import argparse
import json
import math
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
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

import fetch_gitleaks
import git_safe

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAX_OBJECT = 64 << 20  # one file version; a larger one fails the check
MAX_TOTAL = 1 << 30  # all object data in one run
TIMEOUT = 1800  # seconds for one gitleaks run
CHUNK_BYTES = 48 * 1024  # each chunk file stays under 64 KiB with header and fake token
OVERLAP_BYTES = 12 * 1024  # a secret shorter than 8 KiB always lies inside one chunk
HEADER = "autobot-flow chunk\n"  # neutral first line: file-type sniffing cannot skip the file
CANARY_RULE = "github-pat"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_BYTES = re.compile(r"scanned ~(\d+) bytes")
_COMMITS = re.compile(r"(\d+) commits scanned")


class PrepushError(Exception):
    """The check cannot run or cannot be trusted. The message never contains user data."""


@dataclass(frozen=True)
class Chunk:
    object_id: str
    canary_line: int
    size: int


def _between_scans() -> None:
    """Hook between the term scan and the secret scans (tests move refs here)."""


# -- chunks ----------------------------------------------------------------------------------


def _boundary(data: bytes, pos: int) -> int:
    while 0 < pos < len(data) and data[pos] & 0xC0 == 0x80:  # never split a UTF-8 character
        pos -= 1
    return pos


def chunk_text(data: bytes) -> list[bytes]:
    """Cut text into overlapping chunks of at most CHUNK_BYTES, never inside a character."""
    chunks: list[bytes] = []
    start = 0
    while True:
        end = (
            len(data) if len(data) - start <= CHUNK_BYTES else _boundary(data, start + CHUNK_BYTES)
        )
        chunks.append(data[start:end])
        if end >= len(data):
            return chunks
        start = _boundary(data, end - OVERLAP_BYTES)


def make_canary() -> str:
    """A random token the default rules always flag (entropy checked)."""
    while True:
        token = "ghp_" + "".join(
            secrets.choice(string.ascii_letters + string.digits) for _ in range(36)
        )
        counts = Counter(token[4:])
        if -sum(c / 36 * math.log2(c / 36) for c in counts.values()) > 4:
            return token


def write_chunks(out: Path, objects: Iterable[tuple[str, bytes]]) -> dict[str, Chunk]:
    """Write every chunk of every object under a neutral name; return what must be found."""
    manifest: dict[str, Chunk] = {}
    for object_id, data in objects:
        for part in chunk_text(data):
            text = HEADER + part.decode("utf-8")
            if not text.endswith("\n"):
                text += "\n"
            line = text.count("\n") + 1
            name = f"c{len(manifest):08d}"
            fd = os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write((text + make_canary() + "\n").encode("utf-8"))
            manifest[name] = Chunk(object_id, line, (out / name).stat().st_size)
    return manifest


def verify_written(out: Path, manifest: dict[str, Chunk]) -> int:
    """Fail unless exactly the expected chunks exist with the expected sizes; return their bytes."""
    on_disk = {e.name: e.stat().st_size for e in os.scandir(out)}
    if on_disk != {name: chunk.size for name, chunk in manifest.items()} or not manifest:
        raise PrepushError("incomplete: the chunks on disk are not the chunks expected")
    return sum(on_disk.values())


def check_report(manifest: dict[str, Chunk], findings: list[dict[str, object]]) -> None:
    """Exactly one finding per fake token, and nothing else, or fail."""
    by_file: dict[str, list[dict[str, object]]] = {}
    for finding in findings:
        by_file.setdefault(Path(str(finding["File"])).name, []).append(finding)
    missing = leaks = 0
    leaked: set[str] = set()
    for name, chunk in manifest.items():
        found = by_file.get(name, [])
        canaries = [
            f for f in found if f["RuleID"] == CANARY_RULE and f["StartLine"] == chunk.canary_line
        ]
        missing += len(canaries) != 1
        if len(found) > len(canaries):
            leaks += len(found) - len(canaries)
            leaked.add(chunk.object_id[:8])
    if set(by_file) - set(manifest):
        raise PrepushError("incomplete: gitleaks reported a file that was not written")
    if missing:
        raise PrepushError(f"incomplete: gitleaks did not read {missing} of {len(manifest)} chunks")
    if leaks:
        raise PrepushError(f"gitleaks found {leaks} secrets in objects {sorted(leaked)} (redacted)")


# -- gitleaks --------------------------------------------------------------------------------


def _gitleaks(command: list[str], cwd: Path) -> tuple[int, str]:
    env = git_safe.clean_env({k: v for k, v in os.environ.items() if not k.startswith("GITLEAKS_")})
    env["NO_COLOR"] = "1"
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, env=env, cwd=cwd, timeout=TIMEOUT, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrepushError(f"gitleaks could not run ({type(exc).__name__})") from exc
    output = _ANSI.sub("", done.stdout + done.stderr).rstrip()
    if done.returncode not in (0, 2):  # a tool failure; findings are summarised without file names
        print(output)
    return done.returncode, output


def _common(gitleaks: Path, config: Path, ignore_dir: Path) -> list[str]:
    return [
        str(gitleaks), "--redact", "--no-banner", "--ignore-gitleaks-allow", "--exit-code", "2",
        "--config", str(config.resolve()), "--gitleaks-ignore-path", str(ignore_dir),
    ]  # fmt: skip


def scan_history(repo: Path, commits: Sequence[str], gitleaks: Path, config: Path) -> None:
    """Scan the log with real paths. It proves the expected commits were covered, nothing more."""
    expected = git_safe.commit_count(repo, commits)
    with tempfile.TemporaryDirectory(prefix="autobot-flow-secrets-") as tmp:
        command = _common(gitleaks, config, Path(tmp))
        command.insert(1, "git")
        report = Path(tmp) / "report.json"
        command += ["--report-format", "json", "--report-path", str(report)]
        command += [
            "--log-opts",
            f"-m --text --full-history {' '.join(commits)} --",
            str(repo.resolve()),
        ]
        code, output = _gitleaks(command, Path(tmp))
        if code == 2 and report.is_file():
            for f in json.loads(report.read_text(encoding="utf-8")):  # no file names: may leak
                where = f"commit {str(f['Commit'])[:8]}, line {f['StartLine']}"
                print(f"secret: rule {f['RuleID']}, {where}")
    if code == 2:
        raise PrepushError("gitleaks found secrets in the history (redacted)")
    scanned = _COMMITS.search(output)
    if code != 0 or not scanned or int(scanned.group(1)) != expected:
        raise PrepushError("gitleaks failed or did not cover the expected commits")
    print(f"history scan: passed ({expected} commits)")


def _text_objects(
    repo: Path, ids: Sequence[str], names: Sequence[str]
) -> Iterator[tuple[str, bytes]]:
    """Blobs, commits and tags as they are; trees as their entry names; then the ref names.

    File names and ref names are pushed too, and gitleaks never reads them from the history."""
    total = 0
    for sha, kind, body in git_safe.batch(repo, ids, MAX_OBJECT):
        if body is not None and kind == "tree":
            body = "".join(
                f"{n}\n" for n, _, _ in git_safe.tree_entries(body, len(sha) // 2)
            ).encode("utf-8", "surrogateescape")
        if body is None:
            raise PrepushError(f"{kind} {sha[:8]} is too large to scan")
        problem = git_safe.text_problem(body)
        if problem:
            raise PrepushError(f"{kind} {sha[:8]} is not a text file ({problem})")
        total += len(body)
        if total > MAX_TOTAL:
            raise PrepushError("too much data to scan in one run")
        yield sha, body
    yield "refs", "".join(f"{n}\n" for n in names).encode("utf-8")


def scan_objects(
    repo: Path, tips: Sequence[str], names: Sequence[str], gitleaks: Path, config: Path
) -> None:
    """Scan every object's content, file names and ref names, proving each chunk was read."""
    ids = dict.fromkeys(
        [*(t for tip in tips for t in git_safe.tag_chain(repo, tip)[0]), *tips,
         *git_safe.rev_list_objects(repo, tips)]
    )  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="autobot-flow-secrets-") as tmp:  # mode 0700
        root = Path(tmp)
        (root / "objects").mkdir(mode=0o700)
        (root / "ignore").mkdir(mode=0o700)
        manifest = write_chunks(root / "objects", _text_objects(repo, list(ids), names))
        expected_bytes = verify_written(root / "objects", manifest)
        command = _common(gitleaks, config, root / "ignore")
        command.insert(1, "dir")
        command += ["--report-format", "json", "--report-path", str(root / "report.json")]
        code, output = _gitleaks([*command, str(root / "objects")], root)
        scanned = _BYTES.search(output)
        report = root / "report.json"
        if code != 2 or not scanned or not report.is_file():
            raise PrepushError("gitleaks failed or found none of the fake tokens")
        if int(scanned.group(1)) != expected_bytes:
            raise PrepushError("incomplete: gitleaks scanned a different number of bytes")
        check_report(manifest, json.loads(report.read_text(encoding="utf-8")))
    print(f"object scan: passed ({len(manifest)} chunks of {len(ids)} objects and ref names)")


# -- the rest ----------------------------------------------------------------------------------


def refs_to_push(repo: Path) -> list[str]:
    refs = os.environ.get("REFS", "").split()
    if refs:
        return refs
    try:
        return [git_safe.run(repo, "symbolic-ref", "-q", "HEAD").decode().strip()]
    except git_safe.GitError as exc:
        raise PrepushError("no current branch (detached HEAD?); set REFS") from exc


def check_config(repo: Path) -> Path:
    """Use the repository's gitleaks config only if it is exactly the default rules."""
    if (repo / ".gitleaksignore").exists():
        raise PrepushError(".gitleaksignore is not allowed: it could hide a finding")
    config = repo / ".gitleaks.toml"
    if not config.is_file():
        config = ROOT / ".gitleaks.toml"
    try:
        settings = tomllib.loads(config.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PrepushError("the gitleaks config cannot be read") from exc
    settings.pop("title", None)
    if settings != {"extend": {"useDefault": True}}:
        raise PrepushError("the gitleaks config must be exactly: extend = { useDefault = true }")
    return config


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
    previous = signal.signal(signal.SIGTERM, _terminate)
    try:
        if git_safe.run(repo, "status", "--porcelain", "--untracked-files=all"):
            raise PrepushError("the working tree is not clean")
        git_safe.require_complete_history(repo)
        resolved = list(dict.fromkeys(git_safe.resolve_ref(repo, n) for n in refs_to_push(repo)))
        config = check_config(repo)
        binary = args.gitleaks or fetch_gitleaks.ensure_gitleaks(
            args.tools_dir, platform.system(), platform.machine()
        )
        terms_failed = False if args.gitleaks_only else bool(scan_terms(repo, resolved))
        _between_scans()
        scan_history(repo, [r.commit for r in resolved], binary, config)
        scan_objects(repo, [r.tip for r in resolved], [r.ref for r in resolved], binary, config)
        if [git_safe.resolve_ref(repo, r.ref) for r in resolved] != resolved:
            raise PrepushError("a ref moved during the scan; nothing is approved")
    except KeyboardInterrupt:
        print("prepush: interrupted; temporary files were removed", file=sys.stderr)
        return 130
    except (PrepushError, git_safe.GitError, fetch_gitleaks.FetchError) as exc:
        print(f"prepush: FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)
    if terms_failed:
        print("prepush: FAILED: the private-term scan failed", file=sys.stderr)
        return 1
    for r in resolved:
        print(f"scanned {r.tip} (commit {r.commit})")
    print("prepush: passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
