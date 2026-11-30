"""Pre-push and CI secret scan: real pinned gitleaks, fake tokens made at runtime."""

from __future__ import annotations

import os
import platform
import secrets
import string
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
from conftest import FAKE_TERM, ROOT, load_script
from helpers import Git, commit, expect

posix_only = pytest.mark.skipif(os.name == "nt", reason="uses POSIX scripts and file modes")


@pytest.fixture(scope="module")
def pp() -> ModuleType:
    return load_script("prepush")


@pytest.fixture(scope="session")
def gitleaks_bin() -> Path:
    fg = load_script("fetch_gitleaks")
    try:
        return Path(fg.ensure_gitleaks(ROOT / ".tools", platform.system(), platform.machine()))
    except fg.FetchError as exc:
        if os.environ.get("CI"):
            pytest.fail(f"pinned gitleaks is required in CI: {exc}")
        pytest.skip(f"pinned gitleaks unavailable locally: {exc}")


def fake_token() -> str:
    """A random GitHub-style token. It is never written anywhere but a temporary test repo."""
    return "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


@pytest.fixture
def prepush(
    pp: ModuleType,
    gitleaks_bin: Path,
    monkeypatch: pytest.MonkeyPatch,
    terms_env: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., tuple[int, str]]:
    for key in ("AUTOBOT_FLOW_PRIVATE_TERMS_FILE", "AUTOBOT_FLOW_PRIVATE_TERMS"):
        monkeypatch.setenv(key, terms_env[key])

    def run(repo: Path, refs: str, *args: str, binary: Path | None = None) -> tuple[int, str]:
        monkeypatch.setenv("REFS", refs)
        code = pp.main(["--repo", str(repo), "--gitleaks", str(binary or gitleaks_bin), *args])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return run


def _secrets_only(
    prepush: Callable[..., tuple[int, str]], repo: Path, refs: str = "main"
) -> tuple[int, str]:
    return prepush(repo, refs, "--gitleaks-only")


