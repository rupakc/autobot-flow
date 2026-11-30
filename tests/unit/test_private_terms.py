"""Tests for the private-term scanner. Every term here is made up."""

from __future__ import annotations

import base64
import bz2
import gzip
import io
import lzma
import os
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
from helpers import Git, assert_error, assert_found, commit, expect, make_tar, make_zip
from support import FAKE_TERM, RunScript

# --- scan_text and term loading -------------------------------------------------


def test_scan_is_case_insensitive_and_returns_only_lines(pt: ModuleType) -> None:
    assert pt.scan_text("ok\nuses ACME-Internal here", ["acme-internal"]) == [2]


def test_scan_text_without_terms_or_matches(pt: ModuleType) -> None:
    assert pt.scan_text("nothing here", []) == []
    assert pt.scan_text("nothing here", ["acme-internal"]) == []
    assert pt.scan_text("a\nb", ["  ", ""]) == []


@pytest.mark.parametrize(
    "text",
    [
        "acme\u200b-internal",  # zero-width character inside
        "\uff41\uff43\uff4d\uff45-internal",  # full-width letters
        "ACME-Internal",
    ],
)
def test_scan_text_sees_case_width_and_invisible_characters(pt: ModuleType, text: str) -> None:
    assert pt.scan_text(f"clean\n{text}\n", [FAKE_TERM]) == [2]


@pytest.mark.parametrize(
    "text",
    [
        base64.b64encode(FAKE_TERM.encode()).decode(),
        FAKE_TERM.encode().hex(),
        "acme%2Dinternal",
        "acme\\x2dinternal",
        "acme&#45;internal",
    ],
)
def test_encoded_terms_are_a_documented_limit(pt: ModuleType, text: str) -> None:
    """Base64, hex, percent, escape and entity encodings are deliberately not decoded."""
    assert pt.scan_text(f"clean\n{text}\n", [FAKE_TERM]) == []


def test_load_terms_precedence_and_cleaning(
    pt: ModuleType, cfg: Path, clean_env: dict[str, str]
) -> None:
    terms_file = cfg / "t.txt"
    terms_file.write_text("# comment\n\n First-Fake \nsecond-fake\n", encoding="utf-8")
    both = {
        **clean_env,
        "AUTOBOT_FLOW_PRIVATE_TERMS_FILE": str(terms_file),
        "AUTOBOT_FLOW_PRIVATE_TERMS": "env-fake",
    }
    expect(pt.load_terms(both) == ["First-Fake", "second-fake"], "file wins over variable")
    only_env = {**clean_env, "AUTOBOT_FLOW_PRIVATE_TERMS": "env-a\n\nenv-b\n"}
    expect(pt.load_terms(only_env) == ["env-a", "env-b"], "variable list")
    default = Path(clean_env["HOME"]) / ".autobot-flow-private" / "terms.txt"
    default.parent.mkdir()
    default.write_text("default-fake\n", encoding="utf-8")
    expect(pt.load_terms(clean_env) == ["default-fake"], "default file under the given HOME")
    # BOMs are tolerated
    default.write_bytes(b"\xef\xbb\xbfbom-fake\n")
    expect(pt.load_terms(clean_env) == ["bom-fake"], "utf-8 BOM")


def test_load_terms_none_and_unreadable(
    pt: ModuleType, cfg: Path, clean_env: dict[str, str]
) -> None:
    expect(pt.load_terms(clean_env) == [], "no list configured")
    missing = {**clean_env, "AUTOBOT_FLOW_PRIVATE_TERMS_FILE": str(cfg / "absent.txt")}
    with pytest.raises(pt.ConfigError):
        pt.load_terms(missing)


def test_default_list_never_uses_the_os_home_fallback(pt: ModuleType) -> None:
    # No HOME and no USERPROFILE: the scanner must not ask the OS (Path.home raises in tests).
    expect(pt.load_terms({}) == [], "no home means no default list")


# --- command line ---------------------------------------------------------------


def test_output_never_contains_the_term(run_script: RunScript, work: Path) -> None:
    (work / "notes.txt").write_text(f"hello\nsee {FAKE_TERM}\n", encoding="utf-8")
    result = run_script("--path", str(work))
    assert result.returncode == 1
    assert FAKE_TERM not in (result.stdout + result.stderr).lower()
    assert "entry #1:2" in result.stdout and "notes.txt" not in result.stdout


