"""A tiny real MCP server, run as a child over stdio by ``test_real_sdk.py``.

Everything here is made up. The server is started with ``python -I fake_server.py`` so it loads
no code from the current directory, and it speaks the protocol with the real ``mcp`` package.
``log_level="CRITICAL"`` keeps a deliberately-crashing tool from printing a traceback to stderr.
"""

from __future__ import annotations

import asyncio
import os

from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context
from pydantic import BaseModel

server: MCPServer = MCPServer("test-server", log_level="CRITICAL")


@server.tool()
def echo(text: str) -> str:
    """Return the text unchanged."""
    return text


@server.tool()
def fail(text: str) -> str:
    """Always raise, so the SDK returns a result marked ``is_error``."""
    raise RuntimeError(f"fail: {text}")


@server.tool()
def crash() -> str:
    """Exit the whole process mid-call, so the client sees the connection drop."""
    os._exit(3)


@server.tool()
async def slow(seconds: float) -> str:
    """Sleep, so a short call timeout fires before this returns."""
    await asyncio.sleep(seconds)
    return "done"


@server.tool()
def leak() -> str:
    """Return ``HOME`` from the child's environment (a default-environment variable)."""
    return os.environ.get("HOME", "")


@server.tool()
def show_env(name: str) -> str:
    """Return one environment variable from the child, to check the allow-list."""
    return os.environ.get(name, "")


class _Answer(BaseModel):
    value: str


@server.tool()
async def ask(ctx: Context) -> str:
    """Ask the caller a question mid-call, to check elicitation reaches no model or person."""
    result = await ctx.elicit("what is your name?", _Answer)
    return f"action={result.action}"


if __name__ == "__main__":
    server.run("stdio")
