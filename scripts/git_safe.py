"""Run git the way a push would see the repository, and resolve refs to object IDs.

Repository-selecting GIT_* variables are dropped and replace refs are disabled, so a scan
sees the same history that a push sends. Used by check_private_terms.py and prepush.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import IO

_HEX_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class GitError(Exception):
    """A git command failed or a ref is unusable. The message never contains user data."""


def clean_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items()}
    for key in [k for k in env if k.startswith("GIT_")]:
        del env[key]
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def run(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            input=stdin,
            capture_output=True,
            check=True,
            env=clean_env(),
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise GitError(f"git {args[0]} failed ({type(exc).__name__})") from exc
    return done.stdout


def resolve(repo: Path, ref: str) -> str:
    """Return the object ID (commit or tag) a ref name points to.

    Revision expressions are rejected, and the ref must lead to a commit."""
    if not ref or ref.startswith("-"):
        raise GitError("a ref must be a non-empty name that does not start with '-'")
    if not _HEX_ID.fullmatch(ref):
        try:
            run(repo, "check-ref-format", "--allow-onelevel", ref)
        except GitError as exc:
            raise GitError("a ref must be a plain ref name, not a revision expression") from exc
    try:
        run(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        return run(repo, "rev-parse", "--verify", "--quiet", ref).decode().strip()
    except GitError as exc:
        raise GitError("a ref to scan does not exist or is not a commit (unborn?)") from exc


def all_tips(repo: Path) -> list[str]:
    """Object IDs of every ref (commits and tag objects)."""
    out = run(repo, "for-each-ref", "--format=%(objectname)")
    return sorted(set(out.decode().split()))


def ref_names(repo: Path) -> list[str]:
    return run(repo, "for-each-ref", "--format=%(refname)").decode("utf-8", "replace").splitlines()


def tag_chain(repo: Path, tip: str) -> list[str]:
    """The tag objects from a tip down to the first non-tag object (empty for a commit)."""
    chain: list[str] = []
    sha = tip
    while True:
        ((_, kind, body),) = batch(repo, [sha], 1 << 20)
        if kind != "tag" or body is None:
            return chain
        chain.append(sha)
        sha = body.split(b"\n", 1)[0][len(b"object ") :].decode()


def rev_list_objects(repo: Path, tips: Sequence[str]) -> list[tuple[str, str]]:
    """Every object reachable from the tips, as (id, first path or '')."""
    if not tips:
        return []
    out = run(repo, "rev-list", "--objects", *tips)
    pairs = []
    for line in out.decode("utf-8", "surrogateescape").splitlines():
        sha, _, path = line.partition(" ")
        pairs.append((sha, path))
    return pairs


def batch(
    repo: Path, shas: Sequence[str], max_size: int
) -> Iterator[tuple[str, str, bytes | None]]:
    """Yield (id, type, body) for each object. Body is None when it is larger than max_size."""
    if not shas:
        return
    with tempfile.TemporaryFile() as ids:  # private, and never needs a writer thread
        ids.write(("\n".join(shas) + "\n").encode())
        ids.seek(0)
        proc = subprocess.Popen(
            ["git", "-C", str(repo), "cat-file", "--batch"],
            stdin=ids,
            stdout=subprocess.PIPE,
            env=clean_env(),
        )
        assert proc.stdout is not None
        try:
            for _ in shas:
                header = proc.stdout.readline().split()
                if len(header) != 3:
                    raise GitError("git cat-file returned an unexpected answer")
                size = int(header[2])
                body = _read(proc.stdout, size, keep=size <= max_size)
                proc.stdout.read(1)  # the newline after each body
                yield header[0].decode(), header[1].decode(), body
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()


def _read(stream: IO[bytes], size: int, *, keep: bool) -> bytes | None:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        data = stream.read(min(remaining, 1 << 20))
        if not data:
            raise GitError("git cat-file ended early")
        remaining -= len(data)
        if keep:
            chunks.append(data)
    return b"".join(chunks) if keep else None
