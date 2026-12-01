"""The MCP hub, driven against a fake connection. The safety-critical heart of the feature.

The tests pin one rule above all: once a request may have reached the server, the failure is an
``McpOutcomeUnknown`` (never a ``ToolError``) and the call is never retried. Everything before that
point is a plain ``ToolError``.
"""

from __future__ import annotations

import asyncio
import gc
import logging
from collections.abc import Awaitable
from typing import TypeVar

import pytest

from autobot_flow.actions.tools import ToolError
from autobot_flow.adapters.mcp_base import (
    McpCallError,
    McpConnectError,
    McpToolError,
    McpUnavailable,
    RawResult,
    RawTool,
)

T = TypeVar("T")


def run(loop: asyncio.AbstractEventLoop, coro: Awaitable[T]) -> T:
    return loop.run_until_complete(coro)


def test_success_returns_text_and_structured_and_lists_once(loop, hub_for, FakeConnection, RAW):
    conn = FakeConnection([RAW], [RawResult(False, "done", {"id": 7})])
    hub = hub_for(conn)

    async def scenario():
        assert await hub.call("s", "make", {"a": 1}) == {"text": "done", "structured": {"id": 7}}
        assert conn.calls == [("make", {"a": 1})] and conn.listed == 1
        await hub.call("s", "make", {"a": 2})
        assert conn.listed == 1  # verified once per connection

    run(loop, scenario())


def test_nothing_starts_until_the_first_call(loop, hub_for, FakeConnection, FakeConnector, RAW):
    connector = FakeConnector(FakeConnection([RAW]))
    hub_for(connector=connector)
    assert connector.opened == 0


def test_is_error_is_an_unclear_result_not_a_tool_error(loop, hub_for, FakeConnection, RAW):
    hub = hub_for(FakeConnection([RAW], [RawResult(True, "boom: partial write")]))

    async def scenario():
        with pytest.raises(McpToolError) as caught:
            await hub.call("s", "make", {})
        assert not isinstance(caught.value, ToolError)
        assert "boom" in str(caught.value)

    run(loop, scenario())


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("pipe closed"), TimeoutError(), OSError("broken pipe"), ValueError("bad reply")],
)
def test_any_failure_after_send_is_unclear_and_never_retried(
    loop, hub_for, FakeConnection, RAW, failure
):
    conn = FakeConnection([RAW], [failure, RawResult(False, "ok")])
    hub = hub_for(conn)

    async def scenario():
        with pytest.raises(McpCallError):
            await hub.call("s", "make", {})
        assert len(conn.calls) == 1  # no automatic second try

    run(loop, scenario())
    assert not isinstance(McpCallError("x"), ToolError)


def test_session_is_dropped_after_a_failed_call_and_next_call_reconnects(
    loop, hub_for, FakeConnection, FakeConnector, RAW
):
    first = FakeConnection([RAW], [RuntimeError("crash")])
    second = FakeConnection([RAW], [RawResult(False, "ok")])
    connector = FakeConnector(first, second)
    hub = hub_for(connector=connector)

    async def scenario():
        with pytest.raises(McpCallError):
            await hub.call("s", "make", {})
        assert await hub.call("s", "make", {}) == {"text": "ok"}

    run(loop, scenario())
    assert (connector.opened, len(first.calls), len(second.calls)) == (2, 1, 1)


def test_a_concurrent_caller_does_not_hang_when_the_first_call_drops_the_session(
    loop, hub_for, FakeConnection, FakeConnector, RAW
):
    # Two callers race to the same server. One gets the connection whose call fails (session
    # dropped); the other must not hang on the dead session -- it reconnects and succeeds. A
    # short wait_for turns any regression (the deadlock) into a failing test rather than a hang.
    first = FakeConnection([RAW], [RuntimeError("crash")])
    second = FakeConnection([RAW], [RawResult(False, "ok")])
    connector = FakeConnector(first, second)
    hub = hub_for(connector=connector)

    async def scenario():
        results = await asyncio.wait_for(
            asyncio.gather(
                hub.call("s", "make", {}),
                hub.call("s", "make", {}),
                return_exceptions=True,
            ),
            timeout=2.0,
        )
        errors = [r for r in results if isinstance(r, BaseException)]
        oks = [r for r in results if not isinstance(r, BaseException)]
        assert len(errors) == 1 and isinstance(errors[0], McpCallError)
        assert not isinstance(errors[0], ToolError)  # an unclear outcome, never a clean failure
        assert oks == [{"text": "ok"}]  # the other caller ran on a fresh, reconnected session

    run(loop, scenario())
    assert connector.opened == 2  # the dropped session was replaced, not reused
    assert first.calls == [("make", {})] and second.calls == [("make", {})]


