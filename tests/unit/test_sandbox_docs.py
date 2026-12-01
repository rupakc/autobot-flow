"""The sandbox docs and messages say what is true, and never call the base sandbox secure."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from autobot_flow.spec.config import load_config
from autobot_flow.spec.sandbox import SandboxProfile

ROOT = Path(__file__).resolve().parents[2]
WIKI = ROOT / "docs" / "wiki"
PAGE = WIKI / "Sandbox.md"
SRC = ROOT / "src" / "autobot_flow"
LIMITATION = "resource and accident guard"
FORBIDDEN = re.compile(r"\b(secure|secured|safe for untrusted|isolated|isolates)\b", re.I)
SOURCES = [
    *sorted((SRC / "sandbox").glob("*.py")),
    SRC / "spec" / "sandbox.py",
    SRC / "actions" / "command_tools.py",
    SRC / "app" / "sandbox_check.py",
    SRC / "app" / "cli.py",
]


def test_the_page_states_the_limitation_in_the_same_words_as_the_spec() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert f"The default sandbox is a {LIMITATION}, not a security boundary." in page
    for fact in ("macOS", "Windows", "not enforced", "container", "RLIMIT_AS", "Linux"):
        assert fact in page
    assert "does **not** stop a process from reading or writing any file" in page
    assert "containers reduce risk and do not guarantee isolation" in page


def test_the_page_does_not_call_the_standard_library_sandbox_secure_or_isolated() -> None:
    for number, line in enumerate(PAGE.read_text(encoding="utf-8").splitlines(), start=1):
        assert not FORBIDDEN.search(line), (number, line)


def _strings(path: Path) -> list[str]:
    return [
        node.value
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_messages_and_docstrings_pass_the_same_word_check(path: Path) -> None:
    for text in _strings(path):
        assert not FORBIDDEN.search(text) or "not a security boundary" in text, (path.name, text)


def test_the_documented_profile_settings_match_the_model_fields() -> None:
    text = PAGE.read_text(encoding="utf-8").split("### Profile settings", 1)[1].split("\n## ", 1)[0]
    documented = set(re.findall(r"^\| `(\w+)` \|", text, re.MULTILINE))
    assert documented == set(SandboxProfile.model_fields)


def test_the_documented_defaults_match_the_model() -> None:
    standard = SandboxProfile()
    page = PAGE.read_text(encoding="utf-8")
    assert f"| `timeout_seconds` | {standard.timeout_seconds} |" in page
    assert f"| `memory_mb` | {standard.memory_mb} |" in page
    assert f"| `on_unenforced` | `{standard.on_unenforced}` |" in page


def test_the_config_example_in_the_page_loads(tmp_path: Path) -> None:
    block = re.search(r"```yaml\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
    assert block
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "autobot.yaml").write_text("goal: Example\n" + block.group(1), encoding="utf-8")
    config = load_config(folder / "autobot.yaml")
    assert config.sandbox.tools == {"run_python": "untrusted-code"}
    assert config.sandbox.profile("untrusted-code").network == "block"


def test_the_python_example_declares_working_tools() -> None:
    block = re.search(r"```python\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
    assert block
    namespace: dict[str, object] = {}
    exec(compile(block.group(1), "Sandbox.md", "exec"), namespace)
    assert {"run_tests", "run_python"} <= set(namespace)


def test_the_page_does_not_claim_more_than_was_tested() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert "Podman was not tested" in page and "not on Windows" in page
