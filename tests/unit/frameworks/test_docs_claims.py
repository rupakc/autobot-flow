"""The framework docs say only what was built and tested."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PAGE = ROOT / "docs/wiki/Frameworks.md"


def _text() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_page_states_install_and_support_level() -> None:
    text = _text()
    for extra in ("autobot-flow[langchain]", "autobot-flow[openai-agents]"):
        assert extra in text
    for word in ("LangChainModel", "from_langchain_tool", "langchain_tools", "function_tools"):
        assert word in text
    assert "contract-tested with fakes" in text
    assert "FrameworkMissing" in text
    assert "workflow.toolbox(" in text and "GovernedToolbox.simulated" in text


def test_page_states_what_is_not_controlled() -> None:
    text = _text()
    assert "Only calls that go through the toolbox are checked" in text
    assert "what a foreign tool does inside its call isn't controlled" in text.lower()
    assert "not a sandbox" in text


def test_each_framework_has_a_tested_version_and_date() -> None:
    text = _text()
    for library in ("langchain-core", "openai-agents"):
        assert re.search(rf"`{library}` \d+\.\d+\.\d+ on \d{{4}}-\d{{2}}-\d{{2}}", text), library


def test_every_python_block_parses() -> None:
    blocks = re.findall(r"```python\n(.*?)```", _text(), flags=re.S)
    assert len(blocks) >= 5
    for block in blocks:
        ast.parse(block)


def test_the_page_never_claims_a_framework_was_live_tested() -> None:
    assert not re.search(r"(?<!not )live-tested", _text().lower())


def test_internal_links_resolve() -> None:
    for target in re.findall(r"\]\(([A-Za-z0-9_-]+)\)", _text()):
        assert (ROOT / "docs/wiki" / f"{target}.md").is_file(), target
