"""Use a LangChain tool as an autobot-flow tool.

The foreign tool is trusted code that may do anything inside its one call; autobot-flow governs
the call itself (rules, approval, recording, simulation), not what happens inside it. Nothing about
the object (metadata, tags, read-only hints) can lower the effect or the risk, and a foreign
exception is never a ``ToolError``, because the tool can't promise that it changed nothing.
"""

from __future__ import annotations

from typing import Any, cast

from pydantic import JsonValue

from autobot_flow.actions.schema_tool import SchemaTool, schema_tool
from autobot_flow.adapters.frameworks._lazy import require
from autobot_flow.spec.flow import Effect, Risk
from autobot_flow.spec.values import FlowError, Problem

__all__ = ["from_langchain_tool"]


def _error(name: str, message: str) -> FlowError:
    return FlowError((Problem("E_TOOL", f"tools.{name}", message),))


def _args_schema(foreign: Any, name: str) -> dict[str, JsonValue]:
    declared = getattr(foreign, "args_schema", None)
    if isinstance(declared, dict):
        return cast("dict[str, JsonValue]", declared)
    make = getattr(declared, "model_json_schema", None)
    if callable(make):
        try:
            found = make()
        except Exception:
            raise _error(name, "the tool's argument schema couldn't be read") from None
        if isinstance(found, dict):
            return cast("dict[str, JsonValue]", found)
    raise _error(name, "the tool has no argument schema (args_schema) autobot-flow can read")


def from_langchain_tool(
    foreign: object,
    *,
    name: str | None = None,
    effect: Effect = "change",
    risk: Risk = "high",
    prefix: str = "",
) -> SchemaTool:
    """Wrap a LangChain ``BaseTool``. By default it is a high-risk change."""
    base = require("langchain", "tools").BaseTool
    label = name or str(getattr(foreign, "name", "tool"))
    if not isinstance(foreign, base):
        raise _error(label, "expected a LangChain tool (BaseTool)")
    if effect == "change" and (
        getattr(foreign, "handle_tool_error", False)
        or getattr(foreign, "handle_validation_error", False)
    ):
        raise _error(
            label,
            "this tool turns errors into ordinary text (handle_tool_error or "
            "handle_validation_error), which would hide an unknown result of a change; "
            "turn that off, or wrap it with effect='read'",
        )
    tool: Any = foreign
    description = getattr(tool, "description", "")

    async def invoke(**arguments: JsonValue) -> object:
        value = await tool.ainvoke(arguments)
        return getattr(value, "content", value)

    return schema_tool(
        name=prefix + (name or str(tool.name)),
        description=description if isinstance(description, str) else label,
        schema=_args_schema(tool, label),
        function=invoke,
        effect=effect,
        risk=risk,
    )