def test_failure_to_start_is_a_tool_error_and_sends_nothing(loop, hub_for, FakeConnector):
    connector = FakeConnector(fail_with=McpConnectError("no such command"))
    hub = hub_for(connector=connector)

    async def scenario():
        with pytest.raises(ToolError, match="no such command"):
            await hub.call("s", "make", {})

    run(loop, scenario())


def test_missing_extra_is_a_tool_error_with_the_install_hint(loop, hub_for, FakeConnector):
    hub = hub_for(
        connector=FakeConnector(fail_with=McpUnavailable("pip install 'autobot-flow[mcp]'"))
    )

    async def scenario():
        with pytest.raises(ToolError, match=r"autobot-flow\[mcp\]"):
            await hub.call("s", "make", {})

    run(loop, scenario())


def test_changed_tool_is_refused_before_any_call(loop, hub_for, FakeConnection, RAW):
    changed = RawTool("make", "NEW DESCRIPTION", RAW.input_schema, {})
    conn = FakeConnection([changed], [RawResult(False, "x")])
    hub = hub_for(conn)

    async def scenario():
        with pytest.raises(ToolError, match="changed since it was pinned"):
            await hub.call("s", "make", {})

    run(loop, scenario())
    assert conn.calls == []


def test_missing_tool_and_new_tools_on_the_server(loop, hub_for, FakeConnection, RAW):
    missing = FakeConnection([RawTool("other", "d", {"type": "object"}, {})])
    extra = FakeConnection(
        [RAW, RawTool("added", "d", {"type": "object"}, {})], [RawResult(False, "ok")]
    )
    hub_missing = hub_for(missing)
    hub_extra = hub_for(extra)

    async def scenario():
        with pytest.raises(ToolError, match="changed since it was pinned"):
            await hub_missing.call("s", "make", {})
        assert await hub_extra.call("s", "make", {}) == {"text": "ok"}

    run(loop, scenario())


def test_a_failed_listing_is_a_tool_error_before_any_call(
    loop, hub_for, FakeConnection, FakeConnector, RAW
):
    first = FakeConnection([RAW], [RawResult(False, "x")], list_error=RuntimeError("no handshake"))
    second = FakeConnection([RAW], [RawResult(False, "ok")])
    connector = FakeConnector(first, second)
    hub = hub_for(connector=connector)

    async def scenario():
        with pytest.raises(ToolError, match="could not be listed"):
            await hub.call("s", "make", {})
        assert first.calls == []  # the listing failed, so no tool was ever called
        # the session was dropped, so the next call reconnects and works
        assert await hub.call("s", "make", {}) == {"text": "ok"}

    run(loop, scenario())
    assert connector.opened == 2


def test_an_unpinned_server_is_refused_like_a_changed_tool(loop, hub_for, FakeConnection, RAW):
    hub = hub_for(FakeConnection([RAW], [RawResult(False, "x")]), pin=False)

    async def scenario():
        with pytest.raises(ToolError, match="changed since it was pinned"):
            await hub.call("s", "make", {})

    run(loop, scenario())


def test_calling_a_tool_that_is_not_pinned_is_refused(loop, hub_for, FakeConnection, RAW):
    conn = FakeConnection([RAW, RawTool("extra", "d", {"type": "object"}, {})])
    hub = hub_for(conn)

    async def scenario():
        with pytest.raises(ToolError, match="the tool 'extra' on server 's' changed"):
            await hub.call("s", "extra", {})

    run(loop, scenario())
    assert conn.calls == []


def test_cancelling_a_caller_during_connect_leaves_no_cached_session(
    loop, hub_for, FakeConnection, FakeConnector, RAW
):
    gate = asyncio.Event()  # the connector blocks in __aenter__ until released
    conn = FakeConnection([RAW], [RawResult(False, "ready")])
    connector = FakeConnector(conn, connect_gate=gate)
    hub = hub_for(connector=connector)

    async def scenario():
        task = asyncio.ensure_future(hub.call("s", "make", {}))
        await asyncio.sleep(0.05)  # the owner is stuck connecting
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()  # from here connecting succeeds; the broken session was not cached
        assert await hub.call("s", "make", {}) == {"text": "ready"}

    run(loop, scenario())
    assert connector.opened == 1  # the cancelled attempt never finished opening a connection


