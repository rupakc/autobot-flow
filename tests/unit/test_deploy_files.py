"""The Dockerfile, ignore file and example manifests follow the deployment rules."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
from support import ROOT, load_script

SECRET_REF = (
    "valueFrom:\n"
    "                secretKeyRef:\n"
    "                  name: autobot-flow-tokens\n"
    "                  key: service-token"
)
FILES = ("Dockerfile", ".dockerignore", "deploy/compose.yaml", "deploy/kubernetes.yaml")


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    return load_script("check_deploy_files")


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    for name in FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, target)
    return tmp_path


def edit(root: Path, name: str, change: Callable[[str], str]) -> None:
    path = root / name
    path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")


def test_repository_files_pass(checker: ModuleType) -> None:
    assert checker.check(ROOT) == []
    assert checker.main(["--root", str(ROOT)]) == 0


def test_script_runs_from_the_command_line() -> None:
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_deploy_files.py"), "--root", str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0 and done.stdout == ""


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.replace("USER 10001", "USER root"), "non-root"),
        (lambda t: t.replace("USER 10001", "USER 0"), "non-root"),
        (lambda t: t + "\nENV API_TOKEN=abc\n", "secret-like"),
        (lambda t: t + "\nARG DB_PASSWORD\n", "secret-like"),
        (lambda t: t + "\nENV A=1 SERVICE_SECRET=x\n", "secret-like"),
        (lambda t: t + "\nENV PRIVATE_KEY x\n", "secret-like"),
        (lambda t: t.replace("python:3.12-slim", "python:latest"), "latest"),
        (lambda t: t.replace("STOPSIGNAL SIGTERM\n", ""), "STOPSIGNAL"),
        (lambda t: t.replace('VOLUME ["/data"]\n', ""), "VOLUME"),
        (lambda t: t.replace('["python", "-m"', '["curl", "-m"'), "HEALTHCHECK"),
        (lambda t: t + "\nRUN apt-get install -y curl\n", "curl"),
        (lambda t: t + "\nCOPY .env /app/.env\n", "env file"),
        (lambda t: t + "\nCOPY .autobot-flow /x\n", "state"),
        (lambda t: t.replace("USER 10001\n", ""), "non-root"),
    ],
)
def test_dockerfile_rules_fail_when_broken(
    checker: ModuleType, copy: Path, change: Callable[[str], str], message: str
) -> None:
    edit(copy, "Dockerfile", change)
    errors = checker.check(copy)
    assert errors and any(message in line for line in errors), errors
    assert checker.main(["--root", str(copy)]) == 1


def test_dockerignore_rules(checker: ModuleType, copy: Path) -> None:
    edit(copy, ".dockerignore", lambda t: t.replace(".autobot-flow\n", "").replace(".git\n", ""))
    errors = checker.check(copy)
    assert any(".autobot-flow" in line for line in errors) and any(
        ".git" in line for line in errors
    )


def test_dockerignore_does_not_hide_the_build_inputs() -> None:
    names = {line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()}
    assert not names & {"src", "pyproject.toml", "README.md", "LICENSE"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.replace("replicas: 1", "replicas: 2"), "replicas"),
        (lambda t: t.replace("type: Recreate", "type: RollingUpdate"), "Recreate"),
        (lambda t: t.replace("runAsNonRoot: true", "runAsNonRoot: false"), "runAsNonRoot"),
        (lambda t: t.replace("allowPrivilegeEscalation: false", "x: 1"), "allowPrivilege"),
        (lambda t: t.replace("readOnlyRootFilesystem: true", "x: 1"), "readOnlyRoot"),
        (
            lambda t: t.replace(
                "terminationGracePeriodSeconds: 40", "terminationGracePeriodSeconds: 5"
            ),
            "terminationGrace",
        ),
        (lambda t: t.replace("autobot-flow:REPLACE_ME", "autobot-flow:latest"), "REPLACE_ME"),
        (lambda t: t.replace("path: /healthz", "path: /"), "livenessProbe"),
        (lambda t: t.replace("path: /readyz", "path: /"), "readinessProbe"),
        (lambda t: t.replace("Not tested on a live cluster", "Production ready"), "header"),
        (
            lambda t: t.replace("kind: PersistentVolumeClaim", "kind: ConfigMap"),
            "PersistentVolumeClaim",
        ),
        (
            lambda t: t.replace(
                SECRET_REF,
                "value: abc",
            ),
            "secretKeyRef",
        ),
        (lambda t: t.replace("kind: Deployment", "kind: Job"), "Deployment"),
    ],
)
def test_kubernetes_rules_fail_when_broken(
    checker: ModuleType, copy: Path, change: Callable[[str], str], message: str
) -> None:
    edit(copy, "deploy/kubernetes.yaml", change)
    errors = checker.check(copy)
    assert any(message in line for line in errors), errors


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.replace("    read_only: true\n", ""), "read_only"),
        (lambda t: t.replace("    restart: unless-stopped\n", ""), "restart"),
        (
            lambda t: t.replace(
                "AUTOBOT_FLOW_SERVICE_TOKEN:\n", "AUTOBOT_FLOW_SERVICE_TOKEN: abc\n"
            ),
            "inline secret",
        ),
        (lambda t: t.replace("- autobot-data:/data", "- ./data:/data"), "named volume"),
        (
            lambda t: (
                t + "  second:\n    image: x\n"
                if False
                else t.replace("services:\n", "services:\n  other:\n    image: x\n")
            ),
            "exactly one",
        ),
    ],
)
def test_compose_rules_fail_when_broken(
    checker: ModuleType, copy: Path, change: Callable[[str], str], message: str
) -> None:
    edit(copy, "deploy/compose.yaml", change)
    assert any(message in line for line in checker.check(copy))


def test_compose_environment_list_form_is_checked(checker: ModuleType, copy: Path) -> None:
    def to_list(text: str) -> str:
        return text.replace(
            "      AUTOBOT_FLOW_SERVICE_TOKEN:\n      AUTOBOT_FLOW_OPERATOR_TOKEN:\n",
            "      - AUTOBOT_FLOW_SERVICE_TOKEN\n      - AUTOBOT_FLOW_OPERATOR_TOKEN=abc\n",
        )

    edit(copy, "deploy/compose.yaml", to_list)
    errors = checker.check(copy)
    assert len(errors) == 1 and "OPERATOR_TOKEN" in errors[0]


def test_missing_and_unparseable_files_are_reported(checker: ModuleType, copy: Path) -> None:
    (copy / ".dockerignore").unlink()
    (copy / "deploy" / "compose.yaml").write_text("a: [", encoding="utf-8")
    (copy / "deploy" / "kubernetes.yaml").write_text("- just\n- a list\n", encoding="utf-8")
    errors = checker.check(copy)
    assert any(".dockerignore: the file is missing" in e for e in errors)
    assert any("compose.yaml: can't be checked" in e for e in errors)
    assert any("kubernetes.yaml" in e for e in errors)


def test_no_home_paths_or_hostnames_in_deploy_files() -> None:
    allowed = {"example.com", "localhost", "127.0.0.1", "0.0.0.0"}
    for name in FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "/Users/" not in text and "/home/" not in text, name
        for host in re.findall(r"https?://([A-Za-z0-9.-]+)", text):
            assert host in allowed, (name, host)


def test_deploy_files_mention_no_secret_values() -> None:
    for name in FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not re.search(
            r"(?i)(token|secret|password)\w*\s*[:=]\s*['\"]?[A-Za-z0-9]{12,}", text
        )
