"""Run git the way a push would see the repository, resolve refs once, and check file content.

Repository-selecting GIT_* variables are dropped and replace refs are disabled, so a scan sees the
same history that a push sends. Used by check_private_terms.py and prepush.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")  # all but tab, LF, FF and CR


class GitError(Exception):
    """A git command failed or a ref is unusable. The message never contains user data."""


@dataclass(frozen=True)
class Resolved:
    """A ref resolved once: its full name, the object it points to and the commit behind it."""

    ref: str
    tip: str
    commit: str


def clean_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v for k, v in (os.environ if base is None else base).items() if not k.startswith("GIT_")
    }
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="color.ui", GIT_CONFIG_VALUE_0="never")
    return env


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, check=False, env=clean_env()
        )
    except OSError as exc:
        raise GitError(f"git {args[0]} failed ({type(exc).__name__})") from exc


def run(repo: Path, *args: str) -> bytes:
    done = _git(repo, *args)
    if done.returncode:
        raise GitError(f"git {args[0]} failed")
    return done.stdout


def text_problem(data: bytes) -> str | None:
    """Why this is not plain UTF-8 text (tab, LF, FF and CR are the only control characters)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "not valid UTF-8"
    return "contains control characters" if _CONTROL.search(text) else None


def require_complete_history(repo: Path) -> None:
    """Refuse repositories whose history is not wholly present and unaltered locally."""
    if run(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise GitError("shallow repository: the full history is required")
    for relative, what in (("info/grafts", "grafts"), ("objects/info/alternates", "alternates")):
        path = Path(run(repo, "rev-parse", "--git-path", relative).decode().strip())
        if (path if path.is_absolute() else repo / path).exists():
            raise GitError(f"{what} are not supported: the history must be complete and local")
    pattern = r"^(remote\..*\.promisor|extensions\.partialclone)$"
    if _git(repo, "config", "--get-regexp", pattern).returncode == 0:
        raise GitError("partial clones are not supported: the full history is required")


def check_ref_name(repo: Path, name: str) -> str:
    """A full ref under refs/heads/ or refs/tags/ with a plain name (no revision syntax)."""
    if (
        not name.startswith(("refs/heads/", "refs/tags/"))
        or _git(repo, "check-ref-format", name).returncode
    ):
        raise GitError("a ref name must be a plain full name under refs/heads/ or refs/tags/")
    return name


def resolve_ref(repo: Path, name: str) -> Resolved:
    """Resolve a branch or tag once. A short name must match exactly one of the two."""
    if not name or name.startswith("-"):
        raise GitError("a ref must be a non-empty name that does not start with '-'")
    full = (
        [name]
        if name.startswith(("refs/heads/", "refs/tags/"))
        else [f"refs/heads/{name}", f"refs/tags/{name}"]
    )
    for candidate in full:
        if _git(repo, "check-ref-format", candidate).returncode:
            raise GitError("a ref must be a plain branch or tag name, not a revision expression")
    found = [c for c in full if _git(repo, "show-ref", "--verify", "--quiet", c).returncode == 0]
    if len(found) > 1:
        raise GitError("ambiguous: a branch and a tag share this name; use the full ref")
    if not found:
        raise GitError("a ref to scan does not exist as a branch or tag (unborn?)")
    tip = run(repo, "rev-parse", "--verify", found[0]).decode().strip()
    try:
        commit = run(repo, "rev-parse", "--verify", f"{found[0]}^{{commit}}")
    except GitError as exc:
        raise GitError("a ref to scan must lead to a commit") from exc
    return Resolved(found[0], tip, commit.decode().strip())


def check_tip(repo: Path, tip: str) -> str:
    if not OBJECT_ID.fullmatch(tip) or _git(repo, "cat-file", "-e", tip).returncode:
        raise GitError("a tip must be the full ID of an object that exists")
    return tip


def all_refs(repo: Path) -> list[tuple[str, str]]:
    """Every ref as (full name, object ID)."""
    out = run(repo, "for-each-ref", "--format=%(refname) %(objectname)").decode("utf-8", "replace")
    return [tuple(line.rsplit(" ", 1)) for line in out.split("\n") if line]  # type: ignore[misc]


def rev_list_objects(repo: Path, tips: Sequence[str]) -> list[str]:
    """IDs of every object reachable from the tips (no paths, so odd file names cannot matter)."""
    if not tips:
        return []
    out = run(repo, "rev-list", "--objects", "--no-object-names", *tips)
    return [line for line in out.decode("ascii").split("\n") if line]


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


def tag_chain(repo: Path, tip: str) -> tuple[list[str], str, str]:
    """Tag objects from a tip down to its first non-tag target: (tags, target type, target ID)."""
    chain: list[str] = []
    sha = tip
    while True:
        ((_, kind, body),) = batch(repo, [sha], 1 << 20)
        if kind != "tag" or body is None:
            return chain, kind, sha
        chain.append(sha)
        head = body.split(b"\n\n", 1)[0].decode("utf-8", "replace").split("\n")
        sha = head[0].removeprefix("object ")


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


def tree_entries(body: bytes, hash_len: int) -> Iterator[tuple[str, bytes, str]]:
    """Parse a raw tree object into (name, mode, object ID). Names keep any odd bytes."""
    position = 0
    while position < len(body):
        space = body.index(b" ", position)
        nul = body.index(b"\x00", space)
        name = body[space + 1 : nul].decode("utf-8", "surrogateescape")
        yield name, body[position:space], body[nul + 1 : nul + 1 + hash_len].hex()
        position = nul + 1 + hash_len
