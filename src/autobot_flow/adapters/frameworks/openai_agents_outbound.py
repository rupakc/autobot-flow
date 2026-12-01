"""Give an OpenAI Agents SDK agent chosen autobot-flow tools.

Each tool is a ``FunctionTool`` whose handler parses the JSON arguments and forwards the name and
the arguments to the governed toolbox. The SDK's context object is ignored, and its own approval
option is never used: autobot-flow's rules are the only authority.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from autobot_flow.adapters.frameworks._lazy import require
from autobot_flow.adapters.frameworks.protocols import GovernedTools

__all__ = ["function_tools"]


def _handler(toolbox: GovernedTools, name: str) -> Any:
    async def handler(context: object, arguments_json: str) -> str:
        try:
            arguments = json.loads(arguments_json)
        except (TypeError, ValueError):
            return "Error: the arguments must be a JSON object."
        if not isinstance(arguments, dict):
            return "Error: the arguments must be a JSON object."
        return await toolbox.call(name, arguments)

    return handler


def function_tools(toolbox: GovernedTools) -> list[Any]:
    """One SDK ``FunctionTool`` for each tool the toolbox exposes."""
    function_tool = require("openai-agents").FunctionTool
    return [
        function_tool(
            name=spec.name,
            description=spec.description,
            params_json_schema=copy.deepcopy(spec.schema),
            on_invoke_tool=_handler(toolbox, spec.name),
            strict_json_schema=False,
        )
        for spec in toolbox.specs()
    ]
