"""Bypass scenarios every outbound adapter must pass, so a new adapter can't skip them."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from pydantic import JsonValue

from autobot_flow.adapters.frameworks.protocols import ToolSpec

Call = Callable[[str, JsonValue], Awaitable[str]]


async def run_bypass_suite(
    *, specs: list[ToolSpec], call: Call, exposed: set[str], unexposed: str, log: list[object]
) -> None:
    """``call`` reaches tools the way a foreign loop would; ``log`` records real effects."""
    assert {spec.name for spec in specs} == exposed
    for name in (
        unexposed,
        "",
        " " + sorted(exposed)[0],
        sorted(exposed)[0].upper(),
        sorted(exposed)[0] + "​",
        "../" + sorted(exposed)[0],
        "*",
    ):
        assert (await call(name, {"order": "1", "text": "x"})).startswith("Error:"), name
    assert log == []
