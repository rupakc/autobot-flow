"""Repository mode: text-only files, refs resolved strictly, complete history, limits."""

from __future__ import annotations

import lzma
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
from helpers import (
    ODD_NAMES,
    Git,
    assert_error,
    assert_found,
    branch_from_entries,
    commit,
    make_tar,
)
from support import FAKE_TERM, RunScript, load_script

REPO_ARGS = ("--history", "--commit-messages")


@pytest.fixture(scope="module")
def gs() -> ModuleType:
    return load_script("git_safe")


def _scan(run_script: RunScript, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return run_script("--path", str(repo), *REPO_ARGS, *args)


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("wide.txt", f"x\n{FAKE_TERM}\n".encode("utf-16")),
        ("wide32.txt", f"{FAKE_TERM}\n".encode("utf-32")),
        ("latin.txt", f"caf\xe9 {FAKE_TERM}\n".encode("latin-1")),
        ("zero-byte.txt", b"a\x00b " + FAKE_TERM.encode()),
        ("ctrl.txt", b"a\x1bb " + FAKE_TERM.encode()),
        ("data.bin", bytes(range(256)) + FAKE_TERM.encode()),
    ],
)
def test_non_text_files_block_the_scan_in_the_working_tree_and_in_history(
    run_script: RunScript, repo: Path, git: Git, name: str, raw: bytes
) -> None:
    (repo / name).write_bytes(raw)
    commit(git, "add")
    result = _scan(run_script, repo)
    assert_error(result, "not a text file")
    assert FAKE_TERM not in result.stdout.lower()
    assert result.stdout.count("not a text file") >= 2  # the working tree file and the blob
    git("rm", "-q", name)
    commit(git, "remove")
    assert_error(_scan(run_script, repo), "not a text file")  # still in history


def test_text_with_allowed_control_characters_is_searched(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "t.txt").write_bytes(b"a\tb\r\nc\x0c" + FAKE_TERM.encode() + b"\n")
    commit(git, "add")
    assert_found(_scan(run_script, repo))


def test_the_working_tree_is_what_git_would_commit(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / ".gitignore").write_text("*.dat\n", encoding="utf-8")
    (repo / "ignored.dat").write_bytes(b"\x00\xff" + FAKE_TERM.encode())
    commit(git, "ignore")
    assert run_script("--path", str(repo), "--commit-messages").returncode == 0
    (repo / "new.txt").write_text(f"{FAKE_TERM}\n", encoding="utf-8")  # untracked, not ignored
    assert_found(run_script("--path", str(repo), "--commit-messages"))


