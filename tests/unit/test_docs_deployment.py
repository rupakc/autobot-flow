"""The deployment guide says only what the code does."""

from __future__ import annotations

import re
import subprocess
import sys

from support import ROOT, load_script

from autobot_flow.service.api import ROUTES

WIKI = ROOT / "docs" / "wiki"
SRC = ROOT / "src" / "autobot_flow"


def guide() -> str:
    return (WIKI / "Deployment.md").read_text(encoding="utf-8")


def test_guide_exists_and_is_linked_from_the_command_line_page() -> None:
    assert (WIKI / "Deployment.md").is_file()
    assert "(Deployment)" in (WIKI / "Command-Line.md").read_text(encoding="utf-8")


def test_every_cli_flag_in_the_guide_exists_in_the_parser() -> None:
    text = subprocess.run(
        [sys.executable, "-m", "autobot_flow", "serve", "--help"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    in_help = set(re.findall(r"--[a-z][a-z-]+", text))
    in_guide = set(re.findall(r"`(--[a-z][a-z-]+)", guide()))
    assert in_guide and in_guide <= in_help | {"--time", "--build-arg"}
    for flag in (
        "--check",
        "--probe",
        "--require-no-holds",
        "--allow-fully-autonomous",
        "--no-auth",
    ):
        assert flag in guide() and flag in in_help


def test_every_api_route_in_the_guide_is_served() -> None:
    documented = set(re.findall(r"`(GET|POST) (/[^`\s]*)`", guide()))
    served = {
        (method, re.sub(r"\(\[A-Za-z0-9\]\{1,32\}\)", "{id}", pattern.pattern))
        for method, pattern, _, _ in ROUTES
    }
    assert documented == served


def test_every_env_var_in_the_guide_is_read_by_the_code() -> None:
    code = "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.py"))
    names = set(re.findall(r"AUTOBOT_FLOW_[A-Z_]+", guide()))
    assert names
    for name in names:
        assert name.removesuffix("_FILE") in code, name


def test_no_vendor_or_overclaiming_words() -> None:
    text = guide().lower()
    words = ("aws", "azure", "gcp", "cloud run", "fargate", "eks", "gke", "ecs")
    for word in words:
        assert not re.search(rf"\b{word}\b", text), word
    for phrase in ("production-ready", "highly available", "scalable", "works on any cloud"):
        assert phrase not in text
    assert "not tested on a live cluster" in text and "has been run" in text


def test_the_guide_does_not_claim_what_was_not_run() -> None:
    text = guide()
    assert "Not run: Kubernetes" in text
    assert "The Kubernetes example is not tested on a live cluster" in text


def test_no_home_paths_or_private_hosts_in_the_guide() -> None:
    text = guide()
    assert "/Users/" not in text and "/home/" not in text
    for host in re.findall(r"https?://([A-Za-z0-9.-]+)", text):
        assert host in {"127.0.0.1", "localhost", "0.0.0.0"}


def test_internal_links_resolve() -> None:
    for target in re.findall(r"\]\(([A-Za-z-]+)(?:#[^)]*)?\)", guide()):
        assert (WIKI / f"{target}.md").is_file(), target


def test_dockerfile_continuation_at_the_end_is_kept() -> None:
    checker = load_script("check_deploy_files")
    assert checker._instructions("RUN a \\\n") == [("RUN", "a")]
