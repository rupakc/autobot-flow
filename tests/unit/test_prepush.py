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

import pytest
from helpers import Git, commit, expect, get_gitleaks
from support import FAKE_TERM, SCRIPTS, load_script

pytestmark = pytest.mark.gitleaks  # `make prepush` runs these before it scans anything
posix_only = pytest.mark.skipif(os.name == "nt", reason="uses POSIX scripts and file modes")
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
    assert "history scan: passed (1 commits)" in out and "object scan: passed" in out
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


@pytest.mark.parametrize("name", ["NuGet.Config", "secret.yaml"])
def test_path_based_rules_run_against_historical_paths(
    prepush: Prepush, repo: Path, git: Git, name: str
) -> None:
    if name == "NuGet.Config":
        text = '<add key="ClearTextPassword" value="' + fake_token()[4:24] + '" />\n'
    else:
        secret = base64.b64encode(os.urandom(24)).decode()
        text = f"apiVersion: v1\nkind: Secret\ndata:\n  p: {secret}\n"
    add(repo, git, f"sub/{name}", text)
    git("mv", f"sub/{name}", "renamed.txt")
    commit(git, "rename away")
    code, _ = secrets_only(prepush, repo)
    expect(code == 1, "path-based rule fires on the old path")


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
    assert "object scan: passed (6 chunks of 5 objects and ref names)" in out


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
    chunks = pp.chunk_text(data)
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
    assert pp.chunk_text(b"") == [b""] and pp.chunk_text(b"x") == [b"x"]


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
    manifest = pp.write_chunks(out, blobs.items())
    done = subprocess.run(
        [str(gitleaks_bin), "dir", "--redact", "--no-banner", "--ignore-gitleaks-allow",
         "--exit-code", "2", "--report-format", "json", "--report-path", str(tmp_path / "r.json"),
         "--gitleaks-ignore-path", str(tmp_path), str(out)],
        capture_output=True, check=False, cwd=tmp_path,
    )  # fmt: skip
    assert done.returncode == 2
    leaks = {name: 0 for name in blobs}
    for f in json.loads((tmp_path / "r.json").read_text(encoding="utf-8")):
        chunk = manifest[Path(f["File"]).name]
        if not (f["RuleID"] == pp.CANARY_RULE and f["StartLine"] == chunk.canary_line):
            leaks[chunk.object_id] += 1
    missed = [name for name, count in leaks.items() if count == 0]
    assert not missed, missed[:5]
    assert len(blobs) > 60


# --- temp files, signals, flags -----------------------------------------------------------------


def _fake_gitleaks(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake-gitleaks"
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@posix_only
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


@posix_only
def test_wrong_commit_count_fails(prepush: Prepush, repo: Path, git: Git, tmp_path: Path) -> None:
    add(repo, git, "a.txt", "fine\n")
    add(repo, git, "b.txt", "fine\n")
    body = "import sys; print('1 commits scanned.', file=sys.stderr)"
    code, out = prepush(repo, "main", "--gitleaks-only", binary=_fake_gitleaks(tmp_path, body))
    expect(code == 1 and "expected commits" in out, "commit count mismatch fails")


@posix_only
@pytest.mark.parametrize(
    "sig", [None, signal.SIGINT, signal.SIGTERM], ids=["failure", "sigint", "sigterm"]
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
        "if sys.argv[1] == 'git':\n"
        "    print('1 commits scanned.', file=sys.stderr); sys.exit(0)\n"
        "d = sys.argv[-1]\n"
        "modes = [oct(stat.S_IMODE(os.stat(d).st_mode))]\n"
        "modes += [oct(stat.S_IMODE(os.stat(os.path.join(d, f)).st_mode)) for f in os.listdir(d)]\n"
        f"open({str(record)!r}, 'w').write(' '.join(modes))\n"
        f"open({str(started)!r}, 'w').write('x')\n"
        f"time.sleep({0 if sig is None else 60})\n"
        "sys.exit(3)\n"
    )
    env = {**terms_env, "REFS": "main", "TMPDIR": str(scratch)}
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
    modes = record.read_text(encoding="utf-8").split()
    expect(modes[0] == "0o700" and len(modes) > 1, "folder is private")
    expect(all(m == "0o600" for m in modes[1:]), "files are private")
    expect(list(scratch.iterdir()) == [], "temporary folder removed")


@posix_only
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
        "print('1 commits scanned.', file=sys.stderr)\n"
    )
    prepush(repo, "main", "--gitleaks-only", binary=_fake_gitleaks(tmp_path, body))
    lines = record.read_text(encoding="utf-8").splitlines()
    assert lines[0].split()[0] == "git" and lines[1].split()[0] == "dir"
    for line in lines:
        for flag in ("--redact", "--ignore-gitleaks-allow", "--no-banner", "--config"):
            assert flag in line
        assert "--gitleaks-ignore-path" in line and line.endswith("|[]1")
    assert "-m --text --full-history" in lines[0]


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