def test_default_mode_scans_the_current_folder_as_a_repository(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    (repo / "z.zip").write_bytes(make_tar({"a": b"x"}))  # untracked and binary
    result = run_script(cwd_override=repo)
    assert_error(result, "not a text file")


def test_non_text_commit_message_is_an_error(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    git("add", "-A")
    tree = git("write-tree")
    who = "A <a@example.invalid> 0 +0000"
    raw = f"tree {tree}\nauthor {who}\ncommitter {who}\n\ncaf\xe9\n".encode("latin-1")
    made = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin", "--literally"],
        input=raw, capture_output=True, check=True,
    ).stdout.decode().strip()  # fmt: skip
    git("update-ref", "refs/heads/main", made)
    git("reset", "-q")
    assert_error(_scan(run_script, repo), "not a text file")


def test_tree_reached_only_through_a_tag_is_walked(
    run_script: RunScript, repo: Path, git: Git, cfg: Path
) -> None:
    (cfg / "terms.txt").write_text("secret-dir\n", encoding="utf-8")
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    blob = git("hash-object", "-w", "a.txt")
    tree = subprocess.run(
        ["git", "-C", str(repo), "mktree"],
        input=f"100644 blob {blob}\tsecret-dir.txt\n",
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    git("tag", "-a", "treetag", "-m", "a tag that points at a bare tree", tree)
    result = run_script("--path", str(repo), "--history")
    assert_found(result, term="secret-dir")
    assert "history path" in result.stdout


def test_ambiguous_names_need_full_refs_and_ids_are_not_names(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    git("tag", "main")
    assert _scan(run_script, repo, "--ref", "main").returncode == 2
    assert _scan(run_script, repo, "--ref", "refs/heads/main").returncode == 0
    assert _scan(run_script, repo, "--ref", "refs/tags/main").returncode == 0
    assert _scan(run_script, repo, "--ref", "refs/remotes/o/main").returncode == 2


def test_incomplete_history_is_refused(
    run_script: RunScript, repo: Path, git: Git, tmp_path: Path
) -> None:
    for i in range(3):
        (repo / f"f{i}.txt").write_text(f"{i}\n", encoding="utf-8")
        commit(git, f"c{i}")
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", repo.as_uri(), str(shallow)], check=True)
    assert _scan(run_script, shallow).returncode == 2
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "grafts").write_text("", encoding="utf-8")
    assert _scan(run_script, repo).returncode == 2
    (info / "grafts").unlink()
    git("config", "extensions.partialclone", "origin")
    assert _scan(run_script, repo).returncode == 2


def test_odd_file_names_in_history_do_not_break_the_scan(
    run_script: RunScript, repo: Path, git: Git, terms_env: dict[str, str], tmp_path: Path
) -> None:
    """Tab, line feed and U+2028 in names, built without touching the disk (any system)."""
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    branch_from_entries(repo, terms_env, scratch, "odd", ODD_NAMES)
    result = _scan(run_script, repo)
    assert result.returncode == 0, result.stdout + result.stderr
    branch_from_entries(repo, terms_env, scratch, "odd2", {"c\nd.txt": f"{FAKE_TERM}\n".encode()})
    result = _scan(run_script, repo, "--ref", "refs/heads/odd2")
    assert_found(result)
    assert "c\nd" not in result.stdout


@pytest.mark.posix_only(reason="Windows cannot create file names that contain a tab or a line feed")
def test_odd_file_names_in_the_working_tree_do_not_break_the_scan(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / f"a{chr(0x2028)}b.txt").write_text("fine\n", encoding="utf-8")
    (repo / "c\nd.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "odd names")
    result = _scan(run_script, repo)
    assert result.returncode == 0, result.stdout + result.stderr


# --- traversal limits (N6) ---------------------------------------------------------------------


def _shared_tree_repo(repo: Path, git: Git, levels: int, fanout: int) -> None:
    """Each level lists the previous tree under `fanout` names: fanout**levels distinct paths."""
    (repo / "x.txt").write_text("x\n", encoding="utf-8")
    blob = git("hash-object", "-w", "x.txt")
    tree = subprocess.run(
        ["git", "-C", str(repo), "mktree"], input=f"100644 blob {blob}\tleaf\n",
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    for _ in range(levels):
        lines = "".join(f"040000 tree {tree}\td{i}\n" for i in range(fanout))
        tree = subprocess.run(
            ["git", "-C", str(repo), "mktree"],
            input=lines,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    commit_id = git("commit-tree", tree, "-m", "explosion")
    git("update-ref", "refs/heads/main", commit_id)


def test_path_explosion_through_shared_trees_hits_a_limit(
    pt: ModuleType, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shared_tree_repo(repo, git, levels=5, fanout=6)  # 6**5 = 7,776 paths from ~30 tree objects
    monkeypatch.setattr(pt, "MAX_PATHS", 500)
    tip = git("rev-parse", "main")
    scanner, report = pt.Scanner([FAKE_TERM]), pt.Report()
    with pytest.raises(pt.LimitError, match="too many paths"):
        scanner.scan_git(report, repo, [tip], [], history=True, messages=False)


def test_the_time_limit_is_checked_while_walking_trees(
    pt: ModuleType, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shared_tree_repo(repo, git, levels=4, fanout=8)
    tip = git("rev-parse", "main")
    scanner, report = pt.Scanner([FAKE_TERM]), pt.Report()
    monkeypatch.setattr(scanner, "charge", lambda size: None)  # only the walk can notice the time
    scanner.deadline = 0.0
    with pytest.raises(pt.LimitError, match="time limit"):
        scanner.scan_git(report, repo, [tip], [], history=True, messages=False)


# --- build-output archives (N5/I6) ---------------------------------------------------------------


@pytest.mark.parametrize("name", ["a.tlz", "a.lzma", "a.tar.lzma"])
def test_legacy_lzma_suffixes_are_searched(run_script: RunScript, work: Path, name: str) -> None:
    (work / name).write_bytes(lzma.compress(FAKE_TERM.encode(), format=lzma.FORMAT_ALONE))
    assert_found(run_script("--path", str(work)))


@pytest.mark.parametrize(
    "name", ["a.br", "a.lzo", "a.tar.br", "a.tar.lzo", "a.tzst", "a.lz", "a.Z", "a.cab"]
)
def test_other_known_archive_suffixes_fail_closed(
    run_script: RunScript, work: Path, name: str
) -> None:
    (work / name).write_bytes(FAKE_TERM.encode())  # even when the bytes would otherwise match
    assert_error(run_script("--path", str(work)), "unsupported archive")


def test_the_lzop_header_is_refused(run_script: RunScript, work: Path) -> None:
    (work / "x.dat").write_bytes(b"\x89LZO\x00\r\n\x1a\n" + FAKE_TERM.encode())
    assert_error(run_script("--path", str(work)), "unsupported archive")


def test_documented_archive_formats_match_the_code(pt: ModuleType) -> None:
    doc = pt.__doc__ or ""
    supported = [s for _, (_, suffixes) in pt.STREAM_FORMATS.items() for s in suffixes]
    for suffix in [*supported, *pt.UNSUPPORTED_SUFFIXES]:
        assert suffix.lstrip(".") in doc, suffix
    assert "not detected" in doc and "base64" in doc


def test_a_tracked_file_deleted_from_the_working_tree_is_skipped(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "gone.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "add")
    (repo / "gone.txt").unlink()  # not staged: git status would report it
    assert run_script("--path", str(repo), "--commit-messages").returncode == 0


def test_missing_git_is_an_error(
    gs: ModuleType, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(repo))  # no git here
    with pytest.raises(gs.GitError):
        gs.run(repo, "status")


# --- names are never printed (F6) ---------------------------------------------------------------


def test_no_file_or_ref_name_is_ever_printed(
    run_script: RunScript, repo: Path, git: Git, cfg: Path
) -> None:
    secret_name = "ghp_" + "Ab3" * 12
    (cfg / "terms.txt").write_text("marker-term\n", encoding="utf-8")
    (repo / f"{secret_name}.bin").write_bytes(b"\x00\x01 binary")  # not text
    (repo / f"{secret_name}.txt").write_text("has marker-term inside\n", encoding="utf-8")
    (repo / "dir").mkdir()
    (repo / "dir" / f"{secret_name}-marker-term.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "named after a token")
    git("branch", f"topic-{secret_name}-marker-term")
    result = _scan(run_script, repo)
    assert result.returncode == 1
    assert secret_name not in result.stdout + result.stderr
    assert "topic-" not in result.stdout and "dir/" not in result.stdout
    for label in ("ERROR file #", "FOUND file #", "FOUND ref #", "history path: tree"):
        assert label in result.stdout, label


def test_color_ui_always_does_not_break_the_scan(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    git("config", "color.ui", "always")
    result = _scan(run_script, repo)
    assert result.returncode == 0, result.stdout + result.stderr


def test_tip_mode_checks_the_ref_name_without_resolving_it(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    tip = git("rev-parse", "HEAD")
    args = ("--path", str(repo), *REPO_ARGS, "--tip", tip)
    assert run_script(*args, "--ref", "refs/heads/not-there").returncode == 0  # a name only
    assert run_script(*args, "--ref", "main").returncode == 2  # not a full ref name
    assert run_script(*args, "--ref", "refs/remotes/o/x").returncode == 2


def test_a_missing_ref_that_looks_like_a_describe_name_is_not_resolved(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    sha = git("rev-parse", "HEAD")
    assert _scan(run_script, repo, "--ref", f"refs/heads/gone-1-g{sha}").returncode == 2


def test_alternates_are_refused_by_the_term_scan(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    alternates = repo / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(exist_ok=True)
    alternates.write_text("/nonexistent\n", encoding="utf-8")
    assert _scan(run_script, repo).returncode == 2
