"""Importing autobot-flow never loads, or needs, an agent framework."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BLOCKED = ["langchain_core", "langchain", "langgraph", "agents", "openai", "crewai", "llama_index"]

_WALK = (
    "import importlib, pkgutil, sys\n"
    "{pre}"
    "import autobot_flow\n"
    "for m in pkgutil.walk_packages(autobot_flow.__path__, 'autobot_flow.'):\n"
    "    if not m.name.endswith('__main__'):\n"
    "        importlib.import_module(m.name)\n"
)


def test_base_import_of_every_module_loads_no_framework() -> None:
    code = _WALK.format(pre="") + (
        f"bad = [k for k in sys.modules if k.split('.')[0] in {BLOCKED!r}]\nassert not bad, bad\n"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_every_module_imports_when_the_frameworks_are_blocked() -> None:
    pre = f"for name in {BLOCKED!r}: sys.modules[name] = None\n"
    code = _WALK.format(pre=pre)
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_base_dependencies_are_unchanged_and_extras_are_bounded() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = {
        d.split(">")[0].split("<")[0].split("=")[0].strip().lower() for d in project["dependencies"]
    }
    assert names == {"pydantic", "pyyaml", "jsonschema"}
    extras = project["optional-dependencies"]
    assert set(extras) == {"mcp", "retrieval-local", "langchain", "openai-agents"}
    assert all("<" in requirement for reqs in extras.values() for requirement in reqs)
