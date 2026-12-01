"""Give a LangChain or LangGraph agent chosen autobot-flow tools.

Each tool is a LangChain ``StructuredTool`` with an async handler only, so a synchronous
``invoke`` can't run anything. The handler forwards the name and the arguments to the governed
toolbox and nothing else: no framework context, flag or user can grant anything. The adapter
receives only a ``GovernedTools`` object, never the store, the policy or a raw tool function.
"""

from __future__ import annotations

import copy
from typing import Any

from autobot_flow.adapters.frameworks._lazy import require
from autobot_flow.adapters.frameworks.protocols import GovernedTools

__all__ = ["langchain_tools"]


def _handler(toolbox: GovernedTools, name: str) -> Any:
    async def handler(**arguments: Any) -> str:
        return await toolbox.call(name, arguments)

    return handler


def langchain_tools(toolbox: GovernedTools) -> list[Any]:
    """One LangChain tool for each tool the toolbox exposes."""
    structured = require("langchain", "tools").StructuredTool
    return [
        structured.from_function(
            coroutine=_handler(toolbox, spec.name),
            name=spec.name,
            description=spec.description,
            args_schema=copy.deepcopy(spec.schema),
            infer_schema=False,
        )
        for spec in toolbox.specs()
    ]
