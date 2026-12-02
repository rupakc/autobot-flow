"""Pre-push: the real pinned gitleaks, two scans, refs resolved once. Fake tokens are random."""

from __future__ import annotations

import base64
import json
import os
import random
import secrets
import signal
import string
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import helpers
import pytest
from helpers import ODD_NAMES, Git, branch_from_entries, commit, expect, get_gitleaks
from support import FAKE_TERM, SCRIPTS, load_script

pytestmark = pytest.mark.gitleaks  # `make prepush` runs these before it scans anything
Prepush = Callable[..., tuple[int, str]]


@pytest.fixture(scope="module")
def pp() -> ModuleType:
    return load_script("prepush")


@pytest.fixture(scope="session")
def gitleaks_bin() -> Path:
    return get_gitleaks()


def fake_token() -> str:
    """A random GitHub-style token. It only ever exists in a temporary test repository."""
    return "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


@pytest.fixture
def prepush(
    pp: ModuleType,
    gitleaks_bin: Path,
    monkeypatch: pytest.MonkeyPatch,
    terms_env: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> Prepush:
    for key in ("AUTOBOT_FLOW_PRIVATE_TERMS_FILE", "AUTOBOT_FLOW_PRIVATE_TERMS"):
        monkeypatch.setenv(key, terms_env[key])

    def run(repo: Path, refs: str, *args: str, binary: Path | None = None) -> tuple[int, str]:
        monkeypatch.setenv("REFS", refs)
        code = pp.main(["--repo", str(repo), "--gitleaks", str(binary or gitleaks_bin), *args])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return run


def secrets_only(prepush: Prepush, repo: Path, refs: str = "main") -> tuple[int, str]:
    return prepush(repo, refs, "--gitleaks-only")


def add(repo: Path, git: Git, name: str, text: str | bytes, message: str = "add") -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        (repo / name).write_bytes(text)
    else:
        (repo / name).write_text(text, encoding="utf-8")
    commit(git, message)


def leak_found(code: int, out: str, token: str) -> bool:
    return code == 1 and token not in out


# --- control, scope and output ----------------------------------------------------------


def test_control_a_plain_token_is_found_and_never_printed(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    add(repo, git, "a.txt", f"key = {token}\n")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "token found, exit 1, never printed")


def test_clean_repository_passes_and_prints_only_the_scanned_ids(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "a.txt", "nothing secret\n")
    code, out = secrets_only(prepush, repo)
    head = git("rev-parse", "HEAD")
    expect(code == 0, "clean repo passes")
    assert f"scanned {head} (commit {head})" in out
    assert "object scan: passed" in out
    assert "refs/heads/main" not in out


def test_unselected_refs_are_not_scanned(prepush: Prepush, repo: Path, git: Git) -> None:
    add(repo, git, "a.txt", "fine\n")
    git("checkout", "-q", "-b", "other")
    add(repo, git, "b.txt", f"{fake_token()}\n")
    git("checkout", "-q", "main")
    code, _ = secrets_only(prepush, repo, "main")
    expect(code == 0, "only the listed ref is scanned (documented)")
    code, _ = secrets_only(prepush, repo, "other")
    expect(code == 1, "the other ref does leak")


# --- C1: every kind of content ------------------------------------------------------------


def test_branch_named_like_a_tracked_folder_is_still_scanned(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    add(repo, git, "docs/guide.txt", f"{token}\n")
    git("branch", "docs")
    code, out = secrets_only(prepush, repo, "docs")
    expect(leak_found(code, out, token), "ambiguous branch name is scanned")


def test_token_only_in_a_merge_commit_is_found(prepush: Prepush, repo: Path, git: Git) -> None:
    token = fake_token()
    add(repo, git, "f.txt", "base\n")
    git("checkout", "-q", "-b", "side")
    add(repo, git, "f.txt", "side\n")
    git("checkout", "-q", "main")
    add(repo, git, "f.txt", "main\n")
    with pytest.raises(subprocess.CalledProcessError):  # the merge conflicts, as intended
        git("merge", "side", "--no-edit")
    (repo / "f.txt").write_text(f"resolved {token}\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "--no-edit")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "merge-only token found")


def test_gitleaks_allow_comment_does_not_hide_a_token(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    add(repo, git, "a.txt", f"key = {token}  # gitleaks:allow\n")
    code, _ = secrets_only(prepush, repo)
    expect(code == 1, "gitleaks:allow ignored")


def test_text_token_in_a_dot_bin_file_is_found(prepush: Prepush, repo: Path, git: Git) -> None:
    token = fake_token()
    add(repo, git, "plain.bin", f"{token}\n")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "text token in .bin found")


def test_binary_dot_bin_file_is_blocked_not_passed(prepush: Prepush, repo: Path, git: Git) -> None:
    add(repo, git, "data.bin", b"\x00\x01\x02" + fake_token().encode() + b"\n" + os.urandom(32))
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "not a text file" in out, "binary file blocks the scan")


@pytest.mark.parametrize(
    "header",
    ["%PDF-1.4\n", "{\\rtf1\n", "%!PS-Adobe-3.0\n", "MZ\n", "SQLite format 3\n", "GIF89a\n"],
)
def test_file_type_headers_cannot_hide_a_token(
    prepush: Prepush, repo: Path, git: Git, header: str
) -> None:
    token = fake_token()
    add(repo, git, "doc.txt", f"{header}key {token}\n")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "token after a file-type header found")


@pytest.mark.parametrize("offset", [0, 8191, 49151, 100_000, 124_961, 124_979, 124_997, 130_000])
def test_tokens_at_long_line_offsets_are_found(
    prepush: Prepush, repo: Path, git: Git, offset: int
) -> None:
    token = fake_token()
    add(repo, git, "long.txt", "a" * offset + f" {token}\n")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "token at a long-line offset found")


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-32"])
def test_wide_text_is_blocked_not_passed(
    prepush: Prepush, repo: Path, git: Git, encoding: str
) -> None:
    add(repo, git, "wide.txt", f"key {fake_token()}\n".encode(encoding))
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "not a text file" in out, "UTF-16/32 blocks the scan")


def test_deleted_and_old_versions_are_scanned(prepush: Prepush, repo: Path, git: Git) -> None:
    add(repo, git, "old.txt", f"{fake_token()}\n")
    git("rm", "-q", "old.txt")
    commit(git, "remove")
    code, _ = secrets_only(prepush, repo)
    expect(code == 1, "history blob found")


def test_commit_and_tag_messages_are_scanned(prepush: Prepush, repo: Path, git: Git) -> None:
    token = fake_token()
    add(repo, git, "a.txt", "fine\n")
    git("tag", "-a", "v1", "-m", f"release {token}")
    code, out = secrets_only(prepush, repo, "v1")
    expect(leak_found(code, out, token), "tag message token found")
    git("tag", "-d", "v1")
    commit(git, f"oops {token}")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "commit message token found")


