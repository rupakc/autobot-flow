"""Fixtures for document-search tests: a made-up handbook under ``tmp_path``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from autobot_flow.spec.knowledge import KnowledgeSource

REFUNDS = (
    "# Refunds\n\nCustomers may request a refund within 30 days of purchase.\n\n"
    "## Late requests\n\nAfter 30 days a refund needs manager approval.\n"
)
SHIPPING = "# Shipping\n\nStandard shipping takes 5 business days.\n"

MakeSource = Callable[..., KnowledgeSource]


@pytest.fixture
def docs(tmp_path: Path) -> tuple[Path, MakeSource]:
    kb = tmp_path / "kb"
    (kb / "sub").mkdir(parents=True)
    (kb / ".hidden").mkdir()
    (kb / "refunds.md").write_text(REFUNDS, encoding="utf-8")
    (kb / "shipping.md").write_text(SHIPPING, encoding="utf-8")
    (kb / "sub" / "notes.txt").write_text("Gift cards never expire.\n", encoding="utf-8")
    (kb / ".hidden" / "secret.md").write_text("# Secret\n\nacme-internal\n", encoding="utf-8")
    (kb / "page.html").write_text("<h1>Returns</h1><p>Send items back.</p>", encoding="utf-8")
    (kb / "data.bin").write_bytes(b"\x00\x01")

    def make(**kw: Any) -> KnowledgeSource:
        return KnowledgeSource.model_validate({"name": "handbook", "path": "kb", **kw})

    return tmp_path, make