def test_clean_tree_passes(run_script: RunScript, work: Path) -> None:
    (work / "ok.txt").write_text("nothing private\n", encoding="utf-8")
    result = run_script("--path", str(work))
    assert result.returncode == 0, result.stdout + result.stderr


def test_required_terms_missing_fails_closed(run_script_without_terms: RunScript) -> None:
    assert run_script_without_terms("--require-terms").returncode == 2


def test_missing_terms_without_require_reports_not_run(
    run_script_without_terms: RunScript,
) -> None:
    result = run_script_without_terms()
    assert result.returncode == 0
    assert "not_run" in result.stdout
    assert "passed" not in result.stdout.lower()


def test_empty_term_list_is_missing(
    run_script_without_terms: RunScript, clean_env: dict[str, str], cfg: Path
) -> None:
    empty = cfg / "empty.txt"
    empty.write_text("# only a comment\n", encoding="utf-8")
    clean_env["AUTOBOT_FLOW_PRIVATE_TERMS_FILE"] = str(empty)
    assert run_script_without_terms("--require-terms").returncode == 2


def test_configured_but_unreadable_file_is_an_error(
    run_script_without_terms: RunScript, clean_env: dict[str, str], cfg: Path
) -> None:
    clean_env["AUTOBOT_FLOW_PRIVATE_TERMS_FILE"] = str(cfg / "absent.txt")
    assert run_script_without_terms().returncode == 2


# --- working tree: names, archives, encodings -------------------------------------


def test_finds_term_in_filename_and_redacts_it(run_script: RunScript, work: Path) -> None:
    (work / f"{FAKE_TERM}-notes.txt").write_text("clean\n", encoding="utf-8")
    (work / f"dir-{FAKE_TERM.upper()}").mkdir()
    result = run_script("--path", str(work))
    assert_found(result)
    assert "FOUND entry #1" in result.stdout and "FOUND entry #2" in result.stdout
    assert "notes" not in result.stdout.lower()  # names are never printed


def test_finds_term_inside_wheel(run_script: RunScript, work: Path) -> None:
    (work / "pkg-0.1-py3-none-any.whl").write_bytes(
        make_zip({"pkg/__init__.py": f"x = '{FAKE_TERM}'\n".encode()})
    )
    assert_found(run_script("--path", str(work)))


def test_finds_term_in_wheel_member_name(run_script: RunScript, work: Path) -> None:
    (work / "pkg.whl").write_bytes(make_zip({f"pkg/{FAKE_TERM}.py": b"x = 1\n"}))
    assert_found(run_script("--path", str(work)))


def test_finds_term_inside_sdist(run_script: RunScript, work: Path) -> None:
    (work / "pkg-0.1.tar.gz").write_bytes(
        make_tar({"pkg-0.1/README": f"{FAKE_TERM}\n".encode()}, mode="w:gz")
    )
    assert_found(run_script("--path", str(work)))


@pytest.mark.parametrize(
    ("name", "compress"),
    [
        ("a.tar.bz2", lambda raw: bz2.compress(raw)),
        ("a.tar.xz", lambda raw: lzma.compress(raw)),
        ("blob.dat", lambda raw: raw),  # renamed tar, found by content
    ],
)
def test_finds_term_in_other_tar_flavours(
    run_script: RunScript, work: Path, name: str, compress: Callable[[bytes], bytes]
) -> None:
    raw = make_tar({"inner.txt": FAKE_TERM.encode()})
    (work / name).write_bytes(compress(raw))
    assert_found(run_script("--path", str(work)))


def test_finds_term_in_renamed_zip_and_gzip(run_script: RunScript, work: Path) -> None:
    (work / "innocent.txt").write_bytes(make_zip({"a.txt": FAKE_TERM.encode()}))
    (work / "other.bin").write_bytes(gzip.compress(FAKE_TERM.encode()))
    result = run_script("--path", str(work))
    assert_found(result)
    assert "entry #1" in result.stdout and "entry #2" in result.stdout
    assert "innocent" not in result.stdout and "other.bin" not in result.stdout


def test_finds_term_in_nested_archives(run_script: RunScript, work: Path) -> None:
    inner = make_zip({"deep.txt": FAKE_TERM.encode()})
    middle = make_tar({"inner.zip": inner}, mode="w:gz")
    (work / "outer.zip").write_bytes(make_zip({"middle.tgz": middle}))
    assert_found(run_script("--path", str(work)))