def test_empty_small_and_duplicate_files_pass_and_are_counted_once(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    for name, text in (("empty", ""), ("small", "tiny\n"), ("same1", "dup\n"), ("same2", "dup\n")):
        (repo / name).write_text(text, encoding="utf-8")
    commit(git, "files")
    code, out = secrets_only(prepush, repo)
    expect(code == 0, "passes")
    # commit, tree (file names), three distinct blobs (empty, small, dup) and the ref names
    assert "object scan: passed (6 chunks x 5 names, 5 objects and ref names)" in out


# --- the object scan proves it read everything ----------------------------------------------


def test_a_missing_chunk_fails_the_scan(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", "fine\n")
    original = pp.write_chunks

    def drop_one(out: Path, objects: object) -> object:
        manifest = original(out, objects)
        (out / sorted(manifest)[-1]).unlink()
        return manifest

    monkeypatch.setattr(pp, "write_chunks", drop_one)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "incomplete" in out, "a missing chunk fails")


def test_a_file_gitleaks_skips_makes_the_scan_fail(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PDF-style first line makes real gitleaks skip a file; the checks must notice."""
    add(repo, git, "a.txt", "fine\n")
    monkeypatch.setattr(pp, "HEADER", "%PDF-1.4\n")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and ("incomplete" in out or "failed" in out), "skipped chunks fail the scan")


def test_chunks_cover_every_position_with_overlap(pp: ModuleType) -> None:
    rng = random.Random(7)  # not periodic, so each chunk's offset can be found by searching
    data = "".join(rng.choice("ax é€\n") for _ in range(pp.CHUNK_BYTES * 2)).encode("utf-8")
    assert len(data) > 3 * pp.CHUNK_BYTES
    chunks = [data[a:b] for a, b in pp.chunk_spans(data)]
    assert all(len(c) <= pp.CHUNK_BYTES for c in chunks)
    for chunk in chunks:
        chunk.decode("utf-8")  # no character is ever split
    spans: list[tuple[int, int]] = []
    search_from = 0
    for chunk in chunks:  # chunks overlap, so each starts before the previous one ended
        found = data.index(chunk[:64], search_from)
        spans.append((found, found + len(chunk)))
        search_from = found + 1
    window = 8 * 1024  # any secret up to 8 KiB lies wholly inside one chunk
    for start in range(len(data) - window):
        assert any(a <= start and start + window <= b for a, b in spans), start
    assert spans[-1][1] == len(data)
    assert pp.chunk_spans(b"") == [(0, 0)] and pp.chunk_spans(b"x") == [(0, 1)]


def test_a_token_is_found_at_positions_around_every_chunk_boundary(
    pp: ModuleType, gitleaks_bin: Path, tmp_path: Path
) -> None:
    """One real gitleaks run over many blobs; the token must be found in every one."""
    token = fake_token()
    step = pp.CHUNK_BYTES - pp.OVERLAP_BYTES
    anchors = [pp.CHUNK_BYTES, step, 2 * step, 2 * step + pp.OVERLAP_BYTES]
    blobs: dict[str, bytes] = {}
    for filler in ("a", "é", "€"):  # 1, 2 and 3 byte characters, so cuts land inside characters
        for anchor in anchors:
            for delta in range(-len(token) - 4, 5, 3):
                start = max(0, anchor + delta)
                prefix = (filler * (start + 1)).encode()[:start].decode("utf-8", "ignore")
                blobs[f"{filler}{anchor}_{delta}"] = (
                    prefix.encode() + b" " + token.encode() + b"\n" + b"z" * 2000
                )
    out = tmp_path / "objects"
    out.mkdir()
    manifest = pp.write_chunks(out, ((k, "blob", v) for k, v in blobs.items()))
    done = subprocess.run(
        [str(gitleaks_bin), "dir", "--redact", "--no-banner", "--ignore-gitleaks-allow",
         "--exit-code", "2", "--report-format", "json", "--report-path", str(tmp_path / "r.json"),
         "--gitleaks-ignore-path", str(tmp_path), str(out)],
        capture_output=True, check=False, cwd=tmp_path,
    )  # fmt: skip
    assert done.returncode == 2
    leaks = {name: 0 for name in blobs}
    for f in json.loads((tmp_path / "r.json").read_text(encoding="utf-8")):
        relative = os.path.relpath(os.path.realpath(f["File"]), os.path.realpath(out))
        chunk = manifest[Path(relative).as_posix()]
        if not (f["RuleID"] == pp.CANARY_RULE and f["StartLine"] == chunk.canary_line):
            leaks[chunk.object_id] += 1
    missed = [name for name, count in leaks.items() if count == 0]
    assert not missed, missed[:5]
    assert len(blobs) > 60


# --- temp files, signals, flags -----------------------------------------------------------------


def _fake_gitleaks(tmp_path: Path, body: str) -> Path:
    """A stand-in gitleaks that runs `body`: a shell launcher, or a .cmd file on Windows."""
    script = tmp_path / "fake_gitleaks.py"
    script.write_text(body + "\n", encoding="utf-8")
    if os.name == "nt":
        launcher = tmp_path / "fake-gitleaks.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return launcher
    launcher = tmp_path / "fake-gitleaks"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


@pytest.mark.parametrize(
    "body",
    [
        "import sys; sys.exit(3)",
        "import sys; sys.exit(1)",
        "import sys; sys.exit(0)",
        "import sys; print('1 commits scanned.', file=sys.stderr)",
        "import sys; print('scanned ~0 bytes', file=sys.stderr); sys.exit(2)",
    ],
    ids=["exit3", "exit1", "silent-success", "commits-only", "exit2-without-report"],
)
def test_gitleaks_failures_and_silent_runs_fail(
    prepush: Prepush, repo: Path, git: Git, tmp_path: Path, body: str
) -> None:
    add(repo, git, "a.txt", "fine\n")
    code, _ = prepush(repo, "main", "--gitleaks-only", binary=_fake_gitleaks(tmp_path, body))
    expect(code == 1, "a tool failure or silent success never passes")


SIGNALS_REASON = (
    "a child process on Windows cannot catch SIGINT, SIGTERM or SIGHUP: send_signal ends it at "
    "once, so no cleanup can run"
)


def _signal(name: str, number: int) -> object:
    return pytest.param(
        number, id=name.lower(), marks=pytest.mark.posix_only(reason=SIGNALS_REASON)
    )


@pytest.mark.parametrize(
    "sig",
    [
        pytest.param(None, id="failure"),
        _signal("SIGINT", signal.SIGINT),
        _signal("SIGTERM", signal.SIGTERM),
        _signal("SIGHUP", getattr(signal, "SIGHUP", 1)),
    ],
)
def test_plaintext_chunk_files_are_private_and_always_removed(
    repo: Path, git: Git, tmp_path: Path, terms_env: dict[str, str], sig: int | None
) -> None:
    add(repo, git, "a.txt", "fine\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    record = tmp_path / "modes.txt"
    started = tmp_path / "started"
    body = (
        "import os, stat, sys, time\n"
        "modes = []\n"
        "for base, dirs, files in os.walk(sys.argv[-1]):\n"
        "    modes += [('d', stat.S_IMODE(os.stat(base).st_mode))]\n"
        "    paths = [os.path.join(base, f) for f in files]\n"
        "    modes += [('f', stat.S_IMODE(os.stat(p).st_mode)) for p in paths]\n"
        f"open({str(record)!r}, 'w').write(repr(modes))\n"
        f"open({str(started)!r}, 'w').write('x')\n"
        f"time.sleep({0 if sig is None else 60})\n"
        "sys.exit(3)\n"
    )
    env = {**terms_env, "REFS": "main"}
    env.update(TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch))  # POSIX and Windows
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPTS / "prepush.py"), "--repo", str(repo), "--gitleaks-only",
         "--gitleaks", str(_fake_gitleaks(tmp_path, body))],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )  # fmt: skip
    if sig is not None:
        deadline = time.monotonic() + 30
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert started.exists()
        proc.send_signal(sig)
    proc.communicate(timeout=60)
    assert proc.returncode != 0
    modes = eval(record.read_text(encoding="utf-8"))
    expect(len(modes) > 10, "folders and files were written")
    if os.name != "nt":  # Windows reports every file as 0o666 whatever its access list says
        expect(all(m == 0o700 for kind, m in modes if kind == "d"), "folders are private")
        expect(all(m == 0o600 for kind, m in modes if kind == "f"), "files are private")
    expect(list(scratch.iterdir()) == [], "temporary folder removed")


def test_gitleaks_receives_safe_flags_and_a_clean_environment(
    prepush: Prepush, repo: Path, git: Git, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", "fine\n")
    monkeypatch.setenv("GITLEAKS_CONFIG", "/nonexistent")
    record = tmp_path / "args.txt"
    body = (
        "import os, sys\n"
        f"open({str(record)!r}, 'a').write(' '.join(sys.argv[1:]) + '|' + "
        "str(sorted(k for k in os.environ if k.startswith('GITLEAKS_'))) + "
        "os.environ.get('GIT_NO_REPLACE_OBJECTS', '?') + '\\n')\n"
    )
    prepush(repo, "main", "--gitleaks-only", binary=_fake_gitleaks(tmp_path, body))
    (line,) = record.read_text(encoding="utf-8").splitlines()  # one run covers every name
    assert line.split()[0] == "dir"
    for flag in ("--redact", "--ignore-gitleaks-allow", "--no-banner", "--config"):
        assert flag in line
    assert "--gitleaks-ignore-path" in line and line.endswith("|[]1")


# --- config -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "config",
    [
        "[extend]\nuseDefault = false\n",
        'title = "only a title"\n',
        "",
        "[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['a']\n",
        '[extend]\npath = "other.toml"\n',
        "[extend]\nuseDefault = true\n[[rules]]\nid = 'x'\nregex = 'y'\n",
        "this is not toml [",
    ],
    ids=["default-off", "title-only", "empty", "allowlist", "extend-path", "extra-rule", "broken"],
)
def test_only_the_default_rules_config_is_accepted(
    prepush: Prepush, repo: Path, git: Git, config: str
) -> None:
    token = fake_token()
    (repo / ".gitleaks.toml").write_text(config, encoding="utf-8")
    add(repo, git, "a.txt", f"{token}\n")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and token not in out and "gitleaks config" in out, "bad config rejected")


def test_gitleaksignore_is_rejected(prepush: Prepush, repo: Path, git: Git) -> None:
    add(repo, git, ".gitleaksignore", "a.txt:generic-api-key:1\n")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and ".gitleaksignore" in out, ".gitleaksignore rejected")


def test_missing_gitleaks_fails(prepush: Prepush, repo: Path, git: Git, tmp_path: Path) -> None:
    add(repo, git, "a.txt", "fine\n")
    code, _ = prepush(repo, "main", "--gitleaks-only", binary=tmp_path / "absent")
    expect(code == 1, "missing binary fails")


def test_relative_repository_path(
    prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", "fine\n")
    monkeypatch.chdir(repo)
    code, _ = prepush(Path("."), "main", "--gitleaks-only")
    expect(code == 0, "a relative --repo works")


# --- refs: resolved once, scanned exactly, checked again ------------------------------------------


def test_same_named_branch_and_tag_is_ambiguous_and_full_refs_work(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    add(repo, git, "a.txt", "clean\n")
    git("tag", "main")  # a clean tag named like the branch
    add(repo, git, "b.txt", f"{token}\n")
    code, out = secrets_only(prepush, repo, "main")
    expect(code == 1 and "ambiguous" in out, "ambiguous name fails")
    code, out = secrets_only(prepush, repo, "refs/heads/main")
    expect(leak_found(code, out, token), "the branch is scanned by its full ref")
    code, _ = secrets_only(prepush, repo, "refs/tags/main")
    expect(code == 0, "the clean tag is a different, clean ref")


@pytest.mark.parametrize(
    "ref", ["nope", "^main", "main~1", "HEAD", "refs/remotes/x/y", "a b", "-x", "main@{0}"]
)
def test_unborn_missing_and_odd_refs_fail(prepush: Prepush, repo: Path, git: Git, ref: str) -> None:
    code, _ = secrets_only(prepush, repo, ref)  # unborn repository
    expect(code != 0, "unborn")
    add(repo, git, "a.txt", "fine\n")
    code, _ = secrets_only(prepush, repo, ref)
    expect(code != 0, "revision expressions and other refs are not accepted")


def test_lightweight_annotated_and_nested_tags_are_scanned_by_id(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    add(repo, git, "a.txt", "fine\n")
    git("tag", "light")
    git("tag", "-a", "inner", "-m", f"note {token}")
    git("tag", "-a", "outer", "-m", "clean", "inner")
    git("tag", "-d", "inner")
    code, out = secrets_only(prepush, repo, "light")
    expect(code == 0 and git("rev-parse", "light") in out, "lightweight tag passes")
    code, out = secrets_only(prepush, repo, "outer")
    expect(leak_found(code, out, token), "the nested tag's message is scanned")


def _move_ref_during(
    pp: ModuleType, git: Git, monkeypatch: pytest.MonkeyPatch, target: str, back: str | None
) -> None:
    """Wrap the real scan functions: the ref sits on `target` for the whole of each scan."""

    def wrap(real: Callable[..., object]) -> Callable[..., object]:
        def moved(*args: object, **kwargs: object) -> object:
            git("update-ref", "refs/heads/main", target)
            try:
                return real(*args, **kwargs)
            finally:
                if back:
                    git("update-ref", "refs/heads/main", back)

        return moved

    monkeypatch.setattr(pp, "scan_terms", wrap(pp.scan_terms))
    monkeypatch.setattr(pp, "scan_objects", wrap(pp.scan_objects))


def test_ref_moved_throughout_both_scans_and_restored_still_prints_the_scanned_ids(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", "clean\n")
    scanned = git("rev-parse", "HEAD")
    add(repo, git, "b.txt", f"{fake_token()}\n{FAKE_TERM}\n", "leak")
    leak = git("rev-parse", "HEAD")
    git("reset", "-q", "--hard", scanned)
    _move_ref_during(pp, git, monkeypatch, target=leak, back=scanned)
    code, out = prepush(repo, "main")
    expect(code == 0, "both scans used the original IDs, so the result is valid")
    assert f"scanned {scanned} (commit {scanned})" in out and leak not in out


@pytest.mark.parametrize("change", ["moved", "deleted"])
def test_ref_moved_or_deleted_after_the_scans_fails_the_final_check(
    pp: ModuleType,
    prepush: Prepush,
    repo: Path,
    git: Git,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    add(repo, git, "a.txt", "clean\n")
    first = git("rev-parse", "HEAD")
    add(repo, git, "b.txt", "more\n")
    git("branch", "work")
    real = pp.scan_objects

    def scan_then_change(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)
        if change == "moved":
            git("update-ref", "refs/heads/work", first)
        else:
            git("branch", "-D", "work")

    monkeypatch.setattr(pp, "scan_objects", scan_then_change)
    code, out = secrets_only(prepush, repo, "work")
    expect(code == 1 and ("moved" in out or "does not exist" in out), f"a {change} ref fails")


def test_combined_evasions_merge_replace_odd_branch_binary_and_hostile_git_dir(
    prepush: Prepush, repo: Path, git: Git, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = fake_token()
    odd = "a;touch${IFS}PWNED"
    add(repo, git, "f.txt", "base\n")
    git("checkout", "-q", "-b", odd)
    add(repo, git, "f.txt", "side\n")
    git("checkout", "-q", "main")
    add(repo, git, "f.txt", "main\n")
    with pytest.raises(subprocess.CalledProcessError):
        git("merge", odd, "--no-edit")
    (repo / "f.txt").write_text("resolved\n", encoding="utf-8")
    (repo / "blob.bin").write_text(f"{token}\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "--no-edit")
    leaked = git("rev-parse", "HEAD:blob.bin")
    git("rm", "-q", "blob.bin")
    commit(git, "drop the file")
    clean_file = repo.parent / "clean.txt"
    clean_file.write_text("harmless\n", encoding="utf-8")
    git("replace", leaked, git("hash-object", "-w", str(clean_file)))
    decoy = tmp_path / "decoy"
    subprocess.run(["git", "init", "-q", "-b", "main", str(decoy)], check=True)
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    code, out = prepush(repo, f"main refs/heads/{odd}", "--gitleaks-only")
    expect(code == 1 and token not in out, "found, and the token is not printed")
    expect(not (repo / "PWNED").exists(), "branch name was only data")


# --- repository state ------------------------------------------------------------------


def test_dirty_working_tree_and_failed_status_stop_the_check(
    prepush: Prepush, repo: Path, git: Git, tmp_path: Path
) -> None:
    add(repo, git, "a.txt", "fine\n")
    (repo / "untracked.txt").write_text("x", encoding="utf-8")
    code, out = prepush(repo, "main")
    expect(code == 1 and "not clean" in out, "dirty tree fails")
    code, _ = prepush(tmp_path / "not-a-repo", "main")
    expect(code != 0, "failed git status is not a clean tree")


def test_default_ref_is_the_current_branch_and_detached_head_fails(
    prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", f"{fake_token()}\n")
    git("checkout", "-q", "-b", "other")
    code, _ = prepush(repo, "", "--gitleaks-only")
    expect(code == 1, "defaults to the current branch")
    git("checkout", "-q", "--detach")
    code, out = prepush(repo, "", "--gitleaks-only")
    expect(code == 1 and "no current branch" in out, "no current branch")


def test_incomplete_history_is_refused(
    prepush: Prepush, repo: Path, git: Git, tmp_path: Path
) -> None:
    for i in range(3):
        add(repo, git, f"f{i}.txt", f"{i}\n")
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", repo.as_uri(), str(shallow)], check=True)
    code, out = prepush(shallow, "main", "--gitleaks-only")
    expect(code == 1 and "shallow" in out, "shallow clone refused")
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "grafts").write_text("", encoding="utf-8")
    code, out = prepush(repo, "main", "--gitleaks-only")
    expect(code == 1 and "grafts" in out, "grafts refused")
    (info / "grafts").unlink()
    alternates = repo / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(exist_ok=True)
    alternates.write_text("/nonexistent\n", encoding="utf-8")
    code, out = prepush(repo, "main", "--gitleaks-only")
    expect(code == 1 and "alternates" in out, "alternates refused")
    alternates.unlink()
    git("config", "remote.origin.promisor", "true")
    code, out = prepush(repo, "main", "--gitleaks-only")
    expect(code == 1 and "partial" in out, "partial clones refused")


def test_unusual_file_names_in_history_do_not_break_the_scans(
    prepush: Prepush, repo: Path, git: Git, terms_env: dict[str, str], tmp_path: Path
) -> None:
    """Tab, line feed and U+2028 in names, built without touching the disk (any system)."""
    add(repo, git, "a.txt", "fine\n")
    branch_from_entries(repo, terms_env, tmp_path, "odd", ODD_NAMES)
    code, out = prepush(repo, "odd")  # term scan and secret scan
    expect(code == 0 and "reviewed findings used: 0" in out, "odd names are fine")
    branch_from_entries(repo, terms_env, tmp_path, "odd2", {"c\nd.txt": f"{FAKE_TERM}\n".encode()})
    code, out = prepush(repo, "odd2")
    expect(code == 1, "the term is still found")
    expect(FAKE_TERM not in out.lower() and "c\nd" not in out, "and no term or name is printed")


@pytest.mark.posix_only(reason="Windows cannot create file names that contain a tab or a line feed")
def test_unusual_file_names_in_the_working_tree_do_not_break_the_scan(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "tab\tname.txt", "x\n")
    add(repo, git, "c\nd.txt", "x\n", "newline")
    code, _ = secrets_only(prepush, repo)
    expect(code == 0, "tabs and line feeds in names are fine")


def test_full_run_combines_term_scan_and_secret_scans(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "a.txt", "fine\n")
    code, out = prepush(repo, "main")
    expect(code == 0, "clean repo passes everything")
    assert "private-terms: passed" in out
    add(repo, git, "a.txt", f"{FAKE_TERM}\n", "leak a private term")
    code, out = prepush(repo, "main")
    expect(code == 1 and FAKE_TERM not in out.lower(), "private term fails, never printed")


def test_a_missing_term_list_fails_the_full_run(
    prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch, cfg: Path
) -> None:
    add(repo, git, "a.txt", "fine\n")
    monkeypatch.setenv("AUTOBOT_FLOW_PRIVATE_TERMS_FILE", str(cfg / "absent.txt"))
    code, _ = prepush(repo, "main")
    expect(code != 0, "term list required")


def test_the_gitleaks_fixture_fails_instead_of_skipping(monkeypatch: pytest.MonkeyPatch) -> None:
    fetch = load_script("fetch_gitleaks")

    def refuse(*args: object, **kwargs: object) -> Path:
        raise fetch.FetchError("offline")

    monkeypatch.setattr(fetch, "ensure_gitleaks", refuse)
    monkeypatch.setattr("support.load_script", lambda name: fetch)
    monkeypatch.setattr(helpers, "_GITLEAKS", {})
    with pytest.raises(pytest.fail.Exception):
        get_gitleaks(Path("/nonexistent"))


def test_report_checks_reject_missing_extra_and_leaking_chunks(pp: ModuleType) -> None:
    out = Path("/x")
    manifest = {"t/c0.txt": pp.Chunk("a" * 40, 5, 10), "t/c1.txt": pp.Chunk("b" * 40, 7, 10)}

    def finding(name: str, line: int, rule: str = "github-pat") -> dict[str, object]:
        return {
            "File": f"/x/{name}",
            "StartLine": line,
            "StartColumn": 2,
            "EndLine": line,
            "EndColumn": 9,
            "RuleID": rule,
            "Tags": [],
        }

    good = [finding("t/c0.txt", 5), finding("t/c1.txt", 7)]
    pp.check_report(out, manifest, good)
    for findings, text in (
        (good[:1], "did not read 1 of 2"),  # a chunk without its fake token
        ([*good, finding("t/zzz", 1)], "not written"),
        (
            [*good, finding("t/c0.txt", 2, "other-rule")],
            r"rules \['other-rule'\]",
        ),  # a real finding
        ([finding("t/c0.txt", 5), finding("t/c1.txt", 6)], "did not read 1 of 2"),  # token moved
        ([finding("t/c0.txt", 5), finding("t/c1.txt", 7, "x")], "did not read 1 of 2"),
        ([*good, finding("t/c1.txt", 7)], "did not read 1 of 2"),  # reported twice
    ):
        with pytest.raises(pp.PrepushError, match=text):
            pp.check_report(out, manifest, findings)


def test_limits_and_byte_count_mismatches_fail(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", "x" * 400 + "\n")
    for name, value, text in (
        ("MAX_OBJECT", 100, "too large"),
        ("MAX_TOTAL", 100, "too much data"),
    ):
        monkeypatch.setattr(pp, name, value)
        code, out = secrets_only(prepush, repo)
        expect(code == 1 and text in out, f"{name} fails")
        monkeypatch.undo()
        monkeypatch.setenv("REFS", "main")
    original = pp.write_chunks

    def lie(out: Path, objects: object) -> dict[str, object]:
        manifest = original(out, objects)
        first = next(iter(manifest))
        manifest[first] = pp.Chunk(manifest[first].object_id, manifest[first].canary_line, 1)
        return manifest

    monkeypatch.setattr(pp, "write_chunks", lie)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "different number of bytes" in out, "byte count mismatch fails")


def test_tokens_in_file_names_and_ref_names_are_found(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    """gitleaks reads neither from history (checked: the history scan alone passes)."""
    token = fake_token()
    add(repo, git, "a.txt", "fine\n")
    add(repo, git, f"dir-{token}/inner.txt", "fine\n")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "token in a folder name found")
    git("rm", "-rq", f"dir-{token}")
    add(repo, git, f"{token}.txt", "fine\n", "named after a token")
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "token in a file name found, even in old history")
    git("rm", "-q", f"{token}.txt")
    commit(git, "clean again")
    other = fake_token()
    git("branch", f"topic-{other}")
    code, out = secrets_only(prepush, repo, f"topic-{other}")
    expect(leak_found(code, out, other), "token in a branch name found")
    git("tag", f"v-{other}")
    code, out = secrets_only(prepush, repo, f"refs/tags/v-{other}")
    expect(leak_found(code, out, other), "token in a tag name found")


def test_file_name_that_is_not_utf8_blocks_the_scan(prepush: Prepush, repo: Path, git: Git) -> None:
    add(repo, git, "x", "x\n")
    blob = git("rev-parse", "HEAD:x")
    tree = (
        subprocess.run(
            ["git", "-C", str(repo), "mktree"],
            input=f"100644 blob {blob}\tcaf\xe9\n".encode("latin-1"),
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    git("update-ref", "refs/heads/odd", git("commit-tree", tree, "-m", "odd name"))
    code, out = secrets_only(prepush, repo, "odd")
    expect(code == 1 and "not a text file" in out, "non-UTF-8 names block the scan")


def test_extra_commit_headers_and_gitlinks_are_covered(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    add(repo, git, "a.txt", "fine\n")
    tree = git("write-tree")
    who = "A <a@example.invalid> 0 +0000"
    raw = f"tree {tree}\nauthor {who}\ncommitter {who}\nx-hidden {token}\n\nmsg\n".encode()
    made = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin", "--literally"],
        input=raw, capture_output=True, check=True,
    ).stdout.decode().strip()  # fmt: skip
    git("update-ref", "refs/heads/hidden", made)
    code, out = secrets_only(prepush, repo, "hidden")
    expect(leak_found(code, out, token), "a token in an unusual commit header is found")
    # a submodule entry names a commit of another repository: nothing to read, nothing missing
    git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub")
    git("commit", "-q", "-m", "add a gitlink")
    (repo / "sub").mkdir()  # an empty, uninitialised submodule folder is a clean tree
    code, _ = secrets_only(prepush, repo)
    expect(code == 0, "gitlinks do not break the scan")


def test_findings_are_summarised_without_file_names(prepush: Prepush, repo: Path, git: Git) -> None:
    """A secret-looking file name must not be echoed just because the file also leaks."""
    named, inside = fake_token(), fake_token()
    add(repo, git, f"{named}.txt", f"key = {inside}\n")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and named not in out and inside not in out, "neither token is printed")
    assert "rules ['github-pat']" in out


# --- path-based rules: every blob is scanned under every name (F1, F4) ---------------------------


# Fixed seed: the values are the same every run, so a rule that matched once always matches
# (a random value occasionally fell below a rule's entropy floor and flaked).
_SEED = 20260


def _freemius() -> str:
    rng = random.Random(_SEED)
    key = "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(29))
    return f"<?php\nreturn ['secret_key' => 'sk_{key}'];\n"


def _terraform() -> str:
    rng = random.Random(_SEED)
    word = "".join(rng.choice(string.ascii_lowercase + string.digits) for _ in range(16))
    return f'resource "x" "y" {{\n  administrator_login_password = "{word}"\n}}\n'


def _kubernetes() -> str:
    rng = random.Random(_SEED)
    data = base64.b64encode(rng.randbytes(18)).decode()
    return f"apiVersion: v1\nkind: Secret\nmetadata:\n  name: x\ndata:\n  password: {data}\n"


def _nuget() -> str:
    rng = random.Random(_SEED)
    word = "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(20))
    return "<add key=" + '"ClearText' + 'Password" ' + "value=" + f'"{word}"' + " />\n"


CONTENT_RULES = {
    "freemius-secret-key": _freemius,
    "hashicorp-tf-password": _terraform,
    "kubernetes-secret-yaml": _kubernetes,
    "nuget-config-password": _nuget,
}


@pytest.mark.parametrize("rule", sorted(CONTENT_RULES))
def test_each_path_rule_runs_on_a_blob_with_a_neutral_name(
    prepush: Prepush, repo: Path, git: Git, rule: str
) -> None:
    """The exact rule fires although the real file is called notes.txt (checked by name only)."""
    text = CONTENT_RULES[rule]()
    add(repo, git, "notes.txt", text)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and f"'{rule}'" in out, f"{rule} fires")
    expect(not any(line in out for line in text.splitlines() if len(line) > 12), "no content shown")


@pytest.mark.parametrize(
    ("rule", "real_name"),
    [
        ("nuget-config-password", "nuget.config"),
        ("kubernetes-secret-yaml", "secret.yaml"),
        ("hashicorp-tf-password", "main.tf"),
        ("freemius-secret-key", "plugin.php"),
    ],
)
def test_renaming_a_file_into_a_path_rule_name_cannot_hide_its_content(
    prepush: Prepush, repo: Path, git: Git, rule: str, real_name: str
) -> None:
    add(repo, git, "other.txt", "one\n")
    add(repo, git, "notes.txt", CONTENT_RULES[rule]())
    git("mv", "notes.txt", real_name)  # a pure rename: the diff shows no content
    (repo / "other.txt").write_text("two\n", encoding="utf-8")
    commit(git, "rename and edit another file")
    git("rm", "-q", real_name)
    commit(git, "delete it again")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and f"'{rule}'" in out, f"{rule} fires on a renamed file")


def test_a_kubernetes_secret_split_over_two_commits_is_found(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "secret.yaml", "apiVersion: v1\nkind: Secret\nmetadata:\n  name: x\ndata:\n")
    with (repo / "secret.yaml").open("a", encoding="utf-8") as handle:
        handle.write(f"  password: {base64.b64encode(os.urandom(18)).decode()}\n")
    commit(git, "add the value (a -U0 diff has no header)")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "'kubernetes-secret-yaml'" in out, "split secret found")


@pytest.mark.parametrize(
    "name",
    [
        "keystore-a.p12",
        "KEYSTORE-b.PFX",
        "keydir/keystore-c.P12",
        "keystore-d.pfx/e.txt",
        "keydir2/.p12",
    ],
)
def test_key_store_paths_are_refused_without_printing_them(
    prepush: Prepush, repo: Path, git: Git, name: str
) -> None:
    add(repo, git, name, "text, not a real key store\n")
    git("rm", "-rq", name.split("/")[0])
    commit(git, "removed again, still in history")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and ".p12 or .pfx" in out, "key-store paths are refused")
    expect("keystore" not in out.lower() and "keydir" not in out, "the name is not printed")


def _ordinary_changes(repo: Path, git: Git) -> None:
    from support import ROOT

    for name in (
        "README.md",
        "uv.lock",
        "pyproject.toml",
        ".github/workflows/ci.yml",
        "CONTRIBUTING.md",
    ):
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    (repo / ".env.example").write_text("DB_HOST=localhost\nAPI_KEY=\n", encoding="utf-8")
    commit(git, "real project files")
    git("mv", "README.md", "readme.md")
    commit(git, "pure rename")
    git("rm", "-q", "readme.md")
    commit(git, "delete a whole file")
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    commit(git, "empty __init__.py only")
    (repo / "pkg" / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    commit(git, "script")
    git("update-index", "--chmod=+x", "pkg/run.sh")
    git("commit", "-q", "-m", "mode-only change")
    git("commit", "-q", "--allow-empty", "-m", "empty commit")
    git("checkout", "-q", "-b", "side")
    add(repo, git, "side.txt", "side\n")
    git("checkout", "-q", "main")
    add(repo, git, "main.txt", "main\n")
    git("merge", "-q", "side", "--no-edit")


def test_ordinary_changes_are_never_blocked(prepush: Prepush, repo: Path, git: Git) -> None:
    """Renames, deletions, empty files, mode changes, empty commits, merges, project files."""
    add(repo, git, "start.txt", "start\n")
    _ordinary_changes(repo, git)
    code, out = prepush(repo, "main")
    expect(code == 0, "none of these is a finding or a block")
    assert "private-terms: passed" in out and "object scan: passed" in out


@pytest.mark.parametrize("ending", ["API_KEY=\n", "password:\n\n", "secret =\n\n", "token =\n\n"])
def test_files_that_end_with_an_empty_assignment_are_not_false_alarms(
    prepush: Prepush, repo: Path, git: Git, ending: str
) -> None:
    add(repo, git, ".env.example", f"HOST=localhost\n{ending}")
    code, _ = secrets_only(prepush, repo)
    expect(code == 0, "the fake token is not read as the value")
    add(repo, git, ".env.example", f"HOST=localhost\n{ending}{fake_token()}\n", "now a real key")
    code, _ = secrets_only(prepush, repo)
    expect(code == 1, "a real key after the same ending is still found")


def test_a_missing_ref_that_looks_like_a_describe_name_fails(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "a.txt", "fine\n")
    sha = git("rev-parse", "HEAD")
    code, out = secrets_only(prepush, repo, f"refs/heads/gone-1-g{sha}")
    expect(code == 1 and "does not exist" in out, "not resolved as a commit ID")


def test_color_ui_always_does_not_block_a_clean_repository(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "a.txt", "fine\n")
    git("config", "color.ui", "always")
    code, _ = prepush(repo, "main")
    expect(code == 0, "git is run without colour")


def test_names_are_not_printed_by_the_full_run(prepush: Prepush, repo: Path, git: Git) -> None:
    named = fake_token()
    add(repo, git, f"{named}.bin", b"\x00\x01 binary")
    git("branch", f"topic-{named}")
    code, out = prepush(repo, "main")
    expect(code == 1 and named not in out, "neither the file name nor the branch name is printed")
    code, out = prepush(repo, f"topic-{named}")
    expect(named not in out, "a secret-looking ref name is not echoed")


# --- reviewed findings (exact blob, rule and count) ----------------------------------------

REASON = "Test code builds a random fake value when it runs; there is no stored secret."


def _entry(
    blob: str, rule: str = "nuget-config-password", count: int = 1, reason: str = REASON
) -> str:
    return f'[[finding]]\nblob = "{blob}"\nrule = "{rule}"\ncount = {count}\nreason = "{reason}"\n'


def _reviewed_repo(
    repo: Path, git: Git, text: str, *, count: int = 1, rule: str = "nuget-config-password"
) -> str:
    """Commit a blob that triggers one rule, then a reviewed-findings file naming it."""
    (repo / "case.txt").write_text(text, encoding="utf-8")
    commit(git, "the reviewed blob")
    blob = git("rev-parse", "HEAD:case.txt")
    (repo / pp_REVIEWED).write_text(_entry(blob, rule, count), encoding="utf-8")
    commit(git, "review it")
    return blob


pp_REVIEWED = ".gitleaks-reviewed.toml"


def test_an_exact_reviewed_entry_excuses_exactly_those_findings(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    _reviewed_repo(repo, git, _nuget())
    code, out = secrets_only(prepush, repo)
    expect(code == 0 and "reviewed findings used: 1" in out, "one reviewed finding is excused")
    assert "case.txt" not in out


def test_a_reviewed_blob_is_still_scanned_for_everything_else(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    _reviewed_repo(repo, git, _nuget() + f"{token}\n")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and token not in out and "github-pat" in out, "another rule in it blocks")


def test_an_edited_blob_is_no_longer_excused(prepush: Prepush, repo: Path, git: Git) -> None:
    _reviewed_repo(repo, git, _nuget())
    (repo / "case.txt").write_text(_nuget() + "# edited\n", encoding="utf-8")  # a new blob
    commit(git, "edit")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "nuget-config-password" in out, "the new blob blocks")


def test_a_different_rule_is_not_excused(prepush: Prepush, repo: Path, git: Git) -> None:
    _reviewed_repo(repo, git, _nuget(), rule="kubernetes-secret-yaml")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "nuget-config-password" in out, "the entry names another rule")


def test_two_findings_where_the_entry_allows_one_block_both(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    _reviewed_repo(repo, git, _nuget() + "second\n" + _nuget())
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "nuget-config-password" in out, "two findings, one allowed: blocked")


def test_zero_findings_where_the_entry_allows_one_is_a_stale_entry(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    _reviewed_repo(repo, git, "nothing to find here\n")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "no longer matches" in out, "a stale entry blocks")


def test_an_entry_for_an_unreachable_blob_has_no_effect(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "a.txt", "fine\n")
    other = hashlib_blob("not in this repository\n")
    (repo / pp_REVIEWED).write_text(_entry(other), encoding="utf-8")
    commit(git, "review something that is not here")
    code, out = secrets_only(prepush, repo)
    expect(code == 0 and "reviewed findings used: 0" in out, "no effect")


def hashlib_blob(text: str) -> str:
    import hashlib

    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_the_same_text_in_a_commit_message_still_blocks(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    text = _nuget()
    _reviewed_repo(repo, git, text)
    git("commit", "-q", "--allow-empty", "-m", "message\n\n" + text)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "nuget-config-password" in out, "entries never apply to commits")


def test_an_entry_never_excuses_a_tree_that_holds_a_file_name(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    token = fake_token()
    add(repo, git, f"{token}.txt", "fine\n")
    old_tree = git("rev-parse", "HEAD^{tree}")  # its names list holds the token
    git("rm", "-q", f"{token}.txt")
    (repo / pp_REVIEWED).write_text(_entry(old_tree, "github-pat"), encoding="utf-8")
    commit(git, "drop the file and try to excuse the old tree")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and token not in out and "github-pat" in out, "names are never excused")


def test_an_entry_never_excuses_a_commit_object(prepush: Prepush, repo: Path, git: Git) -> None:
    text = _nuget()
    add(repo, git, "a.txt", "fine\n")
    git("commit", "-q", "--allow-empty", "-m", "message\n\n" + text)
    old_commit = git("rev-parse", "HEAD")
    (repo / pp_REVIEWED).write_text(_entry(old_commit), encoding="utf-8")
    commit(git, "try to excuse the commit above")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "nuget-config-password" in out, "commit objects are never excused")


def test_five_names_are_scanned_for_every_chunk(pp: ModuleType, tmp_path: Path) -> None:
    manifest = pp.write_chunks(tmp_path, [("x" * 40, "blob", b"text\n")])
    assert sorted(manifest) == [
        "nuget/c00000000/nuget.config",
        "php/c00000000.php",
        "tf/c00000000.tf",
        "txt/c00000000.txt",
        "yaml/c00000000.yaml",
    ]


@pytest.mark.parametrize(
    "content",
    [
        "not toml [",
        "unknown = 1\n",
        f"[[finding]]\nblob = 'short'\nrule = 'x-y'\ncount = 1\nreason = '{REASON}'\n",
        f"[[finding]]\nblob = '{'A' * 40}'\nrule = 'x-y'\ncount = 1\nreason = '{REASON}'\n",
        f"[[finding]]\nblob = '{'a' * 40}'\nrule = 'x-y'\ncount = 0\nreason = '{REASON}'\n",
        f"[[finding]]\nblob = '{'a' * 40}'\nrule = 'x-y'\ncount = true\nreason = '{REASON}'\n",
        f"[[finding]]\nblob = '{'a' * 40}'\nrule = 'x-y'\ncount = '1'\nreason = '{REASON}'\n",
        f"[[finding]]\nblob = '{'a' * 40}'\nrule = 'x-y'\ncount = 1\nreason = '  '\n",
        f"[[finding]]\nblob = '{'a' * 40}'\nrule = '*'\ncount = 1\nreason = '{REASON}'\n",
        f"[[finding]]\nblob = '{'a' * 40}'\nrule = 'x-y'\ncount = 1\nreason = 'r'\npath = 'a'\n",
        f"[[finding]]\nblob = '{'a' * 40}'\nrule = 'x-y'\ncount = 1\n",
        "finding = 3\n",
    ],
    ids=[
        "broken-toml",
        "unknown-key",
        "short-id",
        "uppercase-id",
        "count-zero",
        "count-bool",
        "count-string",
        "empty-reason",
        "wildcard-rule",
        "unknown-field",
        "missing-reason",
        "not-a-list",
    ],
)
def test_a_malformed_reviewed_file_fails_the_scan(
    prepush: Prepush, repo: Path, git: Git, content: str
) -> None:
    add(repo, git, pp_REVIEWED, content)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "gitleaks-reviewed" in out, "a broken file blocks")


def test_a_duplicate_entry_fails_the_scan(prepush: Prepush, repo: Path, git: Git) -> None:
    entry = _entry("a" * 40)
    add(repo, git, pp_REVIEWED, entry + entry)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "duplicate" in out, "a duplicate entry blocks")


def test_findings_are_counted_once_across_overlapping_chunks_and_names(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git
) -> None:
    """One secret that sits in the overlap of two chunks is one finding, not two."""
    line = _nuget()
    filler = "x" * 100 + "\n"
    head = filler * ((pp.CHUNK_BYTES - pp.OVERLAP_BYTES + 1000) // len(filler))
    text = head + line + filler * 400  # inside the overlap of the first and second chunk
    assert (
        pp.chunk_spans(text.encode())[1][0]
        < len(head.encode())
        < pp.chunk_spans(text.encode())[0][1]
    )
    _reviewed_repo(repo, git, text)
    code, out = secrets_only(prepush, repo)
    expect(code == 0 and "reviewed findings used: 1" in out, "counted once")


def test_two_different_findings_are_not_merged(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git
) -> None:
    text = _nuget() + "x\n" * 5 + _nuget()
    _reviewed_repo(repo, git, text, count=2)
    code, out = secrets_only(prepush, repo)
    expect(code == 0 and "reviewed findings used: 2" in out, "two different findings count twice")


def test_a_finding_on_a_chunk_that_starts_mid_line_keeps_its_position(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git
) -> None:
    """A long first line makes the second chunk start mid-line; the finding must still match."""
    assert pp.chunk_spans(("é" * 20_000).encode() + b" " * 70 + b"x\n" * 20_000)[1][0] < 40_000
    line = _nuget().rstrip("\n")
    # one huge first line; the secret lies in the overlap, so both chunks see it (chunk 2 mid-line)
    text = "é" * 20_000 + " " + line + "\n" + "x\n" * 20_000
    _reviewed_repo(repo, git, text)
    code, out = secrets_only(prepush, repo)
    expect(code == 0 and "reviewed findings used: 1" in out, "position adjusted for the shift")


# --- encoded findings: gitleaks gives all of them the position of their encoded block ------------


def _encode(text: str, encoding: str) -> str:
    data = text.encode()
    return base64.b64encode(data).decode() if encoding == "base64" else data.hex()


def _report(
    pp: ModuleType, gitleaks_bin: Path, tmp_path: Path, text: str
) -> dict[str, list[tuple[str, object, tuple[int, int, int, int]]]]:
    """Rule, tags and original position of each real finding per chunk file (always redacted)."""
    out, ignore, report = tmp_path / "objects", tmp_path / "ignore", tmp_path / "r.json"
    out.mkdir()
    ignore.mkdir()
    manifest = pp.write_chunks(out, [("b" * 40, "blob", text.encode())])
    done = subprocess.run(
        [str(gitleaks_bin), "dir", "--redact", "--no-banner", "--ignore-gitleaks-allow",
         "--exit-code", "2", "--report-format", "json", "--report-path", str(report),
         "--gitleaks-ignore-path", str(ignore), str(out)],
        capture_output=True, check=False, cwd=tmp_path,
    )  # fmt: skip
    expect(done.returncode == 2, "gitleaks found the fake tokens")
    found: dict[str, list[tuple[str, object, tuple[int, int, int, int]]]] = {}
    for f in json.loads(report.read_text(encoding="utf-8")):
        expect(f["Secret"] == "REDACTED", "the report is redacted")
        name = Path(os.path.relpath(os.path.realpath(f["File"]), os.path.realpath(out))).as_posix()
        chunk = manifest[name]
        if not (f["RuleID"] == pp.CANARY_RULE and f["StartLine"] == chunk.canary_line):
            found.setdefault(name, []).append((f["RuleID"], f["Tags"], pp._position(chunk, f)))
    return found


PAIRS = [
    pytest.param("github-pat", lambda: fake_token() + "\n", 5, id="tokens"),
    pytest.param("nuget-config-password", _nuget, 1, id="nuget"),
]


@pytest.mark.parametrize("encoding", ["base64", "hex"])
@pytest.mark.parametrize(("rule", "build", "files"), PAIRS)
def test_gitleaks_gives_an_encoded_pair_one_position_and_tags_it(
    pp: ModuleType,
    gitleaks_bin: Path,
    tmp_path: Path,
    encoding: str,
    rule: str,
    build: Callable[[], str],
    files: int,
) -> None:
    """The fact the counting rule rests on: only the tags and the repeat show these are two."""
    found = _report(pp, gitleaks_bin, tmp_path, f"x {_encode(build() + build(), encoding)}\n")
    assert len(found) == files  # a path rule reports under one of the five names only
    for findings in found.values():
        assert len(findings) == 2 and len({position for _, _, position in findings}) == 1
        assert all(r == rule and tags[0] == f"decoded:{encoding}" for r, tags, _ in findings)


@pytest.mark.parametrize("count", [1, 2, 10])
@pytest.mark.parametrize("encoding", ["base64", "hex"])
@pytest.mark.parametrize(("rule", "build", "files"), PAIRS)
def test_an_encoded_pair_is_never_excused(
    prepush: Prepush,
    repo: Path,
    git: Git,
    encoding: str,
    rule: str,
    build: Callable[[], str],
    files: int,
    count: int,
) -> None:
    text = f"x {_encode(build() + build(), encoding)}\n"
    _reviewed_repo(repo, git, text, rule=rule, count=count)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and rule in out, "no count can excuse encoded findings")
    expect("cannot be counted" in out, "the message says why")


def test_one_encoded_finding_and_a_plain_one_beside_it_are_never_excused(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    text = f"{_nuget()}x {_encode(_nuget(), 'base64')}\n"
    for count in (1, 2):
        _reviewed_repo(repo, git, text, count=count)
        code, out = secrets_only(prepush, repo)
        expect(code == 1 and "nuget-config-password" in out, "a decoded finding blocks the rule")


def _split_pair() -> str:
    """Two generic keys in one encoded block inside the overlap of two chunks, on one long line.

    gitleaks drops a generic finding when a specific finding on the same line contains its secret.
    Each chunk holds only one of the two full tokens, so each chunk reports only the OTHER key.
    The keys are the same every time: gitleaks' generic rule misses about 1% of random keys."""
    rng = random.Random(7)
    letters = string.ascii_letters + string.digits
    first, second = ("ghp_" + "".join(rng.choices(letters, k=36)) for _ in range(2))
    block = _encode(f'api_key = "{first[6:]}"\napi_key = "{second[6:]}"\n', "base64")
    head = f" {first} " + ". " * 20_000
    return f"{head[:40_000]} {block} " + ". " * 8_000 + f" {second} \n"


def test_chunks_can_report_different_encoded_secrets_at_one_position(
    pp: ModuleType, gitleaks_bin: Path, tmp_path: Path, prepush: Prepush, repo: Path, git: Git
) -> None:
    """Why the highest count in any one file is not safe: it is 1 here, and there are 2 secrets."""
    text = _split_pair()
    found = _report(pp, gitleaks_bin, tmp_path, text)
    generic = {n: [p for r, _, p in fs if r == "generic-api-key"] for n, fs in found.items()}
    assert len(generic) == 10 and all(len(places) == 1 for places in generic.values())
    assert len({places[0] for places in generic.values()}) == 1  # one position in both chunks
    block = next(word for word in text.split() if len(word) > 60)
    alone = tmp_path / "alone"
    alone.mkdir()
    for findings in _report(pp, gitleaks_bin, alone, f"x {block}\n").values():
        assert [r for r, _, _ in findings] == ["generic-api-key"] * 2  # really two secrets
    blob = _reviewed_repo(repo, git, text, rule="generic-api-key")
    entries = _entry(blob, "generic-api-key") + _entry(blob, "github-pat", 2)
    add(repo, git, pp_REVIEWED, entries, "approve the specific findings too")
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "generic-api-key" in out, "two secrets are never counted as one")


def test_two_passwords_on_one_line_are_one_whole_match(
    pp: ModuleType, gitleaks_bin: Path, tmp_path: Path, prepush: Prepush, repo: Path, git: Git
) -> None:
    """gitleaks' own rule matches from the first to the last, so reviewers inspect all of it."""
    text = _nuget().rstrip("\n") + " " + _nuget()
    ((_, findings),) = _report(pp, gitleaks_bin, tmp_path, text).items()
    ((_, tags, (line, start, end_line, end)),) = findings
    assert tags == [] and line == end_line == 1
    assert end - start > len(text) - 10  # the one match covers both passwords
    _reviewed_repo(repo, git, text)
    code, out = secrets_only(prepush, repo)
    expect(code == 0 and "reviewed findings used: 1" in out, "documented: one match")


def _finding(name: str, line: int, column: int = 2, **changes: object) -> dict[str, object]:
    place = {"StartLine": line, "StartColumn": column, "EndLine": line, "EndColumn": 30}
    return {"File": f"/x/{name}", **place, "RuleID": "some-rule", "Tags": [], **changes}


@pytest.mark.parametrize(
    ("findings", "excused"),
    [
        ([("a", 3, 2, [])], True),
        ([("a", 3, 2, []), ("b", 3, 2, [])], True),  # one match seen under two names
        ([("a", 3, 2, []), ("a", 3, 2, [])], False),  # repeated in one file
        ([("a", 3, 2, []), ("b", 3, 2, ["decoded:hex"])], False),  # decoded under one name only
        ([("a", 3, 2, None)], False),  # no tag list: cannot tell
        ([("a", 2, 1, [])], False),  # starts on the line feed we added, not on real text
        ([("a", 1, 5, [])], False),  # starts in the header we added
    ],
    ids=["plain", "two-names", "repeat", "one-name-decoded", "no-tags", "line-feed", "header"],
)
def test_only_plain_findings_at_provable_positions_are_excused(
    pp: ModuleType, findings: list[tuple[str, int, int, object]], excused: bool
) -> None:
    blob = "a" * 40
    manifest = {name: pp.Chunk(blob, 9, 10) for name in ("a", "b")}
    report = [_finding(n, 9, RuleID=pp.CANARY_RULE) for n in manifest]
    report += [_finding(n, line, col, Tags=tags) for n, line, col, tags in findings]
    reviewed = {(blob, "some-rule"): 1}
    if excused:
        assert pp.check_report(Path("/x"), manifest, report, reviewed) == 1
    else:
        with pytest.raises(pp.PrepushError, match="cannot be counted"):
            pp.check_report(Path("/x"), manifest, report, reviewed)


def test_every_copy_of_a_chunk_ends_with_its_own_token(pp: ModuleType, tmp_path: Path) -> None:
    manifest = pp.write_chunks(tmp_path, [("x" * 40, "blob", b"text\n")])
    tokens = {(tmp_path / name).read_text(encoding="utf-8").splitlines()[-1] for name in manifest}
    expect(len(tokens) == len(manifest) == 5, "five different tokens")


def test_gitleaks_output_has_no_colour_codes_in_a_real_scan(
    pp: ModuleType,
    gitleaks_bin: Path,
    prepush: Prepush,
    repo: Path,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scan reads gitleaks' byte count from its output, so the output must be plain."""
    add(repo, git, "a.txt", "fine\n")
    for key in ("CLICOLOR_FORCE", "FORCE_COLOR"):
        monkeypatch.setenv(key, "1")
    outputs: list[str] = []
    real = subprocess.run

    def record(command: list[str], *args: object, **kwargs: object) -> object:
        done = real(command, *args, **kwargs)  # type: ignore[call-overload]
        if str(command[0]) == str(gitleaks_bin):
            outputs.append(done.stdout + done.stderr)
        return done

    monkeypatch.setattr(subprocess, "run", record)
    code, _ = secrets_only(prepush, repo)
    expect(code == 0 and len(outputs) == 1, "one real gitleaks run")
    expect("scanned ~" in outputs[0] and "\x1b" not in outputs[0], "plain output")


# --- exceptions and config come only from the scanned commits -----------------------------------


def _main_without_the_entry(repo: Path, git: Git) -> str:
    """main has a finding and no entry; returns the entry that would excuse it."""
    add(repo, git, "case.txt", _nuget())
    return _entry(git("rev-parse", "HEAD:case.txt"))


def _hide(repo: Path, git: Git, how: str, name: str, text: str) -> None:
    """Put a file in the working tree only, where `git status` does not show it."""
    if how == "other-branch":
        git("checkout", "-q", "-b", "work")
        add(repo, git, name, text, "only on work")
    elif how == "ignored":
        (repo / ".git" / "info").mkdir(exist_ok=True)
        (repo / ".git" / "info" / "exclude").write_text(f"{name}\n", encoding="utf-8")
        (repo / name).write_text(text, encoding="utf-8")
    else:
        add(repo, git, name, "", "an empty committed file")
        git("update-index", "--skip-worktree", name)
        (repo / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("how", ["other-branch", "ignored", "skip-worktree"])
def test_an_entry_that_is_not_in_the_pushed_commit_has_no_effect(
    prepush: Prepush, repo: Path, git: Git, how: str
) -> None:
    _hide(repo, git, how, pp_REVIEWED, _main_without_the_entry(repo, git))
    code, out = secrets_only(prepush, repo, "refs/heads/main")
    expect(code == 1 and "nuget-config-password" in out, "only the pushed commit's entries count")


def test_the_pushed_commits_entry_is_used_whatever_is_checked_out(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    _reviewed_repo(repo, git, _nuget())
    git("tag", "-a", "v1", "-m", "release")
    git("checkout", "-q", "-b", "work")
    git("rm", "-q", pp_REVIEWED)
    commit(git, "work has no entries")
    for refs in ("refs/heads/main", "main v1"):
        code, out = secrets_only(prepush, repo, refs)
        expect(code == 0 and "reviewed findings used: 1" in out, "read from the pushed commits")
    code, _ = secrets_only(prepush, repo, "work")
    expect(code == 1, "work's own commit has no entry")


@pytest.mark.parametrize("other", ["missing", "different"])
def test_selected_refs_must_have_the_same_reviewed_file(
    prepush: Prepush, repo: Path, git: Git, other: str
) -> None:
    blob = _reviewed_repo(repo, git, _nuget())
    git("branch", "work")
    git("checkout", "-q", "work")
    git("rm", "-q", pp_REVIEWED)
    if other == "different":
        (repo / pp_REVIEWED).write_text(_entry(blob, reason="another reason"), encoding="utf-8")
    commit(git, "change the entries")
    git("checkout", "-q", "main")
    for refs in ("main work", "work main"):
        code, out = secrets_only(prepush, repo, refs)
        expect(code == 1 and "same in every selected ref" in out, "the files differ")


def test_moving_a_ref_cannot_change_which_reviewed_file_is_read(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = _main_without_the_entry(repo, git)
    scanned = git("rev-parse", "HEAD")
    add(repo, git, pp_REVIEWED, entry, "unreviewed")
    moved = git("rev-parse", "HEAD")
    git("reset", "-q", "--hard", scanned)
    real = pp.load_reviewed

    def load_while_moved(*args: object) -> object:
        git("reset", "-q", "--hard", moved)
        try:
            return real(*args)
        finally:
            git("reset", "-q", "--hard", scanned)

    monkeypatch.setattr(pp, "load_reviewed", load_while_moved)
    code, out = secrets_only(prepush, repo)
    expect(code == 1 and "nuget-config-password" in out, "read from the ID resolved at the start")


@pytest.mark.parametrize("mode", ["100755", "120000", "160000", "040000"])
@pytest.mark.parametrize("name", [".gitleaks-reviewed.toml", ".gitleaks.toml"])
def test_the_settings_files_must_be_regular_files(
    prepush: Prepush, repo: Path, git: Git, mode: str, name: str
) -> None:
    add(repo, git, "a.txt", "")
    blob, commit_id = git("rev-parse", "HEAD:a.txt"), git("rev-parse", "HEAD")
    if mode == "040000":
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}/inner")
    else:
        target = commit_id if mode == "160000" else blob
        git("update-index", "--add", "--cacheinfo", f"{mode},{target},{name}")
    tree = git("write-tree")
    git("reset", "-q", "--hard")
    git("update-ref", "refs/heads/odd", git("commit-tree", tree, "-m", "odd"))
    code, out = secrets_only(prepush, repo, "odd")
    expect(code == 1 and "regular file" in out, "only mode 100644 is accepted")


def test_a_too_large_settings_file_fails(
    pp: ModuleType, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, pp_REVIEWED, "# " + "x" * 50 + "\n")
    monkeypatch.setattr(pp, "MAX_OBJECT", 10)
    with pytest.raises(pp.PrepushError, match="too large"):
        pp.load_reviewed(repo, [git("rev-parse", "HEAD")])


def test_a_weaker_config_in_the_working_tree_during_the_scan_has_no_effect(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file was checked and then read again by gitleaks; it could change in between."""
    token = fake_token()
    good = "[extend]\nuseDefault = true\n"
    add(repo, git, ".gitleaks.toml", good)
    add(repo, git, "a.txt", f"{token}\n")
    git("update-index", "--skip-worktree", ".gitleaks.toml")
    real = pp.scan_objects

    def weaken_then_scan(*args: object, **kwargs: object) -> object:
        allow = f"[[allowlists]]\nregexes = ['{token}']\n"
        (repo / ".gitleaks.toml").write_text(good + allow, encoding="utf-8")
        return real(*args, **kwargs)

    monkeypatch.setattr(pp, "scan_objects", weaken_then_scan)
    code, out = secrets_only(prepush, repo)
    expect(leak_found(code, out, token), "the fixed config is used")


def test_a_bad_config_in_a_pushed_commit_fails_whatever_is_checked_out(
    prepush: Prepush, repo: Path, git: Git
) -> None:
    add(repo, git, "a.txt", "fine\n")
    git("branch", "work")
    add(repo, git, ".gitleaks.toml", "[extend]\nuseDefault = false\n")
    git("checkout", "-q", "work")
    code, out = secrets_only(prepush, repo, "main")
    expect(code == 1 and "gitleaks config" in out, "the pushed commit's config is checked")
    git("checkout", "-q", "main")
    git("rm", "-q", ".gitleaks.toml")
    add(repo, git, ".gitleaksignore", "x\n")
    git("checkout", "-q", "work")
    code, out = secrets_only(prepush, repo, "work main")
    expect(code == 1 and ".gitleaksignore" in out, "and its ignore file, in any selected ref")