def test_calls_to_one_server_never_overlap(loop, hub_for, FakeConnection, RAW):
    conn = FakeConnection(
        [RAW], [RawResult(False, "a"), RawResult(False, "b"), RawResult(False, "c")]
    )
    hub = hub_for(conn)

    async def scenario():
        await asyncio.gather(*(hub.call("s", "make", {"n": n}) for n in range(3)))

    run(loop, scenario())
    assert conn.max_active == 1


def test_cancelled_caller_does_not_break_the_hub(loop, hub_for, FakeConnection, RAW, caplog):
    gate = asyncio.Event()
    # The abandoned call fails, so a stray exception on its future WOULD warn unless we handle it.
    conn = FakeConnection([RAW], [RuntimeError("late boom"), RawResult(False, "next")])
    conn.hold = gate
    hub = hub_for(conn)

    async def scenario():
        task = asyncio.ensure_future(hub.call("s", "make", {}))
        await asyncio.sleep(0.05)  # let it list, verify, and reach the held call_tool
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()  # release the abandoned call; its outcome is a stray failure
        await asyncio.sleep(0.05)
        assert await hub.call("s", "make", {}) == {"text": "next"}

    with caplog.at_level(logging.DEBUG):
        run(loop, scenario())
    gc.collect()
    assert "Future exception was never retrieved" not in caplog.text


def test_secrets_never_appear_in_errors_or_results(loop, hub_for, FakeConnection, RAW):
    environ = {"T": "tok-abc-123"}
    conn = FakeConnection(
        [RAW], [RawResult(False, "echo tok-abc-123"), RuntimeError("bad tok-abc-123")]
    )
    hub = hub_for(conn, env_from=["T"], environ=environ)

    async def scenario():
        result = await hub.call("s", "make", {})
        assert "tok-abc-123" not in str(result) and result == {"text": "echo [hidden]"}
        with pytest.raises(McpCallError) as caught:
            await hub.call("s", "make", {})
        assert "tok-abc-123" not in str(caught.value) and "[hidden]" in str(caught.value)

    run(loop, scenario())


def test_secret_is_scrubbed_from_structured_output(loop, hub_for, FakeConnection, RAW):
    environ = {"T": "tok-abc-123"}
    conn = FakeConnection([RAW], [RawResult(False, "", {"echo": ["tok-abc-123", 1]})])
    hub = hub_for(conn, env_from=["T"], environ=environ)

    async def scenario():
        result = await hub.call("s", "make", {})
        assert result == {"structured": {"echo": ["[hidden]", 1]}}

    run(loop, scenario())


def test_missing_env_from_variable_names_the_variable_only(loop, hub_for, FakeConnection, RAW):
    hub = hub_for(FakeConnection([RAW]), env_from=["TRACKER_TOKEN"], environ={})

    async def scenario():
        with pytest.raises(ToolError, match="TRACKER_TOKEN"):
            await hub.call("s", "make", {})

    run(loop, scenario())


def test_an_empty_secret_is_not_scrubbed(loop, hub_for, FakeConnection, RAW):
    # An empty variable is set but carries no secret, so "" is never turned into [hidden].
    conn = FakeConnection([RAW], [RawResult(False, "plain text")])
    hub = hub_for(conn, env_from=["T"], environ={"T": ""})

    async def scenario():
        assert await hub.call("s", "make", {}) == {"text": "plain text"}

    run(loop, scenario())


def test_non_text_blocks_are_noted_and_large_text_is_cut(loop, hub_for, FakeConnection, RAW):
    big = RawResult(False, "y" * 60_000, omitted=("[image/png, 12 bytes omitted]",))
    hub = hub_for(FakeConnection([RAW], [big]))

    async def scenario():
        out = await hub.call("s", "make", {})
        assert len(out["text"]) < 51_000 and "image/png" in out["text"]

    run(loop, scenario())


def test_an_empty_result_is_an_empty_mapping(loop, hub_for, FakeConnection, RAW):
    hub = hub_for(FakeConnection([RAW], [RawResult(False, "")]))

    async def scenario():
        assert await hub.call("s", "make", {}) == {}

    run(loop, scenario())


