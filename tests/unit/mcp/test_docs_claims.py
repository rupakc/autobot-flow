"""Docs say only what was tested."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_wiki_mcp_page_exists_and_states_what_was_tested():
    text = (ROOT / "docs/wiki/MCP.md").read_text(encoding="utf-8")
    assert "autobot-flow[mcp]" in text
    assert "Not tested with any third-party server" in text
    for word in ("mcp pin", "env_from", "autobot.mcp.lock.json", "mcp.*"):
        assert word in text


def test_no_doc_still_says_mcp_is_unavailable():
    for path in [*(ROOT / "docs/wiki").glob("*.md"), ROOT / "README.md"]:
        text = path.read_text(encoding="utf-8")
        assert "Not available yet:** MCP" not in text, path
        assert "doesn't have MCP" not in text, path
