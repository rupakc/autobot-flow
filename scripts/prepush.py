#!/usr/bin/env python3
"""Check what a push would send: private terms and secrets in the full history of each ref.

REFS (environment variable, space separated) names the refs to push; the default is the current
branch. The working tree must be clean. Every ref is resolved to an object ID first, and git is
run so that replace refs and repository-selecting GIT_* variables cannot change what is scanned.

Secrets: every file version (blob), commit and tag object reachable from the refs is written to
a private temporary folder under its object ID (no path, no extension) and scanned with the
pinned gitleaks, with `gitleaks:allow` comments ignored and all matches redacted. Secrets inside
compressed archives or images are not found. Use --gitleaks-only in CI.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from pathlib import Path

import fetch_gitleaks
import git_safe

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
MAX_OBJECT = 64 << 20  # one file version; a larger one fails the check
MAX_TOTAL = 1 << 30  # everything written for gitleaks in one run
TIMEOUT = 1800  # seconds for the gitleaks run
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_SCANNED = re.compile(r"scanned ~(\d+) bytes")


class PrepushError(Exception):
    """The check cannot run or cannot be trusted. The message never contains user data."""


def refs_to_push(repo: Path) -> list[str]:
    refs = os.environ.get("REFS", "").split()
    if refs:
        return refs
    try:
        branch = git_safe.run(repo, "symbolic-ref", "--short", "-q", "HEAD").decode().strip()
    except git_safe.GitError as exc:
        raise PrepushError("no current branch (detached HEAD?); set REFS") from exc
    return [branch]


def check_config(repo: Path) -> Path:
    """Use the repository's gitleaks config only if it adds no exceptions."""
    if (repo / ".gitleaksignore").exists():
        raise PrepushError(".gitleaksignore is not allowed: it could hide a finding")
    config = repo / ".gitleaks.toml"
    if not config.is_file():
        config = ROOT / ".gitleaks.toml"
    try:
        settings = tomllib.loads(config.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PrepushError("the gitleaks config cannot be read") from exc
    for key in settings:
        if key not in ("title", "extend"):
            raise PrepushError(f"unexpected setting in .gitleaks.toml (allowlist?): {key}")
    if set(settings.get("extend", {})) - {"useDefault"}:
        raise PrepushError("the gitleaks config may only extend the default rules")
    return config


def scan_secrets(repo: Path, tips: Sequence[str], gitleaks: Path, config: Path) -> None:
    objects = [sha for sha, _ in git_safe.rev_list_objects(repo, tips)]
    ids = dict.fromkeys([*(c for t in tips for c in git_safe.tag_chain(repo, t)), *tips, *objects])
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GITLEAKS_", "GIT_"))}
    env["NO_COLOR"] = "1"
    with tempfile.TemporaryDirectory(prefix="autobot-flow-secrets-") as tmp:  # mode 0700
        written = total = 0
        for sha, kind, body in git_safe.batch(repo, list(ids), MAX_OBJECT):
            if kind == "tree":
                continue
            if body is None:
                raise PrepushError("a file version is too large to scan")
            total += len(body)
            if total > MAX_TOTAL:
                raise PrepushError("too much data to scan in one run")
            fd = os.open(os.path.join(tmp, sha), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
            written += 1
        if not written:
            raise PrepushError("nothing to scan")
        command = [
            str(gitleaks), "dir", "--redact", "--no-banner", "--ignore-gitleaks-allow",
            "--config", str(config.resolve()), "--gitleaks-ignore-path", tmp,
            "--exit-code", "2", tmp,
        ]  # fmt: skip
        try:
            done = subprocess.run(
                command,
                capture_output=True,
                text=True,
                env=env,
                cwd=tmp,
                timeout=TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PrepushError(f"gitleaks could not run ({type(exc).__name__})") from exc
    output = _ANSI.sub("", done.stdout + done.stderr)
    print(output.rstrip())
    if done.returncode == 2:  # --exit-code 2: leaks; any other failure (1) is a tool error
        raise PrepushError("gitleaks found secrets (matches are redacted)")
    scanned = _SCANNED.search(output)
    if done.returncode != 0 or not scanned or int(scanned.group(1)) == 0:
        raise PrepushError("gitleaks failed or scanned nothing")
    print(f"gitleaks: passed ({written} objects)")


def scan_terms(repo: Path, refs: Sequence[str]) -> int:
    command = [
        sys.executable, str(HERE / "check_private_terms.py"), "--require-terms", "--history",
        "--commit-messages", "--path", str(repo),
    ]  # fmt: skip
    for ref in refs:
        command += ["--ref", ref]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    print((done.stdout + done.stderr).rstrip())
    return done.returncode


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", default=".", type=Path)
    parser.add_argument("--gitleaks-only", action="store_true", help="skip the term scan (CI)")
    parser.add_argument("--gitleaks", type=Path, help="gitleaks binary (default: the pinned one)")
    parser.add_argument("--tools-dir", type=Path, default=ROOT / ".tools")
    args = parser.parse_args(argv)
    repo: Path = args.repo
    try:
        if git_safe.run(repo, "status", "--porcelain", "--untracked-files=all"):
            raise PrepushError("the working tree is not clean")
        refs = refs_to_push(repo)
        tips = [git_safe.resolve(repo, ref) for ref in refs]
        config = check_config(repo)
        failed = False if args.gitleaks_only else bool(scan_terms(repo, refs))
        binary = args.gitleaks or fetch_gitleaks.ensure_gitleaks(
            args.tools_dir, platform.system(), platform.machine()
        )
        scan_secrets(repo, tips, binary, config)
    except (PrepushError, git_safe.GitError, fetch_gitleaks.FetchError) as exc:
        print(f"prepush: FAILED: {exc}", file=sys.stderr)
        return 1
    if failed:
        print("prepush: FAILED: the private-term scan failed", file=sys.stderr)
        return 1
    print("prepush: passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