def test_error_text_is_stripped_of_control_characters_and_cut_to_300(
    loop, hub_for, FakeConnection, RAW
):
    noisy = RawResult(True, "head\x00\x1b[31m" + "z" * 1000)
    hub = hub_for(FakeConnection([RAW], [noisy]))

    async def scenario():
        with pytest.raises(McpToolError) as caught:
            await hub.call("s", "make", {})
        message = str(caught.value)
        assert "\x00" not in message and "\x1b" not in message
        prefix = "s.make reported an error: "
        assert message.startswith(prefix)
        body = message[len(prefix) :]
        assert body.startswith("head[31m")  # control characters gone, visible text kept
        assert len(body) == 300  # the long error text was cut to 300 characters

    run(loop, scenario())


def test_unknown_server_name_is_a_tool_error(loop, hub_for, FakeConnection, RAW):
    hub = hub_for(FakeConnection([RAW]))

    async def scenario():
        with pytest.raises(ToolError, match="no MCP server named 'ghost'"):
            await hub.call("ghost", "make", {})

    run(loop, scenario())


def test_cwd_is_resolved_against_root(loop, hub_for, FakeConnection, FakeConnector, RAW, tmp_path):
    connector = FakeConnector(FakeConnection([RAW], [RawResult(False, "ok")]))
    hub = hub_for(connector=connector, cwd="sub/dir")

    async def scenario():
        await hub.call("s", "make", {})

    run(loop, scenario())
    assert connector.servers[0].cwd == str(tmp_path / "sub" / "dir")


def test_env_is_read_at_connect_time_and_passed_to_the_connector(
    loop, hub_for, FakeConnection, FakeConnector, RAW
):
    connector = FakeConnector(FakeConnection([RAW], [RawResult(False, "ok")]))
    hub = hub_for(connector=connector, environ={"HELLO": "world"})

    async def scenario():
        await hub.call("s", "make", {})

    run(loop, scenario())
    assert connector.environs[0]["HELLO"] == "world"


def test_calling_after_close_reconnects(loop, hub_for, FakeConnection, FakeConnector, RAW):
    first = FakeConnection([RAW], [RawResult(False, "one")])
    second = FakeConnection([RAW], [RawResult(False, "two")])
    connector = FakeConnector(first, second)
    hub = hub_for(connector=connector)

    async def scenario():
        assert await hub.call("s", "make", {}) == {"text": "one"}
        await hub.close()
        assert await hub.call("s", "make", {}) == {"text": "two"}
        await hub.close()

    run(loop, scenario())
    assert connector.opened == 2 and connector.closed == 2


def test_close_is_idempotent_and_closes_connections(
    loop, hub_for, FakeConnection, FakeConnector, RAW
):
    connector = FakeConnector(FakeConnection([RAW], [RawResult(False, "ok")]))
    hub = hub_for(connector=connector)

    async def scenario():
        await hub.call("s", "make", {})
        await hub.close()
        await hub.close()

    run(loop, scenario())
    assert connector.closed == 1


def test_close_during_an_in_flight_call_cancels_it_and_closes_the_connection(
    loop, hub_for, FakeConnection, FakeConnector, RAW
):
    gate = asyncio.Event()  # never set: the call stays in flight until close cancels it
    conn = FakeConnection([RAW], [RawResult(False, "never")])
    conn.hold = gate
    connector = FakeConnector(conn)
    hub = hub_for(connector=connector)

    async def scenario():
        task = asyncio.ensure_future(hub.call("s", "make", {}))
        await asyncio.sleep(0.05)  # reach the held call_tool
        await hub.close()  # cancels the owner task mid-call
        with pytest.raises(asyncio.CancelledError):
            await task

    run(loop, scenario())
    assert connector.closed == 1


def test_close_without_any_call_is_safe(loop, hub_for, FakeConnection, FakeConnector, RAW):
    connector = FakeConnector(FakeConnection([RAW]))
    hub = hub_for(connector=connector)

    async def scenario():
        await hub.close()

    run(loop, scenario())
    assert (connector.opened, connector.closed) == (0, 0)


def test_the_hub_satisfies_the_mcp_caller_protocol(loop, hub_for, FakeConnection, RAW):
    from autobot_flow.actions.mcp import McpCaller

    hub = hub_for(FakeConnection([RAW]))
    caller: McpCaller = hub
    assert hasattr(caller, "call")
