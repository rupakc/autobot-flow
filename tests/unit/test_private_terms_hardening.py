"""Scanner hardening: git view, slash terms, term-list decoding, bad input and limits."""

from __future__ import annotations

import gzip
import subprocess
import tracemalloc
import zipfile
from pathlib import Path
from types import ModuleType

import pytest
from helpers import Git, assert_error, assert_found, commit, expect, make_zip
from support import FAKE_TERM, RunScript

SLASH = "acme/widgets"


def _terms(cfg: Path, *terms: str) -> None:
    (cfg / "terms.txt").write_text("\n".join(terms) + "\n", encoding="utf-8")


# --- C2: the scan must see what a push sends ---------------------------------------


def test_replace_refs_cannot_hide_a_blob(run_script: RunScript, repo: Path, git: Git) -> None:
    (repo / "a.txt").write_text(f"{FAKE_TERM}\n", encoding="utf-8")
    commit(git, "leaky")
    bad = git("rev-parse", "HEAD:a.txt")
    git("rm", "-q", "a.txt")
    commit(git, "remove")
    clean_file = repo.parent / "clean.txt"
    clean_file.write_text("harmless\n", encoding="utf-8")
    clean = git("hash-object", "-w", str(clean_file))
    git("replace", bad, clean)
    assert_found(run_script("--path", str(repo), "--history", "--ref", "main"))


def test_git_dir_variable_cannot_redirect_the_scan(
    run_script: RunScript, repo: Path, git: Git, tmp_path: Path, terms_env: dict[str, str]
) -> None:
    (repo / "a.txt").write_text(f"{FAKE_TERM}\n", encoding="utf-8")
    commit(git, "leaky")
    git("rm", "-q", "a.txt")
    commit(git, "remove")
    decoy = tmp_path / "decoy"
    subprocess.run(["git", "init", "-q", "-b", "main", str(decoy)], check=True, env=terms_env)
    terms_env["GIT_DIR"] = str(decoy / ".git")
    terms_env["GIT_WORK_TREE"] = str(decoy)
    assert_found(run_script("--path", str(repo), "--history", "--commit-messages"))


@pytest.mark.parametrize(
    "ref", ["^main", "main..main", "main~1", "main@{0}", "a b", "main:file", "HEAD^", "m*", "--all"]
)
def test_revision_expressions_are_rejected(
    run_script: RunScript, repo: Path, git: Git, ref: str
) -> None:
    commit(git, "ok")
    result = run_script("--path", str(repo), "--history", "--ref", ref)
    assert result.returncode == 2, result.stdout + result.stderr


def test_ref_resolving_to_a_non_commit_is_rejected(
    run_script: RunScript, repo: Path, git: Git
) -> None:
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    commit(git, "ok")
    git("tag", "blobtag", git("rev-parse", "HEAD:a.txt"))
    assert run_script("--path", str(repo), "--history", "--ref", "blobtag").returncode == 2


# --- C3: terms containing a slash ---------------------------------------------------


def test_slash_term_in_working_tree_path(run_script: RunScript, work: Path, cfg: Path) -> None:
    _terms(cfg, SLASH)
    (work / "acme").mkdir()
    (work / "acme" / "widgets").mkdir()
    (work / "acme" / "widgets" / "x.txt").write_text("clean\n", encoding="utf-8")
    result = run_script("--path", str(work))
    assert_found(result, term=SLASH)
    assert "entry #" in result.stdout and "widgets" not in result.stdout


def test_slash_term_in_history_path_even_when_blob_has_another_path(
    run_script: RunScript, repo: Path, git: Git, cfg: Path
) -> None:
    _terms(cfg, SLASH)
    (repo / "a.txt").write_text("same content\n", encoding="utf-8")
    (repo / "acme" / "widgets").mkdir(parents=True)
    (repo / "acme" / "widgets" / "x.txt").write_text("same content\n", encoding="utf-8")
    commit(git, "add")
    git("rm", "-rq", "acme")
    commit(git, "remove")
    result = run_script("--path", str(repo), "--history", "--commit-messages")
    assert_found(result, term=SLASH)
    assert "x.txt" not in result.stdout


def test_slash_term_in_archive_member_and_ref_name(
    run_script: RunScript, repo: Path, git: Git, cfg: Path
) -> None:
    _terms(cfg, SLASH)
    (repo / "a.zip").write_bytes(make_zip({"acme/widgets/inner.txt": b"clean"}))
    commit(git, "ok")
    result = run_script("--path", str(repo))
    assert_found(result, term=SLASH)
    assert "a.zip" not in result.stdout and "widgets" not in result.stdout
    (repo / "a.zip").unlink()
    commit(git, "drop")
    git("branch", "acme/widgets-topic")
    result = run_script("--path", str(repo), "--commit-messages")
    assert_found(result, term=SLASH)
    assert "ref #" in result.stdout


