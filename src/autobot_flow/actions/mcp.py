"""The MCP lock file and the checks that use it. This file never imports the ``mcp`` package."""

from __future__ import annotations

import json
import os
import tempfile
import unicodedata
from collections.abc import Callable, Coroutine
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, JsonValue

from autobot_flow.actions.tools import Tool
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import Effect, Risk
from autobot_flow.spec.mcp import McpCatalog, McpServer, McpServerPin, McpToolDef, transport_digest
from autobot_flow.spec.schemas import check_schema
from autobot_flow.spec.values import FlowError, Problem, digest, load_model

__all__ = [
    "LOCK_NAME",
    "McpCaller",
    "build_tools",
    "check_pinned",
    "exposed_digest",
    "load_catalog",
    "save_catalog",
]

LOCK_NAME = "autobot.mcp.lock.json"


def _lock_error(path: str, message: str) -> FlowError:
    return FlowError((Problem("E_MCP_LOCK", path, message),))


def load_catalog(path: Path) -> McpCatalog:
    """Read the lock file; a missing file is an empty catalog."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return McpCatalog()
    except OSError:
        raise _lock_error("", "the lock file can't be read") from None
    try:
        return load_model(McpCatalog, data)
    except FlowError as exc:
        detail = "; ".join(p.message for p in exc.problems)
        raise _lock_error(
            "", f"the lock file is not valid ({detail}); run: autobot-flow mcp pin"
        ) from None


def save_catalog(path: Path, catalog: McpCatalog) -> None:
    """Write the lock file through a temporary file beside it, then replace it."""
    text = json.dumps(catalog.model_dump(mode="json"), sort_keys=True, indent=2) + "\n"
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def check_pinned(config: WorkflowConfig, catalog: McpCatalog) -> None:
    """Raise E_MCP_NOT_PINNED if a configured server is unpinned or its transport changed."""
    problems: list[Problem] = []
    for name, server in config.mcp.items():
        pin = catalog.servers.get(name)
        if pin is None:
            message = f"MCP server '{name}' isn't pinned; run: autobot-flow mcp pin"
        elif pin.transport != transport_digest(server):
            message = f"MCP server '{name}' changed since it was pinned; run: autobot-flow mcp pin"
        else:
            continue
        problems.append(Problem("E_MCP_NOT_PINNED", f"mcp.{name}", message))
    if problems:
        raise FlowError(problems)


def exposed_digest(config: WorkflowConfig, catalog: McpCatalog) -> str:
    """A digest of the pinned tools the config exposes. Facts and timeouts don't affect it."""
    out: dict[str, JsonValue] = {}
    for name, server in sorted(config.mcp.items()):
        pin: McpServerPin | None = catalog.servers.get(name)
        tools = pin.tools if pin is not None else []
        pairs = sorted(
            (tool.name, tool.digest)
            for tool in tools
            if any(fnmatchcase(tool.name, pattern) for pattern in server.expose)
        )
        out[name] = [[tool_name, tool_digest_] for tool_name, tool_digest_ in pairs]
    return digest(out)


class McpCaller(Protocol):
    """Anything that can call a tool on a named MCP server."""

    async def call(self, server: str, tool: str, arguments: dict[str, JsonValue]) -> JsonValue: ...


class _NoModel(BaseModel):
    """Placeholder: MCP tools are checked with their own JSON Schema."""


_DESCRIPTION_LIMIT = 1000


def _clean(text: str) -> str:
    """Drop non-printing and format characters (keeping newline and tab); cut to the limit."""
    kept = "".join(
        ch for ch in text if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )
    return kept[:_DESCRIPTION_LIMIT]


def _facts(server: McpServer, tool_name: str) -> tuple[Effect, Risk]:
    """Defaults are change/high; matching facts can lower them, and the safer value wins."""
    effects: list[Effect] = []
    risks: list[Risk] = []
    for pattern, facts in server.facts.items():
        if fnmatchcase(tool_name, pattern):
            if facts.effect is not None:
                effects.append(facts.effect)
            if facts.risk is not None:
                risks.append(facts.risk)
    effect: Effect = "change" if not effects or "change" in effects else "read"
    risk: Risk = "high" if not risks or "high" in risks else "low"
    return effect, risk


def _forwarder(
    hub: McpCaller, server: str, tool: str
) -> Callable[..., Coroutine[Any, Any, JsonValue]]:
    async def invoke(**arguments: JsonValue) -> JsonValue:
        return await hub.call(server, tool, arguments)

    return invoke


def build_tools(config: WorkflowConfig, catalog: McpCatalog, hub: McpCaller) -> list[Tool]:
    """One tool per pinned tool a server exposes. Server annotations never change anything."""
    tools: list[Tool] = []
    for name in sorted(config.mcp):
        server = config.mcp[name]
        pin = catalog.servers.get(name)
        if pin is None:
            continue
        definitions: list[McpToolDef] = sorted(pin.tools, key=lambda item: item.name)
        for item in definitions:
            if not any(fnmatchcase(item.name, pattern) for pattern in server.expose):
                continue
            if check_schema(item.input_schema):
                continue
            effect, risk = _facts(server, item.name)
            tools.append(
                Tool(
                    f"mcp.{name}.{item.name}",
                    f"[MCP server {name}] " + _clean(item.description),
                    effect,
                    risk,
                    _NoModel,
                    _forwarder(hub, name, item.name),
                    item.input_schema,
                    f"mcp:{name}",
                )
            )
    return tools