def test_too_deep_nesting_fails_closed(run_script: RunScript, work: Path) -> None:
    data = b"harmless"
    for _ in range(12):
        data = make_zip({"n.zip": data})
    (work / "deep.zip").write_bytes(data)
    result = run_script("--path", str(work))
    assert_error(result, "too deep")


@pytest.mark.parametrize(
    "name", ["broken.whl", "broken.zip", "broken.tar.gz", "broken.tgz", "broken.xz", "broken.bz2"]
)
def test_unreadable_archive_fails(run_script: RunScript, work: Path, name: str) -> None:
    (work / name).write_bytes(b"this is not an archive")
    result = run_script("--path", str(work))
    assert_error(result, "unreadable archive")


def test_corrupt_content_with_archive_magic_fails(run_script: RunScript, work: Path) -> None:
    (work / "x.dat").write_bytes(b"PK\x03\x04" + b"\x00" * 40)
    (work / "y.dat").write_bytes(b"\x1f\x8b" + b"\x00" * 40)
    result = run_script("--path", str(work))
    assert_error(result, "ERROR entry #1")
    assert "entry #2" in result.stdout and "y.dat" not in result.stdout


@pytest.mark.parametrize("magic", [b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07\x00", b"\x28\xb5\x2f\xfd"])
def test_unsupported_archive_formats_fail_closed(
    run_script: RunScript, work: Path, magic: bytes
) -> None:
    (work / "x.dat").write_bytes(magic + b"\x00" * 40)
    result = run_script("--path", str(work))
    assert_error(result, "unsupported archive")


def test_encrypted_zip_member_fails_closed(run_script: RunScript, work: Path) -> None:
    data = bytearray(make_zip({"a.txt": b"secret"}))
    # set the "encrypted" flag in both the local and central headers
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):
        at = data.index(sig)
        flag_at = at + (6 if sig == b"PK\x03\x04" else 8)
        data[flag_at] |= 1
    (work / "enc.zip").write_bytes(bytes(data))
    result = run_script("--path", str(work))
    assert_error(result, "encrypted")


def test_finds_term_in_tar_link_target_and_zip_comment(run_script: RunScript, work: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = f"/x/{FAKE_TERM}"
        t.addfile(link)
    (work / "links.tar").write_bytes(buf.getvalue())
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as z:
        z.writestr("a.txt", b"x")
        z.comment = FAKE_TERM.encode()
    (work / "commented.zip").write_bytes(zbuf.getvalue())
    result = run_script("--path", str(work))
    assert_found(result)
    assert "entry #1" in result.stdout and "entry #2" in result.stdout
    assert "links.tar" not in result.stdout and "commented.zip" not in result.stdout


@pytest.mark.posix_only(reason="creating a symlink on Windows needs a privilege that CI lacks")
def test_finds_term_in_symlink_target_without_following(run_script: RunScript, work: Path) -> None:
    (work / "link").symlink_to(f"missing/{FAKE_TERM}")
    outside = work.parent / "outside"
    outside.mkdir()
    (outside / "f.txt").write_text(FAKE_TERM, encoding="utf-8")
    (work / "dirlink").symlink_to(outside, target_is_directory=True)
    result = run_script("--path", str(work))
    assert_found(result)
    assert "(link target)" in result.stdout
    assert "f.txt" not in result.stdout  # the target directory is not followed


@pytest.mark.posix_only(reason="named pipes (os.mkfifo) do not exist on Windows")
def test_special_files_are_not_opened(run_script: RunScript, work: Path) -> None:
    os.mkfifo(work / "pipe")
    assert run_script("--path", str(work)).returncode == 0


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_finds_term_in_wide_encodings(run_script: RunScript, work: Path, encoding: str) -> None:
    (work / "wide.txt").write_bytes(f"hello\n{FAKE_TERM}\n".encode(encoding))
    assert_found(run_script("--path", str(work)))


def test_finds_term_in_odd_aligned_utf16(run_script: RunScript, work: Path) -> None:
    (work / "odd.bin").write_bytes(b"\x01" + FAKE_TERM.encode("utf-16-le"))
    assert_found(run_script("--path", str(work)))


def test_finds_term_in_binary_files_but_not_in_encoded_text(
    run_script: RunScript, work: Path
) -> None:
    (work / "blob.bin").write_bytes(b"\x00\x01\x02" + FAKE_TERM.encode() + b"\xff\xfe")
    (work / "enc.txt").write_text(base64.b64encode(FAKE_TERM.encode()).decode(), encoding="utf-8")
    result = run_script("--path", str(work))
    assert_found(result)
    assert "entry #1" in result.stdout
    assert "entry #2" not in result.stdout  # enc.txt: base64 is a documented limit


def test_build_output_mode_skips_only_git_and_pycache(run_script: RunScript, work: Path) -> None:
    for skipped in (".git", "pkg/__pycache__"):
        (work / skipped).mkdir(parents=True)
        (work / skipped / "f.txt").write_text(FAKE_TERM, encoding="utf-8")
    assert run_script("--path", str(work)).returncode == 0
    (work / ".venv").mkdir()
    (work / ".venv" / "f.txt").write_text(FAKE_TERM, encoding="utf-8")
    assert_found(run_script("--path", str(work)))


@pytest.mark.posix_only(reason="chmod 0 does not make a file unreadable to its owner on Windows")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can read anything")
def test_unreadable_file_fails(run_script: RunScript, work: Path) -> None:
    secret = work / "locked.txt"
    secret.write_text("x", encoding="utf-8")
    secret.chmod(0)
    try:
        result = run_script("--path", str(work))
    finally:
        secret.chmod(0o600)
    assert_error(result, "unreadable")


# --- git history ------------------------------------------------------------------


def test_history_finds_deleted_file(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "gone.txt").write_text(f"{FAKE_TERM}\n", encoding="utf-8")
    commit(git, "add")
    (repo / "gone.txt").unlink()
    commit(git, "remove")
    assert run_script("--path", str(repo)).returncode == 0  # working tree is clean
    result = run_script("--path", str(repo), "--history")
    assert_found(result)
    assert "history blob" in result.stdout


def test_history_finds_renamed_away_path_name(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / f"{FAKE_TERM}.txt").write_text("harmless\n", encoding="utf-8")
    commit(git, "add")
    git("mv", f"{FAKE_TERM}.txt", "fine.txt")
    commit(git, "rename")
    assert_found(run_script("--path", str(repo), "--history"))


def test_archive_blob_in_history_is_an_error_not_searched(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.whl").write_bytes(make_zip({"x.py": FAKE_TERM.encode()}))
    commit(git, "add")
    git("rm", "-q", "a.whl")
    commit(git, "remove")
    result = run_script("--path", str(repo), "--history")
    assert_error(result, "not a text file")
    assert FAKE_TERM not in result.stdout.lower()


def test_commit_message_and_author_fields(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    assert run_script("--path", str(repo), "--history", "--commit-messages").returncode == 0
    commit(git, f"mention {FAKE_TERM}")
    assert_found(run_script("--path", str(repo), "--commit-messages"))


@pytest.mark.parametrize(
    "env",
    [
        {"GIT_AUTHOR_NAME": f"{FAKE_TERM} person"},
        {"GIT_AUTHOR_EMAIL": f"dev@{FAKE_TERM}.example"},
        {"GIT_COMMITTER_NAME": f"{FAKE_TERM} person"},
        {"GIT_COMMITTER_EMAIL": f"dev@{FAKE_TERM}.example"},
    ],
)
def test_author_and_committer_fields(
    run_script: RunScript, repo: Path, git: Git, env: dict[str, str]
) -> None:
    commit(git, "clean message", **env)
    assert_found(run_script("--path", str(repo), "--commit-messages"))


def test_history_flag_alone_ignores_messages(run_script: RunScript, repo: Path, git: Git) -> None:
    commit(git, f"mention {FAKE_TERM}")
    assert run_script("--path", str(repo), "--history").returncode == 0


def test_annotated_tag_message_and_name(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    git("tag", "-a", "v1", "-m", "release notes")
    args = ("--path", str(repo), "--history", "--commit-messages", "--ref", "v1")
    assert run_script(*args).returncode == 0
    git("tag", "-a", "v2", "-m", f"about {FAKE_TERM}")
    assert_found(run_script("--path", str(repo), "--commit-messages", "--ref", "v2"))
    assert_found(run_script("--path", str(repo), "--commit-messages"))  # all refs
    git("tag", f"{FAKE_TERM}-lightweight")
    git("tag", "-d", "v2")
    assert_found(
        run_script("--path", str(repo), "--commit-messages", "--ref", f"{FAKE_TERM}-lightweight")
    )


def test_nested_tag_objects_are_followed(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    git("tag", "-a", "inner", "-m", f"about {FAKE_TERM}")
    git("tag", "-a", "outer", "-m", "clean", "inner")
    git("tag", "-d", "inner")
    assert_found(run_script("--path", str(repo), "--commit-messages", "--ref", "outer"))


def test_only_the_requested_refs_are_scanned(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    git("checkout", "-q", "-b", "side")
    (repo / "b.txt").write_text(f"{FAKE_TERM}\n", encoding="utf-8")
    commit(git, "side work")
    git("rm", "-q", "b.txt")
    commit(git, "side cleanup")
    git("checkout", "-q", "main")
    ok = ("--path", str(repo), "--history", "--commit-messages")
    assert run_script(*ok, "--ref", "main").returncode == 0
    assert_found(run_script(*ok, "--ref", "side"))
    assert_found(run_script(*ok, "--ref", "main", "--ref", "side"))
    assert_found(run_script(*ok))  # default is every ref
    assert_found(run_script(*ok, "--ref", "refs/heads/side"))


def test_branch_name_with_term_is_found(run_script: RunScript, repo: Path, git: Git) -> None:
    commit(git, "ok")
    git("branch", f"{FAKE_TERM}-feature")
    result = run_script("--path", str(repo), "--commit-messages")
    assert_found(result)
    assert "ref #" in result.stdout and "feature" not in result.stdout  # ref names are not printed


@pytest.mark.parametrize("ref", ["nope", "refs/heads/nope", "-x", "--all", ""])
def test_missing_or_odd_ref_fails(run_script: RunScript, repo: Path, git: Git, ref: str) -> None:
    commit(git, "ok")
    result = run_script("--path", str(repo), "--history", "--ref", ref)
    assert result.returncode == 2, result.stdout + result.stderr


def test_unborn_ref_fails(run_script: RunScript, repo: Path) -> None:
    result = run_script("--path", str(repo), "--history", "--ref", "main")
    assert result.returncode == 2


def test_history_outside_a_repository_is_an_error(run_script: RunScript, work: Path) -> None:
    assert run_script("--path", str(work), "--history").returncode == 2


def test_empty_repository_default_refs_pass(run_script: RunScript, repo: Path) -> None:
    assert run_script("--path", str(repo), "--history", "--commit-messages").returncode == 0


def test_history_clean_passes_and_reports_checked_scope(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("fine\n", encoding="utf-8")
    commit(git, "ok")
    result = run_script("--path", str(repo), "--history", "--commit-messages", "--ref", "main")
    assert result.returncode == 0
    assert "passed" in result.stdout


@pytest.mark.parametrize(
    ("name", "compress"),
    [
        ("clean.tar.bz2", lambda raw: bz2.compress(raw)),
        ("clean.tar.xz", lambda raw: lzma.compress(raw)),
        ("clean.tar.gz", lambda raw: gzip.compress(raw)),
        ("clean.lzma", lambda raw: lzma.compress(raw, format=lzma.FORMAT_ALONE)),
    ],
)
def test_clean_compressed_files_pass_without_a_crash(
    run_script: RunScript, work: Path, name: str, compress: Callable[[bytes], bytes]
) -> None:
    (work / name).write_bytes(compress(make_tar({"inner.txt": b"nothing private"})))
    result = run_script("--path", str(work))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_finds_term_in_legacy_lzma_archive(run_script: RunScript, work: Path) -> None:
    (work / "old.lzma").write_bytes(lzma.compress(FAKE_TERM.encode(), format=lzma.FORMAT_ALONE))
    assert_found(run_script("--path", str(work)))


def test_finds_non_ascii_term_in_legacy_encodings(
    run_script: RunScript, work: Path, cfg: Path
) -> None:
    (cfg / "terms.txt").write_text("acm\u00e9-interne\n", encoding="utf-8")
    (work / "latin1.txt").write_bytes("hello\nacm\u00e9-interne\n".encode("latin-1"))
    (work / "cp1252.txt").write_bytes("caf\u20ac\nacm\u00e9-interne\n".encode("cp1252"))
    (work / "utf8.txt").write_bytes("ACM\u00c9-INTERNE\n".encode())
    result = run_script("--path", str(work))
    assert_found(result, term="acm\u00e9-interne")
    for number in (1, 2, 3):  # cp1252.txt, latin1.txt, utf8.txt in sorted order
        assert f"entry #{number}" in result.stdout
    assert ".txt" not in result.stdout


def test_odd_text_does_not_crash(run_script: RunScript, work: Path) -> None:
    (work / "odd.txt").write_text("\\UFFFFFFFF \\ud800 %zz &#xFFFFFFFF; \\x", encoding="utf-8")
    assert run_script("--path", str(work)).returncode == 0
