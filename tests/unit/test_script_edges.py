"""Edge cases for the scripts: odd options, unusual archives and failure paths."""

from __future__ import annotations

import io
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from types import ModuleType

import pytest
from helpers import Git, assert_found, commit, expect, make_zip
from support import FAKE_TERM, SCRIPTS, RunScript, load_script

# --- check_private_terms -------------------------------------------------------------


def test_many_matching_lines_are_summarised(run_script: RunScript, work: Path) -> None:
    (work / "many.txt").write_text((FAKE_TERM + "\n") * 30, encoding="utf-8")
    result = run_script("--path", str(work))
    assert_found(result)
    assert "10 more lines" in result.stdout


def test_zip_member_comment_directory_entry_and_zip_bomb(
    pt: ModuleType, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        info = zipfile.ZipInfo("a.txt")
        info.comment = FAKE_TERM.encode()
        z.writestr(info, b"x")
        z.writestr(zipfile.ZipInfo("folder/"), b"")
    (work / "c.zip").write_bytes(buf.getvalue())
    scanner, report = pt.Scanner([FAKE_TERM]), pt.Report()
    scanner.scan_tree(report, work)
    expect(any("(comment)" in f for f in report.findings), "member comment found")
    expect(not report.errors, "directory entries are fine")

    monkeypatch.setattr(pt, "MAX_OBJECT", 1 << 20)
    (work / "c.zip").write_bytes(make_zip({"big": b"\x00" * (4 << 20)}, zipfile.ZIP_DEFLATED))
    with pytest.raises(pt.LimitError):
        pt.Scanner([FAKE_TERM]).scan_tree(pt.Report(), work)


def test_matching_path_hides_the_blob_path_in_history(
    run_script: RunScript, repo: Path, git: Git, cfg: Path
) -> None:
    (cfg / "terms.txt").write_text("secret-dir\n", encoding="utf-8")
    (repo / "secret-dir").mkdir()
    (repo / "secret-dir" / "only.txt").write_text("unique secret-dir content\n", encoding="utf-8")
    commit(git, "add")
    result = run_script("--path", str(repo), "--history")
    assert_found(result, term="secret-dir")
    assert "history blob" in result.stdout and "only.txt" not in result.stdout


def test_option_errors_exit_2(run_script: RunScript, work: Path, tmp_path: Path) -> None:
    assert run_script("--path", str(tmp_path / "absent")).returncode == 2
    assert run_script("--path", str(work), "--ref", "main").returncode == 2


def test_object_ids_are_tips_not_refs(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    sha = git("rev-parse", "HEAD")
    args = ("--path", str(repo), "--history", "--commit-messages")
    ok = run_script(*args, "--tip", sha, "--ref", "refs/heads/main")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert run_script(*args, "--ref", sha).returncode == 2  # an ID is not a branch or tag name
    assert run_script(*args, "--tip", sha[:10]).returncode == 2  # tips are full IDs
    assert run_script(*args, "--tip", "0" * 40).returncode == 2  # and must exist


def test_scripts_run_as_programs(tmp_path: Path) -> None:
    for name in ("fetch_gitleaks.py", "prepush.py", "check_private_terms.py"):
        done = subprocess.run(
            [sys.executable, str(SCRIPTS / name), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0 and "usage" in done.stdout.lower()


# --- git_safe ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def gs() -> ModuleType:
    return load_script("git_safe")


def test_batch_reports_a_missing_object(gs: ModuleType, repo: Path, git: Git) -> None:
    commit(git, "ok")
    with pytest.raises(gs.GitError):
        list(gs.batch(repo, ["0" * 40], 1000))


def test_batch_skips_oversized_bodies_without_reading_them_into_memory(
    gs: ModuleType, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("x" * 5000, encoding="utf-8")
    commit(git, "big")
    blob = git("rev-parse", "HEAD:a.txt")
    expect(list(gs.batch(repo, [blob], 100)) == [(blob, "blob", None)], "body skipped")
    ((_, _, body),) = gs.batch(repo, [blob], 10_000)
    expect(len(body or b"") == 5000, "body kept")


def test_truncated_stream_is_an_error(gs: ModuleType) -> None:
    with pytest.raises(gs.GitError):
        gs._read(io.BytesIO(b"abc"), 10, keep=True)


def test_clean_env_drops_repository_variables_and_disables_replace_refs(gs: ModuleType) -> None:
    env = gs.clean_env({"GIT_DIR": "/x", "GIT_WORK_TREE": "/y", "PATH": "/bin", "HOME": "/h"})
    expect("GIT_DIR" not in env and "GIT_WORK_TREE" not in env, "repository variables dropped")
    expect(env["GIT_NO_REPLACE_OBJECTS"] == "1" and env["PATH"] == "/bin", "safe defaults kept")


# --- fetch_gitleaks ------------------------------------------------------------------


@pytest.fixture(scope="module")
def fg() -> ModuleType:
    return load_script("fetch_gitleaks")


def test_download_uses_https_only(
    fg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(OSError, match="https"):
        fg._download("http://example.invalid/x", tmp_path / "x")

    class Response(io.BytesIO):
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *exc: object) -> None:
            self.close()

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: Response(b"payload"))
    fg._download("https://example.invalid/x", tmp_path / "x")
    assert (tmp_path / "x").read_bytes() == b"payload"


def test_platform_without_a_pin_fails(fg: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(fg.FetchError, match="unsupported"):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums={})


def test_zip_without_the_binary_and_unreadable_archive_fail(fg: ModuleType, tmp_path: Path) -> None:
    import hashlib

    for payload, asset in ((make_zip({"README": b""}), "g.zip"), (b"not an archive", "g.tar.gz")):
        checksums = {"linux/x64": (asset, hashlib.sha256(payload).hexdigest())}

        def download(url: str, dest: Path, data: bytes = payload) -> None:
            dest.write_bytes(data)

        with pytest.raises(fg.FetchError):
            fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)
        assert not list(tmp_path.rglob("gitleaks"))


def test_main_prints_the_binary_path(
    fg: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(fg, "ensure_gitleaks", lambda *a, **k: tmp_path / "gitleaks")
    assert fg.main(["--tools-dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "gitleaks")