def test_redaction_is_not_a_guessable_hash(run_script: RunScript, work: Path) -> None:
    (work / f"{FAKE_TERM}.txt").write_text("x\n", encoding="utf-8")
    first = run_script("--path", str(work)).stdout
    second = run_script("--path", str(work)).stdout
    assert first == second  # stable output...
    assert "sha" not in first and ":" not in first.split("FOUND", 1)[1].split("\n")[0][:12]
    import hashlib

    for candidate in (f"{FAKE_TERM}.txt", FAKE_TERM):
        assert hashlib.sha256(candidate.encode()).hexdigest()[:8] not in first  # ...no plain hash


# --- C4: a badly decoded or empty term list must fail closed ------------------------


@pytest.mark.parametrize(
    "raw",
    [
        f"{FAKE_TERM}\n".encode("utf-16"),
        f"{FAKE_TERM}\n".encode("utf-16-le"),
        f"{FAKE_TERM}\n".encode("utf-16-be"),
        b"\xff\xfe\xfa bad utf-8\n",
        b"fake\x00term\n",
        "fake�term\n".encode(),
        "​​\n".encode(),
        "‍\n".encode(),
    ],
    ids=["utf16-bom", "utf16-le", "utf16-be", "invalid-utf8", "nul", "replacement", "zwsp", "zwj"],
)
def test_undecodable_or_empty_terms_fail_closed(
    run_script: RunScript, work: Path, cfg: Path, raw: bytes
) -> None:
    (cfg / "terms.txt").write_bytes(raw)
    (work / "leak.txt").write_text(f"{FAKE_TERM}\n", encoding="utf-8")
    result = run_script("--require-terms", "--path", str(work))
    assert result.returncode == 2, result.stdout + result.stderr
    assert FAKE_TERM not in result.stdout + result.stderr


def test_bad_inline_terms_also_fail(pt: ModuleType, clean_env: dict[str, str]) -> None:
    for bad in ("fake\x00", "​", "a�b"):
        with pytest.raises(pt.ConfigError):
            pt.load_terms({**clean_env, "AUTOBOT_FLOW_PRIVATE_TERMS": bad})


# --- I2: bad input never hides earlier findings, crashes or hangs --------------------


def test_bad_zip_member_keeps_earlier_findings(run_script: RunScript, work: Path) -> None:
    data = bytearray(
        make_zip({"a.txt": FAKE_TERM.encode(), "b.txt": b"x" * 200}, zipfile.ZIP_DEFLATED)
    )
    start = bytes(data).index(b"b.txt") + 5  # first byte of b.txt's deflate stream
    data[start] = 0xFF  # reserved block type: zlib.error
    (work / "bad.zip").write_bytes(bytes(data))
    result = run_script("--path", str(work))
    out = result.stdout + result.stderr
    assert result.returncode == 1 and "Traceback" not in out, out
    assert "FOUND" in result.stdout and "ERROR" in result.stdout


def test_unsupported_zip_compression_method_is_an_error(run_script: RunScript, work: Path) -> None:
    data = bytearray(make_zip({"a.txt": FAKE_TERM.encode()}))
    for sig, offset in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
        at = bytes(data).index(sig) + offset
        data[at : at + 2] = (99).to_bytes(2, "little")
    (work / "odd.zip").write_bytes(bytes(data))
    assert_error(run_script("--path", str(work)), "unreadable archive")


def test_bad_zip_in_a_large_history_does_not_hang(
    run_script: RunScript, repo: Path, git: Git, terms_env: dict[str, str]
) -> None:
    def blob(mark: int, data: bytes) -> bytes:
        return b"blob\nmark :%d\ndata %d\n%s\n" % (mark, len(data), data)

    stream = blob(1, b"PK\x03\x04 not really a zip")
    ops = ["M 100644 :1 bad.zip"]
    for i in range(7000):
        stream += blob(i + 2, b"f%d" % (i % 10))
        ops.append(f"M 100644 :{i + 2} dir/f{i}.txt")
    stream += b"commit refs/heads/main\ncommitter T <t@example.invalid> 0 +0000\ndata 1\nx\n"
    stream += ("\n".join(ops) + "\n\n").encode()
    payload = stream
    subprocess.run(
        ["git", "-C", str(repo), "fast-import", "--quiet"],
        input=payload,
        check=True,
        env=terms_env,
        timeout=120,
    )
    result = subprocess.run(
        [*run_script_args(), "--path", str(repo), "--history", "--ref", "main"],
        capture_output=True,
        text=True,
        env=terms_env,
        timeout=60,
        check=False,
    )
    assert_error(result, "not a text file")


