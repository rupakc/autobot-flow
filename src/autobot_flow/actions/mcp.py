"""The MCP lock file and the checks that use it. This file never imports the ``mcp`` package."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
import unicodedata
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, JsonValue

from autobot_flow.actions.tools import Tool, ToolError
from autobot_flow.adapters.mcp_base import (
    Connector,
    McpCallError,
    McpConnection,
    McpOutcomeUnknown,
    McpToolError,
    RawResult,
    RawTool,
)
from autobot_flow.spec.config import WorkflowConfig
from autobot_flow.spec.flow import Effect, Risk
from autobot_flow.spec.mcp import (
    McpCatalog,
    McpServer,
    McpServerPin,
    McpToolDef,
    tool_digest,
    transport_digest,
)
from autobot_flow.spec.schemas import check_schema
from autobot_flow.spec.values import FlowError, Problem, digest, load_model

__all__ = [
    "LOCK_NAME",
    "McpCaller",
    "McpHub",
    "build_tools",
    "check_pinned",
    "exposed_digest",
    "is_exposed",
    "load_catalog",
    "pin_servers",
    "printable",
    "save_catalog",
    "tool_authority",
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


def _strip_control(text: str) -> str:
    """Drop non-printing and format characters, keeping newline and tab."""
    return "".join(
        ch for ch in text if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )


def _clean(text: str) -> str:
    """Strip control characters, then cut to the description limit."""
    return _strip_control(text)[:_DESCRIPTION_LIMIT]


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


def tool_authority(server: McpServer, tool_name: str) -> tuple[Effect, Risk]:
    """The effect and risk the config gives a tool."""
    return _facts(server, tool_name)


def is_exposed(server: McpServer, tool_name: str) -> bool:
    """Whether the server's ``expose`` patterns include the tool."""
    return any(fnmatchcase(tool_name, pattern) for pattern in server.expose)


def printable(text: str) -> str:
    """Text safe to print: control and format characters removed."""
    return _strip_control(text)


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


# --- the hub ----------------------------------------------------------------------------------

_RESULT_LIMIT = 50_000
_ERROR_TEXT_LIMIT = 300
_Scrub = Callable[[str], str]


def _scrubber(secrets: list[str]) -> _Scrub:
    """Replace each secret value with ``[hidden]``. Longer secrets first, empty ones ignored."""
    ordered = sorted({value for value in secrets if value}, key=len, reverse=True)

    def scrub(text: str) -> str:
        for secret in ordered:
            text = text.replace(secret, "[hidden]")
        return text

    return scrub


def _scrub_json(value: JsonValue, scrub: _Scrub) -> JsonValue:
    """Scrub every string inside a JSON value, leaving its shape and non-text leaves untouched."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, list):
        return [_scrub_json(item, scrub) for item in value]
    if isinstance(value, dict):
        return {key: _scrub_json(item, scrub) for key, item in value.items()}
    return value


@dataclass
class _Request:
    """One unit of work for a session's owner task; its future carries the reply or the error."""

    kind: Literal["list", "call"]
    name: str | None
    arguments: dict[str, JsonValue] | None
    timeout: float | None
    future: asyncio.Future[Any]


class _Session:
    """One connection to one server, owned by a single task.

    The owner task enters ``async with connector(...)`` and then serves requests from a queue one
    at a time, so a call is always made from the task that owns the connection and callers never
    overlap. A caller that is cancelled mid-call does not touch the connection: its future is
    cancelled, the owner finishes the in-flight call and discards the result, and the next caller
    is served normally.
    """

    def __init__(
        self, server: McpServer, connector: Connector, env: Mapping[str, str], scrub: _Scrub
    ) -> None:
        self._server = server
        self._connector = connector
        self._env = env
        self.scrub = scrub
        self.lock = asyncio.Lock()
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[_Request] = asyncio.Queue()
        self._ready: asyncio.Future[None] = self._loop.create_future()
        self._owner: asyncio.Task[None] | None = None
        self._tools: list[RawTool] | None = None
        self.verified: set[str] = set()

    def start(self) -> None:
        self._owner = self._loop.create_task(self._run())

    async def ready(self) -> None:
        await self._ready

    async def _run(self) -> None:
        try:
            async with self._connector(self._server, self._env) as conn:
                self._ready.set_result(None)
                while True:
                    request = await self._queue.get()
                    await self._handle(conn, request)
        except asyncio.CancelledError:
            self._drain()
            raise
        except BaseException as exc:  # entering the connection failed, before any request
            if not self._ready.done():
                self._ready.set_exception(exc)
            self._drain()
            return

    async def _handle(self, conn: McpConnection, request: _Request) -> None:
        try:
            if request.kind == "list":
                reply: object = await conn.list_tools()
            else:
                assert request.name is not None and request.timeout is not None
                reply = await conn.call_tool(request.name, request.arguments or {}, request.timeout)
        except asyncio.CancelledError:
            request.future.cancel()
            raise
        except BaseException as exc:
            if not request.future.done():
                request.future.set_exception(exc)
            return
        if not request.future.done():
            request.future.set_result(reply)

    def _drain(self) -> None:
        """Cancel every request still waiting in the queue, so no caller hangs on a dead owner."""
        while not self._queue.empty():
            self._queue.get_nowait().future.cancel()

    async def _submit(self, request: _Request) -> Any:
        if self._owner is None or self._owner.done():
            # The owner task is gone, so nothing would ever resolve the future. Fail fast with an
            # unclear outcome instead of hanging. (Normal flow reconnects before reaching here.)
            raise McpCallError("the connection was closed before the request could be served")
        self._queue.put_nowait(request)
        try:
            return await request.future
        except asyncio.CancelledError:
            request.future.cancel()
            raise

    async def ensure_listed(self) -> list[RawTool]:
        if self._tools is None:
            request = _Request("list", None, None, None, self._loop.create_future())
            tools: list[RawTool] = await self._submit(request)
            self._tools = tools
        return self._tools

    async def invoke(self, tool: str, arguments: dict[str, JsonValue], timeout: float) -> RawResult:
        request = _Request("call", tool, arguments, timeout, self._loop.create_future())
        result: RawResult = await self._submit(request)
        return result

    async def aclose(self) -> None:
        owner, self._owner = self._owner, None
        if owner is None:
            return
        owner.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await owner


