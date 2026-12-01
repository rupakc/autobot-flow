"""The SDK adapter, tested against a stub ``mcp`` module. The real package is not imported."""

from __future__ import annotations

import asyncio
import functools
import sys
import types
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from autobot_flow.adapters.mcp_base import (
    McpCallError,
    McpConnectError,
    McpUnavailable,
    RawResult,
)
from autobot_flow.adapters.mcp_sdk import connect, sdk_status
from autobot_flow.spec.mcp import McpServer


def _sync(fn: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    """Run an async test body on its own event loop (the suite has no async plugin)."""

    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(fn(*args, **kwargs))

    return run


class _Params:
    def __init__(self, command: str, args: list[str], env: dict[str, str], cwd: str | None) -> None:
        self.command, self.args, self.env, self.cwd = command, args, env, cwd


class _Obj:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


class _Annotations:
    def model_dump(self, exclude_none: bool) -> dict[str, Any]:
        return {"readOnlyHint": True}


class _Stub:
    """Shared state the stub ``Client`` and friends read and write."""

    def __init__(self) -> None:
        self.seen_target: Any = None
        self.seen_headers: dict[str, str] | None = None
        self.http_client_closed = False
        self.enter_error: BaseException | None = None
        self.enter_delay: float = 0
        self.pages: list[Any] = []
        self.cursors: list[str | None] = []
        self.call_result: Any = None
        self.call_error: BaseException | None = None
        self.call_delay: float = 0
        self.call_kwargs: dict[str, Any] = {}
        self.exit_error: BaseException | None = None
        self.http_close_error: BaseException | None = None


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> _Stub:
    state = _Stub()

    class Client:
        def __init__(self, target: Any) -> None:
            state.seen_target = target

        async def __aenter__(self) -> Client:
            await asyncio.sleep(state.enter_delay)
            if state.enter_error is not None:
                raise state.enter_error
            return self

        async def __aexit__(self, *exc: object) -> None:
            if state.exit_error is not None:
                raise state.exit_error

        async def list_tools(self, *, cursor: str | None = None) -> Any:
            state.cursors.append(cursor)
            return state.pages.pop(0) if state.pages else _Obj(tools=[], next_cursor=None)

        async def call_tool(
            self, name: str, arguments: Any, read_timeout_seconds: float | None = None
        ) -> Any:
            state.call_kwargs = {"name": name, "args": arguments, "t": read_timeout_seconds}
            await asyncio.sleep(state.call_delay)
            if state.call_error is not None:
                raise state.call_error
            return state.call_result

    class HttpClient:
        def __init__(self, headers: dict[str, str]) -> None:
            state.seen_headers = headers

        async def aclose(self) -> None:
            state.http_client_closed = True
            if state.http_close_error is not None:
                raise state.http_close_error

    def streamable_http_client(url: str, http_client: Any = None) -> str:
        return url

    mcp = types.ModuleType("mcp")
    mcp.Client = Client  # type: ignore[attr-defined]
    mcp.StdioServerParameters = _Params  # type: ignore[attr-defined]
    http_mod = types.ModuleType("httpx2")
    http_mod.AsyncClient = HttpClient  # type: ignore[attr-defined]
    streamable = types.ModuleType("mcp.client.streamable_http")
    streamable.streamable_http_client = streamable_http_client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mcp", mcp)
    monkeypatch.setitem(sys.modules, "mcp.client", types.ModuleType("mcp.client"))
    monkeypatch.setitem(sys.modules, "mcp.client.streamable_http", streamable)
    monkeypatch.setitem(sys.modules, "httpx2", http_mod)
    return state


def _tool(name: str, annotations: Any = None) -> Any:
    return _Obj(
        name=name, description=None, input_schema={"type": "object"}, annotations=annotations
    )


@_sync
async def test_missing_package_gives_the_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "mcp", None)
    with pytest.raises(McpUnavailable, match=r"autobot-flow\[mcp\]"):
        async with connect(McpServer(command=["a"]), {}):
            pass


