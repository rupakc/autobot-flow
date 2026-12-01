"""Check the container and example deployment files for unsafe or untrue content.

Usage: python scripts/check_deploy_files.py [--root PATH]. Prints ``ERROR path: message`` lines and
exits 1 if any rule fails. The files are examples; this only checks syntax and policy.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import yaml

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD", re.IGNORECASE)
IGNORED = (".git", ".autobot-flow", ".env*", "tests", "docs", "dist", ".venv")
DRAIN_SECONDS = 30
Errors = list[str]


def _instructions(text: str) -> list[tuple[str, str]]:
    """Dockerfile instructions as (KEYWORD, rest), joining continued lines, without comments."""
    joined: list[str] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not pending and (not line or line.startswith("#")):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        joined.append(pending + line)
        pending = ""
    if pending:
        joined.append(pending)
    result = []
    for line in joined:
        keyword, _, rest = line.partition(" ")
        result.append((keyword.upper(), rest.strip()))
    return result


def _names(keyword: str, rest: str) -> Iterable[str]:
    """Variable names set by an ENV or ARG instruction."""
    if keyword == "ARG":
        return [rest.split("=", 1)[0].strip()]
    if "=" in rest.split(" ", 1)[0]:
        return [part.split("=", 1)[0] for part in re.findall(r"\S+=\S*", rest)]
    return [rest.split(" ", 1)[0]]


def check_dockerfile(text: str) -> Errors:
    errors: Errors = []
    steps = _instructions(text)
    users = [rest for keyword, rest in steps if keyword == "USER"]
    if not users or not re.fullmatch(r"[1-9][0-9]*(:[0-9]+)?", users[-1]):
        errors.append("the image must end as a numeric non-root USER")
    if not any(keyword == "VOLUME" and "/data" in rest for keyword, rest in steps):
        errors.append("declare VOLUME /data for the state")
    health = [rest for keyword, rest in steps if keyword == "HEALTHCHECK"]
    if not health or "python" not in health[-1]:
        errors.append("HEALTHCHECK must use python (no curl or wget)")
    if not any(keyword == "STOPSIGNAL" and rest == "SIGTERM" for keyword, rest in steps):
        errors.append("set STOPSIGNAL SIGTERM")
    for keyword, rest in steps:
        if re.search(r"\b(curl|wget)\b", rest):
            errors.append(f"{keyword} uses curl or wget; the image must not need them")
        if re.search(r":latest\b", rest):
            errors.append(f"{keyword} uses a :latest tag; pin a version")
        if keyword in ("ENV", "ARG"):
            for name in _names(keyword, rest):
                if SECRET_NAME.search(name):
                    errors.append(f"{keyword} {name} looks like a secret-like value in the image")
        if keyword in ("COPY", "ADD") and re.search(
            r"(^|[\s/])(\.env\S*|\.git|\.autobot-flow)", rest
        ):
            errors.append(f"{keyword} copies state, git data or an env file: {rest.split()[0]}")
    return errors


def check_dockerignore(text: str) -> Errors:
    lines = {line.strip().rstrip("/") for line in text.splitlines()}
    return [f"list {name} in .dockerignore" for name in IGNORED if name not in lines]


def _load(text: str) -> list[Any]:
    return [doc for doc in yaml.safe_load_all(text) if doc is not None]


def _secret_env(environment: Any) -> Iterable[tuple[str, Any]]:
    if isinstance(environment, dict):
        return [(str(k), v) for k, v in environment.items() if SECRET_NAME.search(str(k))]
    entries = [str(e).partition("=") for e in (environment or [])]
    return [
        (name, value if sep else None) for name, sep, value in entries if SECRET_NAME.search(name)
    ]


def check_compose(text: str) -> Errors:
    errors: Errors = []
    docs = _load(text)
    document = docs[0] if docs else {}
    services = document.get("services") if isinstance(document, dict) else None
    if not isinstance(services, dict) or len(services) != 1:
        return ["compose.yaml must define exactly one service"]
    service = next(iter(services.values()))
    if service.get("read_only") is not True:
        errors.append("set read_only: true")
    if not service.get("restart"):
        errors.append("set a restart policy")
    for name, value in _secret_env(service.get("environment")):
        if value not in (None, ""):
            errors.append(f"environment {name} has an inline secret value; pass it through")
    named = set(document.get("volumes") or {})
    mounts = [str(v) for v in service.get("volumes", [])]
    if not any(m.endswith(":/data") and m.split(":")[0] in named for m in mounts):
        errors.append("mount a named volume on /data")
    return errors


def _kind(docs: Sequence[Any], kind: str) -> list[dict[str, Any]]:
    return [d for d in docs if isinstance(d, dict) and d.get("kind") == kind]


def check_kubernetes(text: str) -> Errors:
    errors: Errors = []
    if "not tested on a live cluster" not in text.lower():
        errors.append('the header must say "Example. Not tested on a live cluster."')
    docs = _load(text)
    if not _kind(docs, "PersistentVolumeClaim"):
        errors.append("include a PersistentVolumeClaim")
    deployments = _kind(docs, "Deployment")
    if len(deployments) != 1:
        return [*errors, "include exactly one Deployment"]
    spec = deployments[0].get("spec", {})
    if spec.get("replicas") != 1:
        errors.append("replicas must be 1")
    if spec.get("strategy", {}).get("type") != "Recreate":
        errors.append("strategy.type must be Recreate")
    pod = spec.get("template", {}).get("spec", {})
    if pod.get("securityContext", {}).get("runAsNonRoot") is not True:
        errors.append("set runAsNonRoot: true")
    if int(pod.get("terminationGracePeriodSeconds", 0)) < DRAIN_SECONDS + 10:
        errors.append(f"terminationGracePeriodSeconds must be at least {DRAIN_SECONDS + 10}")
    containers = pod.get("containers") or [{}]
    container = containers[0]
    context = container.get("securityContext", {})
    if context.get("allowPrivilegeEscalation") is not False:
        errors.append("set allowPrivilegeEscalation: false")
    if context.get("readOnlyRootFilesystem") is not True:
        errors.append("set readOnlyRootFilesystem: true")
    if container.get("image") != "autobot-flow:REPLACE_ME":
        errors.append("write the image as autobot-flow:REPLACE_ME")
    for entry in container.get("env", []):
        if SECRET_NAME.search(str(entry.get("name", ""))) and not (
            "value" not in entry and entry.get("valueFrom", {}).get("secretKeyRef")
        ):
            errors.append(f"env {entry.get('name')} must come from a secretKeyRef, not a value")
    for probe, path in (("livenessProbe", "/healthz"), ("readinessProbe", "/readyz")):
        if container.get(probe, {}).get("httpGet", {}).get("path") != path:
            errors.append(f"{probe} must check {path}")
    return errors


def check(root: Path) -> Errors:
    """Return ``path: message`` lines for every problem under ``root``."""
    checks = {
        "Dockerfile": check_dockerfile,
        ".dockerignore": check_dockerignore,
        "deploy/compose.yaml": check_compose,
        "deploy/kubernetes.yaml": check_kubernetes,
    }
    errors: Errors = []
    for name, rule in checks.items():
        path = root / name
        if not path.is_file():
            errors.append(f"{name}: the file is missing")
            continue
        try:
            problems = rule(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, AttributeError, TypeError, ValueError) as exc:
            problems = [f"can't be checked ({type(exc).__name__})"]
        errors += [f"{name}: {problem}" for problem in problems]
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    errors = check(parser.parse_args(argv).root)
    for line in errors:
        print(f"ERROR {line}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