class McpHub:
    """Calls pinned MCP tools on configured servers, one connection and one call at a time.

    The hub keeps a live session per server. Any failure before a request could have reached the
    server (a bad start, a failed handshake or tool listing, or a tool that drifted from its pin)
    is a plain ``ToolError``: nothing happened. Once a request is sent, every outcome -- a result
    the server marks as an error, a crash, a timeout, a malformed reply -- is an
    ``McpOutcomeUnknown``, never a ``ToolError``, and the call is never retried. Secrets named by
    ``env_from``/``headers_from`` are scrubbed from every message and result.
    """

    def __init__(
        self,
        catalog: McpCatalog,
        servers: Mapping[str, McpServer],
        connector: Connector,
        *,
        root: Path,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._catalog = catalog
        self._servers = servers
        self._connector = connector
        self._root = root
        self._environ = environ
        self._sessions: dict[str, _Session] = {}
        self._lock = asyncio.Lock()

    async def call(self, server: str, tool: str, arguments: dict[str, JsonValue]) -> JsonValue:
        config = self._servers.get(server)
        if config is None:
            raise ToolError(f"there is no MCP server named '{server}'")
        while True:
            session = await self._session(server, config)
            scrub = session.scrub
            async with session.lock:
                # A concurrent caller may have dropped this session (a failed call closes and
                # removes it) between resolving it and taking its lock. Its owner task is then
                # gone, so reconnect on a fresh session rather than hang on a dead queue.
                if self._sessions.get(server) is not session:
                    continue
                try:
                    tools = await session.ensure_listed()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await self._drop(server, session)
                    raise ToolError(
                        f"MCP server '{server}' could not be listed: {_describe(exc, scrub)}"
                    ) from None
                self._check_drift(server, tool, session, tools)
                try:
                    result = await session.invoke(tool, arguments, config.timeout)
                except asyncio.CancelledError:
                    raise
                except McpOutcomeUnknown:
                    await self._drop(server, session)
                    raise  # already an unclear result with a scrubbed message
                except Exception as exc:
                    await self._drop(server, session)
                    raise McpCallError(f"{server}.{tool}: {_describe(exc, scrub)}") from None
                if result.is_error:
                    text = _strip_control(scrub(result.text))[:_ERROR_TEXT_LIMIT]
                    raise McpToolError(f"{server}.{tool} reported an error: {text}")
            return _shape(result, scrub)

    async def close(self) -> None:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            await session.aclose()

    async def _session(self, server: str, config: McpServer) -> _Session:
        async with self._lock:
            existing = self._sessions.get(server)
            if existing is not None:
                return existing
            env = dict(self._environ if self._environ is not None else os.environ)
            scrub = self._build_scrubber(server, config, env)
            session = _Session(self._resolve(config), self._connector, env, scrub)
            session.start()
            try:
                await session.ready()
            except asyncio.CancelledError:
                await session.aclose()
                raise
            except Exception as exc:
                await session.aclose()
                raise ToolError(
                    f"MCP server '{server}' is unavailable: {_describe(exc, scrub)}"
                ) from None
            self._sessions[server] = session
            return session

    def _build_scrubber(self, server: str, config: McpServer, env: Mapping[str, str]) -> _Scrub:
        secrets: list[str] = []
        names = [*config.env_from, *config.headers_from.values()]
        for name in names:
            if name not in env:
                raise ToolError(
                    f"MCP server '{server}' needs the environment variable "
                    f"'{name}', which is not set"
                )
            secrets.append(env[name])
        return _scrubber(secrets)

    def _resolve(self, config: McpServer) -> McpServer:
        if config.cwd is None:
            return config
        return config.model_copy(update={"cwd": str(self._root / config.cwd)})

    def _check_drift(self, server: str, tool: str, session: _Session, tools: list[RawTool]) -> None:
        if tool in session.verified:
            return
        pinned = self._pinned_digest(server, tool)
        offered = {raw.name: raw for raw in tools}.get(tool)
        current = (
            tool_digest(offered.name, offered.description, offered.input_schema)
            if offered is not None
            else None
        )
        if pinned is None or current is None or current != pinned:
            raise ToolError(
                session.scrub(
                    f"the tool '{tool}' on server '{server}' changed since it was pinned; "
                    "review it and run: autobot-flow mcp pin"
                )
            )
        session.verified.add(tool)

    def _pinned_digest(self, server: str, tool: str) -> str | None:
        pin = self._catalog.servers.get(server)
        if pin is None:
            return None
        for definition in pin.tools:
            if definition.name == tool:
                return definition.digest
        return None

    async def _drop(self, server: str, session: _Session) -> None:
        async with self._lock:
            if self._sessions.get(server) is session:
                del self._sessions[server]
        await session.aclose()


def _describe(exc: BaseException, scrub: _Scrub) -> str:
    """A short ``Type: message`` for an exception. Scrub before truncating so no secret fragment
    can survive a cut; the type name carries no user data."""
    message = _clean(scrub(str(exc)))
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _shape(result: RawResult, scrub: _Scrub) -> dict[str, JsonValue]:
    """Success shape: ``text`` (scrubbed, cut, with omitted notes) and ``structured``, if present.

    The raw text is scrubbed and cut to the limit first, then the omitted notes are appended, so a
    note about a dropped part always survives even when the text itself was long enough to be cut.
    """
    out: dict[str, JsonValue] = {}
    text = scrub(result.text)[:_RESULT_LIMIT]
    if result.omitted:
        notes = "\n".join(scrub(note) for note in result.omitted)
        text = f"{text}\n{notes}" if text else notes
    if text:
        out["text"] = text
    if result.structured is not None:
        out["structured"] = _scrub_json(result.structured, scrub)
    return out


# --- pinning ----------------------------------------------------------------------------------


async def _list_one(
    name: str, server: McpServer, connector: Connector, root: Path, environ: Mapping[str, str]
) -> tuple[McpServerPin | None, list[str]]:
    """Connect to one server and list its tools. Returns no pin when the server can't be listed."""
    secrets: list[str] = []
    for var in [*server.env_from, *server.headers_from.values()]:
        if var not in environ:
            return None, [f"{name}: needs the environment variable '{var}', which is not set"]
        secrets.append(environ[var])
    scrub = _scrubber(secrets)
    where = (
        server if server.cwd is None else server.model_copy(update={"cwd": str(root / server.cwd)})
    )
    try:
        async with connector(where, dict(environ)) as conn:
            raw = await conn.list_tools()
    except Exception as exc:
        return None, [f"{name}: could not list the tools ({_describe(exc, scrub)})"]
    problems: list[str] = []
    tools: dict[str, McpToolDef] = {}
    seen: set[str] = set()
    for item in sorted(raw, key=lambda tool: tool.name):
        if item.name in seen:
            problems.append(f"{name}: the tool '{item.name}' is offered twice; left out")
            tools.pop(item.name, None)
            continue
        seen.add(item.name)
        bad = check_schema(item.input_schema)
        if bad:
            detail = "; ".join(p.message for p in bad[:3])
            problems.append(f"{name}: the tool '{item.name}' has an unsupported schema ({detail})")
            continue
        tools[item.name] = McpToolDef(
            name=item.name,
            description=item.description,
            input_schema=item.input_schema,
            annotations=item.annotations,
            digest=tool_digest(item.name, item.description, item.input_schema),
        )
    pin = McpServerPin(
        transport=transport_digest(server), tools=[tools[key] for key in sorted(tools)]
    )
    return pin, [scrub(text) for text in problems]


async def pin_servers(
    config: WorkflowConfig,
    existing: McpCatalog,
    connector: Connector,
    *,
    root: Path,
    names: Sequence[str] = (),
    environ: Mapping[str, str] | None = None,
) -> tuple[McpCatalog, list[str]]:
    """List the tools of the selected servers and pin them. Never calls a tool.

    A server that can't be listed keeps its old pin and is reported; so does a tool whose schema
    is unsupported or whose name is offered twice (it is left out of the pin).
    """
    unknown = [name for name in names if name not in config.mcp]
    if unknown:
        raise FlowError(
            [
                Problem("E_MCP_SERVER", f"mcp.{name}", f"no MCP server named '{name}'")
                for name in unknown
            ]
        )
    env = dict(environ if environ is not None else os.environ)
    selected = set(names) if names else set(config.mcp)
    servers = dict(existing.servers)
    problems: list[str] = []
    for name in sorted(selected):
        pin, found = await _list_one(name, config.mcp[name], connector, root, env)
        problems.extend(found)
        if pin is not None:
            servers[name] = pin
    return McpCatalog(servers=servers), problems
