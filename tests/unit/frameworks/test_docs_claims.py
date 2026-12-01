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
    assert "autobot-flow[langchain]" in text
    assert "LangChainModel" in text and "from_langchain_tool" in text
    assert "contract-tested with fakes" in text
    assert "FrameworkMissing" in text


def test_every_python_block_parses() -> None:
    blocks = re.findall(r"```python\n(.*?)```", _text(), flags=re.S)
    assert blocks
    for block in blocks:
        ast.parse(block)


def test_the_page_never_claims_a_framework_was_live_tested() -> None:
    assert not re.search(r"(?<!not )live-tested", _text().lower())


def test_the_page_does_not_claim_unbuilt_integrations() -> None:
    text = _text()
    for word in ("LangGraph", "OpenAI Agents", "GovernedToolbox"):
        assert word not in text