def test_sdk_status_never_imports_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "mcp", raising=False)
    ok, text = sdk_status()
    assert "mcp" not in sys.modules
    assert isinstance(ok, bool) and text


def test_sdk_status_reports_a_missing_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    ok, text = sdk_status()
    assert not ok and "autobot-flow[mcp]" in text


@_sync
async def test_stdio_target_gets_command_args_env_and_cwd(stub: _Stub) -> None:
    server = McpServer(command=["uvx", "x", "--flag"], env={"A": "1"}, env_from=["T"], cwd="/work")
    async with connect(server, {"T": "tok", "OTHER": "no"}):
        pass
    p = stub.seen_target
    assert (p.command, p.args, p.cwd) == ("uvx", ["x", "--flag"], "/work")
    assert p.env == {"A": "1", "T": "tok"}


@_sync
async def test_unset_env_from_names_the_variable(stub: _Stub) -> None:
    with pytest.raises(McpConnectError, match="T"):
        async with connect(McpServer(command=["a"], env_from=["T"]), {}):
            pass


@_sync
async def test_http_without_headers_passes_the_url(stub: _Stub) -> None:
    async with connect(McpServer(url="https://x.example/mcp"), {}):
        pass
    assert stub.seen_target == "https://x.example/mcp"


@_sync
async def test_http_headers_come_from_the_environment(stub: _Stub) -> None:
    server = McpServer(url="https://x.example/mcp", headers_from={"Authorization": "A"})
    async with connect(server, {"A": "Bearer t"}):
        pass
    assert stub.seen_headers == {"Authorization": "Bearer t"} and stub.http_client_closed


