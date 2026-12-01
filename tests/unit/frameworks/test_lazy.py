"""The optional-extra check and lazy import helper."""

from __future__ import annotations

import sys
import types

import pytest

from autobot_flow.adapters.frameworks import _lazy
from autobot_flow.adapters.frameworks._lazy import FrameworkMissing, available_frameworks, require


def test_missing_extra_names_the_install_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: None)
    with pytest.raises(FrameworkMissing) as caught:
        require("langchain")
    assert "pip install 'autobot-flow[langchain]'" in str(caught.value)
    assert isinstance(caught.value, ImportError)


def test_installed_extra_returns_the_module(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = types.ModuleType("langchain_core")
    monkeypatch.setitem(sys.modules, "langchain_core", fake)
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: "1.0.0")
    assert require("langchain") is fake


def test_submodule_is_imported_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    sub = types.ModuleType("langchain_core.tools")
    monkeypatch.setitem(sys.modules, "langchain_core", types.ModuleType("langchain_core"))
    monkeypatch.setitem(sys.modules, "langchain_core.tools", sub)
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: "1.0.0")
    assert require("langchain", "tools") is sub


def test_a_module_with_the_same_name_but_no_distribution_is_never_imported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An unrelated project module called "agents" must not be mistaken for the SDK.
    monkeypatch.setitem(sys.modules, "agents", types.ModuleType("agents"))
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: None)
    with pytest.raises(FrameworkMissing):
        require("openai-agents")


def test_unknown_extra_is_a_programming_error() -> None:
    with pytest.raises(KeyError):
        require("nope")


def test_available_frameworks_reports_without_importing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _lazy, "_distribution_version", lambda d: "1.0" if d == "langchain-core" else None
    )
    status = {s.extra: s for s in available_frameworks()}
    assert status["langchain"].ready is True
    assert status["openai-agents"].ready is False
    assert "autobot-flow[openai-agents]" in status["openai-agents"].hint


def test_distribution_version_reads_package_metadata() -> None:
    assert _lazy._distribution_version("pydantic")
    assert _lazy._distribution_version("not-a-real-distribution-name-xyz") is None
