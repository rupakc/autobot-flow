from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sbhelpers import sync

from autobot_flow import tool
from autobot_flow.actions.command_tools import code_tool, command_tool
from autobot_flow.actions.tools import Tool, collect, load_tools


def marked(function: Callable[..., Any]) -> Tool:
    found = getattr(function, "__autobot_tool__")  # noqa: B009
    assert isinstance(found, Tool)
    return found


def test_a_command_tool_has_a_schema_from_its_signature_and_a_template() -> None:
    @command_tool(
        argv=["pytest", "-q", "{target}"], paths={"target": "read"}, effect="read", profile="tests"
    )
    def run_tests(target: str) -> None:
        """Run the tests."""

    t = marked(run_tests)
    assert (t.name, t.effect, t.description) == ("run_tests", "read", "Run the tests.")
    assert t.command is not None
    assert t.command.argv == ("pytest", "-q", "{target}") and t.command.profile == "tests"
    assert t.command.paths == {"target": "read"}
    assert t.schema["properties"]["target"]["type"] == "string"  # type: ignore[index]


def test_a_placeholder_without_a_parameter_fails_when_the_function_is_decorated() -> None:
    with pytest.raises(TypeError, match="no parameter"):

        @command_tool(argv=["t", "{missing}"])
        def f(a: str) -> None: ...


def test_default_effect_and_risk_are_change_and_high() -> None:
    @command_tool(argv=["t"])
    def f() -> None: ...

    t = marked(f)
    assert (t.effect, t.risk) == ("change", "high")


def test_options_reach_the_template() -> None:
    @command_tool(
        argv=["t", "{a}"],
        name="renamed",
        success_codes=(0, 1),
        no_change_codes=(2,),
        allow_dash=["a"],
        stdin="a",
    )
    def f(a: str) -> None: ...

    t = marked(f)
    assert t.name == "renamed" and t.command is not None
    assert t.command.success_codes == (0, 1) and t.command.no_change_codes == (2,)
    assert t.command.allow_dash == {"a"} and t.command.stdin == "a"


def test_code_tool_forces_change_high_and_untrusted() -> None:
    @code_tool(language="python")
    def run_python(code: str) -> None:
        """Run Python."""

    t = marked(run_python)
    assert (t.effect, t.risk) == ("change", "high")
    assert t.command is not None and t.command.trust == "untrusted"
    assert t.command.files == {"main.py": "{code}"} and t.command.argv[1:] == ("-I", "main.py")
    assert t.command.argv[0] == sys.executable


def test_code_tool_can_name_its_code_parameter_and_profile() -> None:
    @code_tool(name="py", profile="p", code_param="source")
    def f(source: str) -> None: ...

    t = marked(f)
    assert t.name == "py" and t.command is not None
    assert t.command.files == {"main.py": "{source}"} and t.command.profile == "p"


def test_code_tool_needs_its_code_parameter() -> None:
    with pytest.raises(TypeError, match="code"):

        @code_tool()
        def f(text: str) -> None: ...


@sync
async def test_calling_a_command_tool_directly_is_refused() -> None:
    @command_tool(argv=["echo", "{target}"])
    def say(target: str) -> None: ...

    with pytest.raises(RuntimeError, match="sandbox"):
        await marked(say).call({"target": "x"})


def test_load_tools_finds_command_tools_in_a_file(tmp_path: Path) -> None:
    (tmp_path / "t.py").write_text(
        "from autobot_flow.actions.command_tools import command_tool\n"
        "@command_tool(argv=['echo','{a}'], effect='read')\n"
        "def say(a: str) -> None:\n    '''Say.'''\n",
        encoding="utf-8",
    )
    assert [f.__name__ for f in load_tools(["t.py"], tmp_path)] == ["say"]


def test_collect_treats_command_tools_like_any_tool() -> None:
    @command_tool(argv=["echo"], effect="read")
    def a() -> None: ...

    @tool
    def b() -> None: ...

    assert set(collect([a, b])) == {"a", "b"}


def test_plain_tools_are_unchanged() -> None:
    @tool
    def f(a: int) -> int:
        return a

    assert marked(f).command is None
