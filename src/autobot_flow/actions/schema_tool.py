"""Tools whose arguments are described by a JSON Schema and run by one async function.

This is how a foreign tool (from another framework, or later an MCP server) sits behind the same
gate as a Python ``@tool``. Nothing here imports a framework. Effect and risk come only from the
caller: nothing about the wrapped object can lower them. The wrapped call lives entirely inside
``function``, which simulation replaces with a fake, so it can't run in a simulation.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import cast

from pydantic import BaseModel, JsonValue

from autobot_flow.actions.tools import Tool
from autobot_flow.spec.flow import Effect, Risk
from autobot_flow.spec.schemas import MAX_SCHEMA_BYTES, check_schema
from autobot_flow.spec.values import FlowError, Problem

__all__ = ["MAX_SCHEMA_BYTES", "ForeignCall", "SchemaTool", "schema_tool"]

ForeignCall = Callable[..., Awaitable[object]]
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")


class _NoModel(BaseModel):
    """Placeholder: these tools are checked with their own JSON Schema."""


def _error(name: str, message: str) -> FlowError:
    return FlowError((Problem("E_TOOL", f"tools.{name}", message),))


@dataclass(frozen=True)
class SchemaTool(Tool):
    """A tool defined by JSON Schema. ``schema`` returns a copy, so callers can't change it."""

    @property
    def schema(self) -> dict[str, JsonValue]:
        assert self.json_schema is not None
        return copy.deepcopy(self.json_schema)


def schema_tool(
    *,
    name: str,
    description: str,
    schema: Mapping[str, JsonValue],
    function: ForeignCall,
    effect: Effect = "change",
    risk: Risk = "high",
) -> SchemaTool:
    """Make a tool from a JSON Schema. By default it is a high-risk change."""
    if not _NAME.fullmatch(name):
        raise _error(
            name, "a tool name starts with a letter and has at most 64 letters, digits, _ or -"
        )
    try:
        copied = cast("dict[str, JsonValue]", json.loads(json.dumps(schema)))
    except (TypeError, ValueError):
        raise _error(name, "the schema isn't valid JSON") from None
    if len(json.dumps(copied).encode()) > MAX_SCHEMA_BYTES:
        raise _error(name, f"the schema is larger than {MAX_SCHEMA_BYTES} bytes")
    if copied.get("type") != "object":
        raise _error(name, "the schema's top level must be an object")
    problems = check_schema(copied)
    if problems:
        raise _error(name, f"the schema can't be used: {problems[0].message}")
    copied["additionalProperties"] = False
    return SchemaTool(name, description, effect, risk, _NoModel, function, copied, "schema")
