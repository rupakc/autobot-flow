"""Small builders shared by the scanner tests. All data is made up."""

from __future__ import annotations

import io
import subprocess
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

from support import FAKE_TERM

Git = Callable[..., str]


def make_zip(members: dict[str, bytes], method: int = zipfile.ZIP_STORED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=method) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def make_tar(members: dict[str, bytes], mode: str = "w") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as t:  # type: ignore[call-overload]
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def assert_found(result: subprocess.CompletedProcess[str], *, term: str = FAKE_TERM) -> None:
    """A real finding: exit 1, a FOUND line, no traceback and never the term itself."""
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "FOUND" in result.stdout, out
    assert "Traceback" not in out, out
    assert term.lower() not in out.lower()


def assert_error(result: subprocess.CompletedProcess[str], text: str) -> None:
    """A reported scan error: exit 1, an ERROR line naming the problem, no traceback."""
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert "ERROR" in result.stdout and text in result.stdout, out
    assert "Traceback" not in out, out


def commit(git: Git, message: str = "work", **env: str) -> None:
    git("add", "-A")
    git("commit", "-q", "--allow-empty", "-m", message, env_extra=env)


def expect(condition: bool, label: str) -> None:
    """Assert without letting pytest print the compared values (they could be real terms)."""
    if not condition:
        raise AssertionError(f"check failed: {label}")


_GITLEAKS: dict[str, Path | str] = {}  # per process: the binary, or why it could not be had


def get_gitleaks(tools_dir: Path | None = None) -> Path:
    """The pinned, checksum-verified gitleaks. Never skips: a missing binary fails the test.

    The outcome, failure included, is remembered, so a failed download is tried once, not once
    per test."""
    import platform

    import pytest
    from support import ROOT, load_script

    folder = tools_dir or ROOT / ".tools"
    if str(folder) not in _GITLEAKS:
        fetch = load_script("fetch_gitleaks")
        try:
            path = fetch.ensure_gitleaks(folder, platform.system(), platform.machine())
            _GITLEAKS[str(folder)] = Path(path)
        except fetch.FetchError as exc:
            _GITLEAKS[str(folder)] = str(exc)
    result = _GITLEAKS[str(folder)]
    if isinstance(result, str):
        pytest.fail(f"the pinned gitleaks is required and could not be obtained: {result}")
    return result


ODD_NAMES = {
    "tab\tname.txt": b"tab in the name\n",
    f"a{chr(0x2028)}b.txt": b"line separator in the name\n",
    "c\nd.txt": b"line feed in the name\n",
}


def branch_from_entries(
    repo: Path, env: dict[str, str], scratch: Path, branch: str, entries: dict[str, bytes]
) -> str:
    """Create a branch whose tree holds these names, without writing the files to disk.

    Names with a tab or a line feed cannot exist on Windows disks, but a repository made on Linux
    can hold them, so they are built with `git hash-object`, `git mktree -z` and `commit-tree`."""

    def run(*args: str, data: bytes | None = None) -> str:
        done = subprocess.run(
            ["git", "-C", str(repo), *args], input=data, capture_output=True, check=True, env=env
        )
        return done.stdout.decode().strip()

    rows = []
    for number, (name, content) in enumerate(entries.items()):
        blob_file = scratch / f"blob-{number}"
        blob_file.write_bytes(content)
        rows.append(b"100644 blob " + run("hash-object", "-w", str(blob_file)).encode() + b"\t")
        rows[-1] += name.encode("utf-8", "surrogateescape") + b"\0"
    tree = run("mktree", "-z", data=b"".join(rows))
    run("update-ref", f"refs/heads/{branch}", run("commit-tree", tree, "-m", "odd names"))
    return tree