def test_ref_moved_away_and_back_between_scans_still_prints_the_scanned_ids(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", "clean\n")
    scanned = git("rev-parse", "HEAD")
    add(repo, git, "b.txt", f"{fake_token()}\n", "leak")
    leak = git("rev-parse", "HEAD")
    git("reset", "-q", "--hard", scanned)

    def race() -> None:
        git("update-ref", "refs/heads/main", leak)  # a different commit during the scans...
        git("update-ref", "refs/heads/main", scanned)  # ...and back again

    monkeypatch.setattr(pp, "_between_scans", race)
    code, out = secrets_only(prepush, repo)
    expect(code == 0, "the scans used the original IDs, so the result is valid")
    assert f"scanned {scanned} (commit {scanned})" in out and leak not in out


def test_ref_moved_or_deleted_during_the_scan_fails(
    pp: ModuleType, prepush: Prepush, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(repo, git, "a.txt", "clean\n")
    first = git("rev-parse", "HEAD")
    add(repo, git, "b.txt", "more\n")
    moves = [
        lambda: git("update-ref", "refs/heads/work", first),
        lambda: git("branch", "-D", "work"),
    ]
    for hook in moves:
        git("branch", "-f", "work", "main")
        monkeypatch.setattr(pp, "_between_scans", hook)
        code, out = secrets_only(prepush, repo, "work")
        expect((code == 1 and "moved" in out) or "does not exist" in out, "a moved ref fails")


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
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)], check=True
    )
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


def test_unusual_file_names_do_not_break_the_scan(prepush: Prepush, repo: Path, git: Git) -> None:
    add(repo, git, "a\u2028b.txt", "line separator in the name\n")
    add(repo, git, "tab\tname.txt", "x\n", "tab")
    code, _ = secrets_only(prepush, repo)
    expect(code == 0, "U+2028 and tabs in names are fine")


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
    with pytest.raises(pytest.fail.Exception):
        get_gitleaks(Path("/nonexistent"))


def test_report_checks_reject_missing_extra_and_leaking_chunks(pp: ModuleType) -> None:
    manifest = {"c0": pp.Chunk("a" * 40, 5, 10), "c1": pp.Chunk("b" * 40, 7, 10)}

    def finding(name: str, line: int, rule: str = "github-pat") -> dict[str, object]:
        return {"File": f"/x/{name}", "StartLine": line, "RuleID": rule}

    good = [finding("c0", 5), finding("c1", 7)]
    pp.check_report(manifest, good)
    for findings, text in (
        (good[:1], "did not read 1 of 2"),  # a chunk without its fake token
        ([*good, finding("zzz", 1)], "not written"),
        ([*good, finding("c0", 2)], "found 1 secrets"),  # a real finding in the first chunk
        ([finding("c0", 5), finding("c1", 6)], "did not read 1 of 2"),  # the token moved lines
        ([finding("c0", 5), finding("c1", 7, "other-rule")], "did not read 1 of 2"),
        (
            [*good, finding("c1", 7)],
            "did not read 1 of 2",
        ),  # the token reported twice: not exactly one
    ):
        with pytest.raises(pp.PrepushError, match=text):
            pp.check_report(manifest, findings)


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
    original = pp.verify_written
    monkeypatch.setattr(pp, "verify_written", lambda out, manifest: original(out, manifest) + 1)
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


@posix_only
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
    assert "secret: rule github-pat" in out
