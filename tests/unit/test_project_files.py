"""Makefile and CI workflow properties that protect the push path."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import FAKE_TERM, ROOT
from helpers import Git, commit

WORKFLOWS = ROOT / ".github" / "workflows"
SHA_PIN = re.compile(r"^[\w./-]+@[0-9a-f]{40}(\s|$)")


def _workflow(name: str) -> dict[str, object]:
    loaded = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    loaded["on"] = loaded.pop(True, loaded.get("on"))  # YAML reads a bare `on` as True
    return loaded  # type: ignore[no-any-return]


def _steps(workflow: dict[str, object]) -> list[dict[str, object]]:
    jobs: dict[str, dict[str, object]] = workflow["jobs"]  # type: ignore[assignment]
    return [s for job in jobs.values() for s in job["steps"]]  # type: ignore[union-attr]


@pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")
@pytest.mark.skipif(os.name == "nt", reason="stub scripts are POSIX")
def test_prepush_recipe_passes_refs_as_data_and_does_not_echo_them(
    tmp_path: Path, repo: Path, git: Git
) -> None:
    commit(git, "init")
    shutil.copy(ROOT / "Makefile", repo / "Makefile")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    seen = tmp_path / "seen.txt"
    stub = stubs / "uv"
    stub.write_text(
        '#!/bin/sh\nprintf "%s" "$REFS" > "$SEEN"\nprintf "%s" "$*" > "$SEEN.args"\nexit 0\n',
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    hostile = f"a;touch${{IFS}}PWNED {FAKE_TERM}-x $(touch PWNED2) `touch PWNED3`"
    env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}", "SEEN": str(seen)}
    env["REFS"] = hostile
    done = subprocess.run(
        ["make", "-C", str(repo), "prepush"], capture_output=True, text=True, env=env, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert seen.read_text(encoding="utf-8") == hostile  # delivered intact, as data
    for marker in ("PWNED", "PWNED2", "PWNED3"):
        assert not (repo / marker).exists()
    assert FAKE_TERM not in done.stdout + done.stderr  # no ref echoed by make
    assert "prepush.py" in seen.with_name("seen.txt.args").read_text(encoding="utf-8")
    assert "prepush.py" not in done.stdout  # the command line itself is hidden


def test_makefile_recipe_has_no_ref_in_shell_text() -> None:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = text.split("prepush:", 1)[1]
    assert "$(REFS)" not in recipe and "${REFS}" not in recipe
    assert "export REFS" in text
    assert "git status" not in text  # the logic lives in scripts/prepush.py


def test_pr_workflow_never_sees_the_secret_and_reports_not_run() -> None:
    ci = _workflow("ci.yml")
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "pull_request_target" not in text
    jobs: dict[str, object] = ci["jobs"]  # type: ignore[assignment]
    assert "private-terms-not-run" in jobs
    assert not any("private-terms-main" in name for name in jobs)
    assert "not_run" in text and "NOT a pass" in text


def test_real_term_scan_runs_only_on_main_pushes_and_fails_without_the_secret() -> None:
    wf = _workflow("private-terms.yml")
    text = (WORKFLOWS / "private-terms.yml").read_text(encoding="utf-8")
    assert wf["on"] == {"push": {"branches": ["main"]}}
    assert "pull_request" not in text
    jobs: dict[str, dict[str, object]] = wf["jobs"]  # type: ignore[assignment]
    assert list(jobs) == ["private-terms-main"]
    assert "AUTOBOT_FLOW_PRIVATE_TERMS" in text and "exit 1" in text
    assert "--require-terms --history --commit-messages" in text


@pytest.mark.parametrize("name", ["ci.yml", "audit.yml", "private-terms.yml"])
def test_workflows_are_pinned_least_privilege_and_time_limited(name: str) -> None:
    wf = _workflow(name)
    assert wf["permissions"] == {"contents": "read"}
    jobs: dict[str, dict[str, object]] = wf["jobs"]  # type: ignore[assignment]
    assert all("timeout-minutes" in job for job in jobs.values())
    for step in _steps(wf):
        uses = step.get("uses")
        if uses:
            assert SHA_PIN.match(str(uses) + " "), uses


def test_secret_scan_job_uses_the_shared_script() -> None:
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/prepush.py --gitleaks-only" in text
    assert "fetch-depth: 0" in text
    assert "dependabot" not in text.lower()
    assert yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())["version"] == 2


def test_coverage_includes_scripts_and_counts_subprocesses() -> None:
    import tomllib

    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    run = config["tool"]["coverage"]["run"]
    assert "scripts" in run["source"] and "autobot_flow" in run["source"]
    assert run["branch"] is True and run.get("parallel") is True
    assert "subprocess" in run["patch"]
    assert config["tool"]["coverage"]["report"]["fail_under"] == 95
    assert not config["tool"]["coverage"]["report"].get("exclude_lines")
    assert not config["tool"]["coverage"]["run"].get("omit")