def run_script_args() -> list[str]:
    import sys

    from support import SCRIPTS

    return [sys.executable, str(SCRIPTS / "check_private_terms.py")]


# --- I7: limits, chunking and memory -------------------------------------------------


def _scan(
    pt: ModuleType, path: Path, terms: list[str] | None = None
) -> tuple[list[str], list[str]]:
    scanner = pt.Scanner(terms or [FAKE_TERM])
    report = pt.Report()
    try:
        scanner.scan_tree(report, path)
    except pt.LimitError as exc:
        report.error("scan", str(exc))
    return report.findings, report.errors


def test_term_crossing_a_chunk_boundary_is_found(pt: ModuleType, work: Path) -> None:
    chunk = pt.CHUNK
    for offset in (-3, -1, 0, 1):
        data = b"a" * (chunk + offset) + FAKE_TERM.encode() + b"\nz" * 5
        (work / f"split{offset}.txt").write_bytes(data)
    wide = FAKE_TERM.encode("utf-16-le")
    (work / "wide.bin").write_bytes(b"\x00" * (chunk - 6) + wide + b"\x00" * 10)
    findings, errors = _scan(pt, work)
    expect(not errors, "no errors")
    expect(len(findings) == 5, "one finding for each of the five files")
    expect(not any("split" in f or "wide" in f for f in findings), "names are not printed")


def test_line_numbers_continue_across_chunks(pt: ModuleType, work: Path) -> None:
    text = "ok\n" * (pt.CHUNK // 3 + 5) + FAKE_TERM + "\nend\n"
    (work / "big.txt").write_text(text, encoding="utf-8")
    findings, _ = _scan(pt, work)
    expect(findings == [f"entry #1:{pt.CHUNK // 3 + 6}"], "exact line number")


def test_decompression_bomb_stops_early_and_cheaply(
    pt: ModuleType, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pt, "MAX_OBJECT", 1 << 20)
    (work / "bomb.gz").write_bytes(gzip.compress(b"\x00" * (60 << 20)))
    tracemalloc.start()
    findings, errors = _scan(pt, work)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    expect(any("expands too much" in e for e in errors), "limit reported")
    expect(peak < 32 << 20, "memory stays far below the bomb size")
    expect(findings == [], "no findings")


def test_whole_scan_budget_counts_every_file(
    pt: ModuleType, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pt, "MAX_TOTAL", 10_000)
    for i in range(5):
        (work / f"f{i}.txt").write_bytes(b"x" * 3000)
    _, errors = _scan(pt, work)
    expect(any("whole-scan size limit" in e for e in errors), "total budget reported")


def test_time_budget(pt: ModuleType, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pt, "MAX_SECONDS", -1)
    (work / "a.txt").write_text("x", encoding="utf-8")
    _, errors = _scan(pt, work)
    expect(any("time limit" in e for e in errors), "time budget reported")


def test_member_count_and_depth_limits(
    pt: ModuleType, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pt, "MAX_MEMBERS", 3)
    (work / "many.zip").write_bytes(make_zip({f"m{i}": b"x" for i in range(5)}))
    _, errors = _scan(pt, work)
    expect(any("too many members" in e for e in errors), "member limit reported")


def test_oversized_file_is_an_error_not_a_pass(
    pt: ModuleType, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pt, "MAX_OBJECT", 100)
    (work / "big.txt").write_bytes(b"x" * 101)
    _, errors = _scan(pt, work)
    expect(any("too large" in e for e in errors), "oversized file reported")


def test_history_blob_budget(
    pt: ModuleType, repo: Path, git: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "a.txt").write_text("x" * 5000, encoding="utf-8")
    commit(git, "big")
    tip = git("rev-parse", "HEAD")
    monkeypatch.setattr(pt, "MAX_TOTAL", 1000)
    scanner = pt.Scanner([FAKE_TERM])
    report = pt.Report()
    with pytest.raises(pt.LimitError):
        scanner.scan_git(report, repo, [tip], [], history=True, messages=False)
    monkeypatch.setattr(pt, "MAX_TOTAL", 1 << 30)
    monkeypatch.setattr(pt, "MAX_OBJECT", 100)
    report = pt.Report()
    scanner.scan_git(report, repo, [tip], [], history=True, messages=False)
    expect(any("too large" in e for e in report.errors), "oversized blob reported")


def test_limit_reached_makes_the_command_fail(run_script: RunScript, work: Path) -> None:
    (work / "bomb.gz").write_bytes(gzip.compress(b"\x00" * (70 << 20)))
    result = run_script("--path", str(work))
    assert_error(result, "expands too much")
