"""Package-level checks: version, typing marker, dependencies and layout."""

from __future__ import annotations

import importlib
import re
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import autobot_flow

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
SUBPACKAGES = [
    "spec",
    "evals",
    "kernel",
    "authority",
    "store",
    "effects",
    "actions",
    "app",
    "retrieval",
    "sandbox",
    "service",
    "testing",
]


def base_dependency_names() -> set[str]:
    names = set()
    for requirement in PYPROJECT["project"]["dependencies"]:
        match = re.match(r"[A-Za-z0-9_.-]+", requirement)
        assert match is not None
        names.add(match.group(0).lower())
    return names


def test_base_dependencies_are_exact() -> None:
    assert base_dependency_names() == {"pydantic", "pyyaml", "jsonschema"}
    assert sorted(PYPROJECT["project"]["dependencies"]) == [
        "PyYAML>=6,<7",
        "jsonschema>=4.21,<5",
        "pydantic>=2.7,<3",
    ]


def test_test_tools_are_only_in_the_dev_group() -> None:
    dev = " ".join(PYPROJECT["dependency-groups"]["dev"]).lower()
    for tool in ("pytest", "mypy", "ruff", "import-linter"):
        assert tool in dev
    assert set(PYPROJECT["project"].get("optional-dependencies", {})) == {
        "mcp",
        "retrieval-local",
        "langchain",
        "openai-agents",
    }


def test_mcp_is_only_an_optional_extra() -> None:
    assert PYPROJECT["project"]["optional-dependencies"]["mcp"] == ["mcp>=2.3,<3"]
    assert "mcp" not in base_dependency_names()


def test_retrieval_local_is_only_an_optional_extra() -> None:
    assert PYPROJECT["project"]["optional-dependencies"]["retrieval-local"] == ["fastembed>=0.3,<1"]
    assert "fastembed" not in base_dependency_names()


def test_version_matches_metadata() -> None:
    assert autobot_flow.__version__ == "0.9.0"
    assert metadata.version("autobot-flow") == autobot_flow.__version__


def test_typing_marker_ships_with_the_package() -> None:
    assert (Path(autobot_flow.__file__).parent / "py.typed").is_file()


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackage_imports(name: str) -> None:
    module = importlib.import_module(f"autobot_flow.{name}")
    assert module.__name__ == f"autobot_flow.{name}"


def test_cli_entry_point() -> None:
    assert PYPROJECT["project"]["scripts"] == {"autobot-flow": "autobot_flow.app.cli:main"}


def test_import_contracts_cover_the_decided_rules() -> None:
    contracts = {c["name"]: c for c in PYPROJECT["tool"]["importlinter"]["contracts"]}
    assert set(contracts) == {
        "spec imports nothing else from the project",
        "kernel imports only spec",
        "authority imports only spec",
        "sandbox imports only spec",
        "testing never imports actions",
        "retrieval imports only spec",
        "evals imports only spec",
        "service is only imported by the command line",
        "adapters import no other project layer except spec",
    }
    assert all(c["type"] == "forbidden" for c in contracts.values())
    assert not any(c.get("allow_indirect_imports") for c in contracts.values())
