"""autobot-flow: describe a workflow in plain text, and AI agents plan it and run it."""

from typing import TYPE_CHECKING, Any

__version__ = "0.9.0"

if TYPE_CHECKING:
    from autobot_flow.actions.tools import ToolError, tool
    from autobot_flow.app.workflow import Workflow
    from autobot_flow.spec.values import FlowError

__all__ = ["FlowError", "ToolError", "Workflow", "__version__", "tool"]

_EXPORTS = {
    "FlowError": "autobot_flow.spec.values",
    "ToolError": "autobot_flow.actions.tools",
    "Workflow": "autobot_flow.app.workflow",
    "tool": "autobot_flow.actions.tools",
}


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module 'autobot_flow' has no attribute {name!r}")
    from importlib import import_module

    return getattr(import_module(_EXPORTS[name]), name)
