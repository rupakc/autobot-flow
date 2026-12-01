"""Fixtures for the framework adapter tests. No real framework is ever imported here."""

from __future__ import annotations

import asyncio
import inspect
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))  # for fw_helpers and fw_conformance

from autobot_flow.adapters.frameworks import _lazy
from autobot_flow.store.runs import RunStore


@pytest.fixture
def store(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path / "r.db")


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
    """Run ``async def`` tests in this folder with ``asyncio.run`` (no plugin is installed)."""
    if not inspect.iscoroutinefunction(pyfuncitem.obj):
        return None
    arguments = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
    asyncio.run(pyfuncitem.obj(**arguments))
    return True


# --- a fake LangChain, injected into sys.modules so no real library is needed -------------------


@dataclass
class FakeReply:
    content: Any
    tool_calls: Any = ()
    usage_metadata: Any = None
    response_metadata: dict[str, Any] = field(default_factory=dict)
    invalid_tool_calls: Any = ()


class _BaseChatModel:
    """Stands in for ``langchain_core.language_models.BaseChatModel``."""


class _BaseTool:
    """Stands in for ``langchain_core.tools.BaseTool``."""

    name = ""
    description = ""
    args_schema: Any = None
    handle_tool_error: Any = False
    handle_validation_error: Any = False

    def __init__(self) -> None:
        self.received: list[Any] = []
        self.result: Any = None

    async def ainvoke(self, input: Any) -> Any:
        self.received.append(input)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _StructuredTool:
    """Records the keyword arguments given to ``from_function``."""

    def __init__(self, kw: dict[str, Any]) -> None:
        self.kw = kw

    @classmethod
    def from_function(cls, **kw: Any) -> _StructuredTool:
        return cls(kw)


class FakeChat(_BaseChatModel):
    def __init__(
        self, replies: list[Any], model_name: str | None = None, delay: float = 0.0
    ) -> None:
        self.replies = list(replies)
        self.received: list[Any] = []
        self.delay = delay
        if model_name is not None:
            self.model_name = model_name

    async def ainvoke(self, messages: Any) -> Any:
        self.received.append(list(messages))
        if self.delay:
            await asyncio.sleep(self.delay)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def make_tool(
    name: str,
    description: str,
    args_schema: Any,
    *,
    result: Any = "ok",
    extra: dict[str, Any] | None = None,
) -> _BaseTool:
    tool = _BaseTool()
    tool.name = name
    tool.description = description
    tool.args_schema = args_schema
    tool.result = result
    for key, value in (extra or {}).items():
        setattr(tool, key, value)
    return tool


@pytest.fixture
def fake_langchain(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    core = types.ModuleType("langchain_core")
    models = types.ModuleType("langchain_core.language_models")
    tools = types.ModuleType("langchain_core.tools")
    models.BaseChatModel = _BaseChatModel  # type: ignore[attr-defined]
    tools.BaseTool = _BaseTool  # type: ignore[attr-defined]
    tools.StructuredTool = _StructuredTool  # type: ignore[attr-defined]
    for name, module in (
        ("langchain_core", core),
        ("langchain_core.language_models", models),
        ("langchain_core.tools", tools),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: "0.0-test")
    return types.SimpleNamespace(
        FakeChat=FakeChat,
        FakeReply=FakeReply,
        BaseTool=_BaseTool,
        StructuredTool=_StructuredTool,
        make_tool=make_tool,
    )


@dataclass
class _FunctionTool:
    name: str
    description: str
    params_json_schema: dict[str, Any]
    on_invoke_tool: Any
    strict_json_schema: bool = True


@pytest.fixture
def fake_agents(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    module = types.ModuleType("agents")
    module.FunctionTool = _FunctionTool  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "agents", module)
    monkeypatch.setattr(_lazy, "_distribution_version", lambda dist: "0.0-test")
    return types.SimpleNamespace(FunctionTool=_FunctionTool)