def _commit_token(repo: Path, git: Git, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    commit(git, "add file")


def test_control_a_plain_token_is_found_and_never_printed(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    _commit_token(repo, git, "a.txt", f"key = {token}\n")
    code, out = _secrets_only(prepush, repo)
    expect(code == 1, "token found, exit 1")
    expect(token not in out, "token is never printed")
    expect("leaks found" in out or "leak" in out.lower(), "gitleaks reported a leak")


def test_clean_repository_passes_and_reports_scanned_objects(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    _commit_token(repo, git, "a.txt", "nothing secret\n")
    code, out = _secrets_only(prepush, repo)
    expect(code == 0, "clean repo passes")
    assert "scanned" in out


def test_branch_named_like_a_tracked_folder_is_still_scanned(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    _commit_token(repo, git, "docs/guide.txt", f"{token}\n")
    git("branch", "docs")
    code, out = _secrets_only(prepush, repo, "docs")
    expect(code == 1, "ambiguous branch name is scanned")
    expect(token not in out, "token hidden")


def test_token_only_in_a_merge_commit_is_found(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    _commit_token(repo, git, "f.txt", "base\n")
    git("checkout", "-q", "-b", "side")
    _commit_token(repo, git, "f.txt", "side\n")
    git("checkout", "-q", "main")
    _commit_token(repo, git, "f.txt", "main\n")
    with pytest.raises(subprocess.CalledProcessError):  # the merge conflicts, as intended
        git("merge", "side", "--no-edit")
    (repo / "f.txt").write_text(f"resolved {token}\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "--no-edit")
    code, out = _secrets_only(prepush, repo)
    expect(code == 1, "merge-only token found")
    expect(token not in out, "token hidden")


def test_gitleaks_allow_comment_does_not_hide_a_token(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    _commit_token(repo, git, "a.txt", f"key = {token}  # gitleaks:allow\n")
    code, _ = _secrets_only(prepush, repo)
    expect(code == 1, "gitleaks:allow ignored")


def test_text_token_in_a_binary_file_is_found(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    (repo / "data.bin").write_bytes(b"\x00\x01\x02" + token.encode() + b"\n" + os.urandom(64))
    (repo / "plain.bin").write_text(f"{token}\n", encoding="utf-8")
    commit(git, "bin")
    code, out = _secrets_only(prepush, repo)
    expect(code == 1, "token in .bin found")
    expect(token not in out, "token hidden")


def test_deleted_and_old_versions_are_scanned(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    _commit_token(repo, git, "old.txt", f"{token}\n")
    git("rm", "-q", "old.txt")
    commit(git, "remove")
    code, _ = _secrets_only(prepush, repo)
    expect(code == 1, "history blob found")


def test_commit_and_tag_messages_are_scanned(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    _commit_token(repo, git, "a.txt", "fine\n")
    git("tag", "-a", "v1", "-m", f"release {token}")
    code, out = _secrets_only(prepush, repo, "v1")
    expect(code == 1, "tag message token found")
    expect(token not in out, "token hidden")
    git("tag", "-d", "v1")
    commit(git, f"oops {token}")
    code, _ = _secrets_only(prepush, repo)
    expect(code == 1, "commit message token found")


def test_replace_refs_cannot_hide_a_secret(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    token = fake_token()
    _commit_token(repo, git, "a.txt", f"{token}\n")
    bad = git("rev-parse", "HEAD:a.txt")
    git("rm", "-q", "a.txt")
    commit(git, "remove")
    clean_file = repo.parent / "clean.txt"
    clean_file.write_text("harmless\n", encoding="utf-8")
    git("replace", bad, git("hash-object", "-w", str(clean_file)))
    code, _ = _secrets_only(prepush, repo)
    expect(code == 1, "replace ref ignored")


def test_hostile_git_dir_cannot_redirect_the_scan(
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = fake_token()
    _commit_token(repo, git, "a.txt", f"{token}\n")
    git("rm", "-q", "a.txt")
    commit(git, "remove")
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(decoy)], check=True)
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    code, _ = _secrets_only(prepush, repo)
    expect(code == 1, "GIT_DIR ignored")


def test_gitleaksignore_and_allowlist_config_are_rejected(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    (repo / ".gitleaksignore").write_text("a.txt:generic-api-key:1\n", encoding="utf-8")
    commit(git, "ignore file")
    code, out = _secrets_only(prepush, repo)
    expect(code == 1 and ".gitleaksignore" in out, ".gitleaksignore rejected")
    git("rm", "-q", ".gitleaksignore")
    (repo / ".gitleaks.toml").write_text(
        '[extend]\nuseDefault = true\n[[allowlists]]\npaths = ["a"]\n', encoding="utf-8"
    )
    commit(git, "allowlist")
    code, out = _secrets_only(prepush, repo)
    expect(code == 1 and "allowlist" in out, "allowlist config rejected")


def test_missing_or_broken_gitleaks_fails(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git, tmp_path: Path
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    code, _ = prepush(repo, "main", "--gitleaks-only", binary=tmp_path / "absent")
    expect(code == 1, "missing binary fails")


def _fake_gitleaks(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake-gitleaks"
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@posix_only
@pytest.mark.parametrize(
    ("body", "label"),
    [
        ("import sys; sys.exit(3)", "tool error"),
        ("import sys; sys.exit(0)", "silent success (nothing scanned)"),
        ("import sys; print('scanned ~0 bytes', file=sys.stderr); sys.exit(0)", "zero bytes"),
    ],
)
def test_gitleaks_failures_and_silent_runs_fail(
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    tmp_path: Path,
    body: str,
    label: str,
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    code, _ = prepush(repo, "main", "--gitleaks-only", binary=_fake_gitleaks(tmp_path, body))
    expect(code == 1, label)


@posix_only
def test_temporary_files_are_private_and_removed_even_after_failure(
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr("tempfile.tempdir", None)
    record = tmp_path / "modes.txt"
    body = (
        "import os, stat, sys\n"
        "d = sys.argv[-1]\n"
        f"lines = [oct(stat.S_IMODE(os.stat(d).st_mode))]\n"
        "lines += [oct(stat.S_IMODE(os.stat(os.path.join(d, f)).st_mode)) for f in os.listdir(d)]\n"
        f"open({str(record)!r}, 'w').write(' '.join(lines))\n"
        "sys.exit(3)\n"
    )
    code, _ = prepush(repo, "main", "--gitleaks-only", binary=_fake_gitleaks(tmp_path, body))
    expect(code == 1, "failure propagates")
    modes = record.read_text(encoding="utf-8").split()
    expect(modes[0] == "0o700" and all(m == "0o600" for m in modes[1:]), "private modes")
    expect(len(modes) > 1, "objects were written")
    expect(list(scratch.iterdir()) == [], "temporary folder removed")


@posix_only
def test_gitleaks_receives_safe_flags_and_a_clean_environment(
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    monkeypatch.setenv("GITLEAKS_CONFIG", "/nonexistent")
    record = tmp_path / "args.txt"
    body = (
        "import os, sys\n"
        f"open({str(record)!r}, 'w').write(' '.join(sys.argv[1:]) + '|' + "
        "str(sorted(k for k in os.environ if k.startswith('GITLEAKS_'))))\n"
        "print('scanned ~10 bytes', file=sys.stderr); print('no leaks found', file=sys.stderr)\n"
    )
    code, _ = prepush(repo, "main", "--gitleaks-only", binary=_fake_gitleaks(tmp_path, body))
    expect(code == 0, "passes")
    args = record.read_text(encoding="utf-8")
    for flag in ("--redact", "--ignore-gitleaks-allow", "--no-banner", "--config"):
        assert flag in args
    assert "[]" in args


def test_unborn_missing_and_odd_refs_fail(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    for refs in ("main", "nope", "^main", "a;touch${IFS}PWNED"):
        code, _ = prepush(repo, refs, "--gitleaks-only")
        expect(code != 0, f"ref {refs!r} fails")
        expect(not (repo / "PWNED").exists(), "nothing executed")
    _commit_token(repo, git, "a.txt", "fine\n")
    git("branch", "a;touch${IFS}PWNED")
    code, _ = prepush(repo, "a;touch${IFS}PWNED", "--gitleaks-only")
    expect(code == 0, "odd but valid branch name is scanned as data")
    expect(not (repo / "PWNED").exists(), "nothing executed")


def test_dirty_working_tree_and_failed_status_stop_the_check(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git, tmp_path: Path
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    (repo / "untracked.txt").write_text("x", encoding="utf-8")
    code, out = prepush(repo, "main")
    expect(code == 1 and "not clean" in out, "dirty tree fails")
    code, out = prepush(tmp_path / "not-a-repo", "main")
    expect(code != 0, "failed git status is not a clean tree")


def test_default_ref_is_the_current_branch(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = fake_token()
    _commit_token(repo, git, "a.txt", f"{token}\n")
    git("checkout", "-q", "-b", "other")
    monkeypatch.delenv("REFS", raising=False)
    code, _ = prepush(repo, "", "--gitleaks-only")
    expect(code == 1, "defaults to the current branch")


def test_full_run_combines_term_scan_and_secret_scan(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    code, out = prepush(repo, "main")
    expect(code == 0, "clean repo passes both scanners")
    assert "private-terms: passed" in out
    (repo / "a.txt").write_text(f"{FAKE_TERM}\n", encoding="utf-8")
    commit(git, "leak a private term")
    code, out = prepush(repo, "main")
    expect(code == 1, "private term fails")
    expect(FAKE_TERM not in out.lower(), "term never printed")


def test_a_missing_term_list_fails_the_full_run(
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    monkeypatch: pytest.MonkeyPatch,
    cfg: Path,
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    monkeypatch.setenv("AUTOBOT_FLOW_PRIVATE_TERMS_FILE", str(cfg / "absent.txt"))
    code, _ = prepush(repo, "main")
    expect(code != 0, "term list required")


def test_detached_head_without_refs_fails(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    git("checkout", "-q", "--detach")
    monkeypatch.delenv("REFS", raising=False)
    code, _ = prepush(repo, "", "--gitleaks-only")
    expect(code == 1, "no current branch")


def test_config_may_only_extend_the_defaults(
    prepush: Callable[..., tuple[int, str]], repo: Path, git: Git
) -> None:
    (repo / ".gitleaks.toml").write_text('[extend]\npath = "other.toml"\n', encoding="utf-8")
    commit(git, "config")
    code, _ = _secrets_only(prepush, repo)
    expect(code == 1, "extend path rejected")


def test_oversized_total_and_empty_scans_fail(
    pp: ModuleType,
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _commit_token(repo, git, "a.txt", "x" * 500 + "\n")
    monkeypatch.setattr(pp, "MAX_OBJECT", 100)
    code, out = _secrets_only(prepush, repo)
    expect(code == 1 and "too large" in out, "oversized file version fails")
    monkeypatch.setattr(pp, "MAX_OBJECT", 1 << 20)
    monkeypatch.setattr(pp, "MAX_TOTAL", 100)
    code, out = _secrets_only(prepush, repo)
    expect(code == 1 and "too much data" in out, "total limit fails")
    monkeypatch.setattr(pp, "MAX_TOTAL", 1 << 30)
    monkeypatch.setattr(pp.git_safe, "batch", lambda *a, **k: iter([("x", "tree", b"")]))
    code, out = _secrets_only(prepush, repo)
    expect(code == 1 and "nothing to scan" in out, "empty scan fails")


def test_combined_evasions_merge_replace_odd_branch_binary_and_hostile_git_dir(
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = fake_token()
    odd = "a;touch${IFS}PWNED"
    _commit_token(repo, git, "f.txt", "base\n")
    git("checkout", "-q", "-b", odd)
    _commit_token(repo, git, "f.txt", "side\n")
    git("checkout", "-q", "main")
    _commit_token(repo, git, "f.txt", "main\n")
    with pytest.raises(subprocess.CalledProcessError):
        git("merge", odd, "--no-edit")
    (repo / "f.txt").write_text("resolved\n", encoding="utf-8")
    (repo / "blob.bin").write_bytes(b"\x00\x01" + token.encode() + b"\n" + os.urandom(32))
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
    code, out = prepush(repo, f"main {odd}", "--gitleaks-only")
    expect(code == 1 and token not in out, "found, and the token is not printed")
    expect(not (repo / "PWNED").exists(), "branch name was only data")


@posix_only
def test_relative_repository_path_and_tool_errors_are_told_apart(
    prepush: Callable[..., tuple[int, str]],
    repo: Path,
    git: Git,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _commit_token(repo, git, "a.txt", "fine\n")
    monkeypatch.chdir(repo)
    code, out = prepush(Path("."), "main", "--gitleaks-only")
    expect(code == 0, "a relative --repo works")
    (repo / ".gitleaks.toml").write_text("this is not toml [", encoding="utf-8")
    commit(git, "broken config")
    code, out = prepush(Path("."), "main", "--gitleaks-only")
    expect(code == 1 and "cannot be read" in out, "broken config fails cleanly")
    git("rm", "-q", "-f", ".gitleaks.toml")
    commit(git, "no config")
    code, out = prepush(
        Path("."),
        "main",
        "--gitleaks-only",
        binary=_fake_gitleaks(repo.parent, "import sys; sys.exit(1)"),
    )
    expect(code == 1 and "found secrets" not in out, "a tool error is not reported as a finding")