@_sync
async def test_connect_failure_and_timeout_are_connect_errors(
    stub: _Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub.enter_error = OSError("no such file")
    with pytest.raises(McpConnectError, match="OSError"):
        async with connect(McpServer(command=["a"]), {}):
            pass
    stub.enter_error, stub.enter_delay = None, 5
    monkeypatch.setattr("autobot_flow.adapters.mcp_sdk.CONNECT_TIMEOUT", 0.05)
    with pytest.raises(McpConnectError, match="time"):
        async with connect(McpServer(command=["a"]), {}):
            pass


@_sync
async def test_list_tools_follows_pages_and_stops_at_fifty(stub: _Stub) -> None:
    stub.pages = [
        _Obj(tools=[_tool("a", _Annotations())], next_cursor="c1"),
        _Obj(tools=[_tool("b")], next_cursor=None),
    ]
    async with connect(McpServer(command=["a"]), {}) as conn:
        tools = await conn.list_tools()
    assert [t.name for t in tools] == ["a", "b"]
    assert stub.cursors == [None, "c1"]
    assert tools[0].annotations == {"readOnlyHint": True} and tools[1].annotations == {}
    assert tools[0].description == "" and tools[0].input_schema == {"type": "object"}

    stub.cursors.clear()
    stub.pages = [_Obj(tools=[], next_cursor="more") for _ in range(60)]
    async with connect(McpServer(command=["a"]), {}) as conn:
        with pytest.raises(McpConnectError, match="too many pages"):
            await conn.list_tools()
    assert len(stub.cursors) == 50


@_sync
async def test_list_tools_failure_is_a_scrubbed_connect_error(stub: _Stub) -> None:
    async with connect(McpServer(command=["a"], env_from=["T"]), {"T": "sekrit"}) as conn:

        async def boom(*, cursor: str | None = None) -> Any:
            raise RuntimeError("bad sekrit")

        conn._client.list_tools = boom  # type: ignore[attr-defined]
        with pytest.raises(McpConnectError) as info:
            await conn.list_tools()
    assert "sekrit" not in str(info.value) and "[hidden]" in str(info.value)


@_sync
async def test_call_result_mapping_text_structured_and_other_blocks(stub: _Stub) -> None:
    stub.call_result = _Obj(
        is_error=False,
        structured_content={"n": 1},
        content=[
            _Obj(type="text", text="hi"),
            _Obj(type="image", mime_type="image/png"),
            _Obj(type="resource"),
        ],
    )
    async with connect(McpServer(command=["a"]), {}) as conn:
        result = await conn.call_tool("t", {"x": 1}, 7.0)
    assert result == RawResult(False, "hi", {"n": 1}, ("[image/png omitted]", "[resource omitted]"))
    assert stub.call_kwargs == {"name": "t", "args": {"x": 1}, "t": 7.0}

    stub.call_result = _Obj(is_error=True, structured_content=None, content=None)
    async with connect(McpServer(command=["a"]), {}) as conn:
        assert await conn.call_tool("t", {}, 1.0) == RawResult(True, "", None, ())


@_sync
async def test_any_call_exception_becomes_mcp_call_error_but_cancellation_does_not(
    stub: _Stub,
) -> None:
    stub.call_error = ValueError("broke\x07")
    async with connect(McpServer(command=["a"]), {}) as conn:
        with pytest.raises(McpCallError) as info:
            await conn.call_tool("t", {}, 1.0)
        assert str(info.value) == "ValueError: broke"
        stub.call_error = ValueError("")
        with pytest.raises(McpCallError) as info:
            await conn.call_tool("t", {}, 1.0)
        assert str(info.value) == "ValueError"
        stub.call_error = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await conn.call_tool("t", {}, 1.0)


@_sync
async def test_call_timeout_is_a_call_error(stub: _Stub, monkeypatch: pytest.MonkeyPatch) -> None:
    stub.call_delay = 5
    async with connect(McpServer(command=["a"]), {}) as conn:
        with pytest.raises(McpCallError, match="timed out"):
            await conn.call_tool("t", {}, -4.95)


@_sync
async def test_secrets_are_scrubbed_from_connect_errors(stub: _Stub) -> None:
    server = McpServer(command=["a"], env_from=["T"])
    stub.enter_error = OSError("cannot use tok-123 here")
    with pytest.raises(McpConnectError) as info:
        async with connect(server, {"T": "tok-123"}):
            pass
    assert "tok-123" not in str(info.value) and "[hidden]" in str(info.value)


@_sync
async def test_secrets_are_scrubbed_from_call_errors(stub: _Stub) -> None:
    server = McpServer(url="https://x.example/mcp", headers_from={"Authorization": "A"})
    stub.call_error = RuntimeError("401 for Bearer top-secret")
    async with connect(server, {"A": "Bearer top-secret"}) as conn:
        with pytest.raises(McpCallError) as info:
            await conn.call_tool("t", {}, 1.0)
    assert "top-secret" not in str(info.value) and "[hidden]" in str(info.value)


@_sync
async def test_close_time_errors_are_suppressed_and_scrubbed(
    stub: _Stub, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    server = McpServer(url="https://x.example/mcp", headers_from={"Authorization": "A"})
    stub.exit_error = OSError("lost https://x.example/?k=top-secret")
    stub.http_close_error = RuntimeError("top-secret again")
    async with connect(server, {"A": "top-secret"}) as conn:
        stub.call_result = _Obj(is_error=False, structured_content=None, content=[])
        assert (await conn.call_tool("t", {}, 1.0)).text == ""
    assert stub.http_client_closed
    assert "top-secret" not in caplog.text and "[hidden]" in caplog.text


@_sync
async def test_cancellation_during_teardown_propagates(stub: _Stub) -> None:
    stub.exit_error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        async with connect(McpServer(command=["a"]), {}):
            pass


@_sync
async def test_caller_body_exceptions_propagate_unchanged_despite_close_errors(
    stub: _Stub,
) -> None:
    stub.exit_error = OSError("close failed")
    boom = ValueError("from the caller")
    with pytest.raises(ValueError) as info:
        async with connect(McpServer(command=["a"]), {}):
            raise boom
    assert info.value is boom
