"""Turn Python functions into tools that agents can use."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import importlib.util
import inspect
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast, get_type_hints, overload

from pydantic import BaseModel, ConfigDict, JsonValue, create_model
from pydantic_core import to_jsonable_python

from autobot_flow.actions.context import ToolContext
from autobot_flow.sandbox.template import CommandTemplate
from autobot_flow.spec.flow import Effect, Risk
from autobot_flow.spec.schemas import argument_problems
from autobot_flow.spec.values import FlowError, Problem

__all__ = [
    "ArgumentError",
    "Tool",
    "ToolError",
    "collect",
    "load_tools",
    "tool",
    "validate_arguments",
]

F = TypeVar("F", bound=Callable[..., Any])
_MARK = "__autobot_tool__"


class ToolError(Exception):
    """Raise this from a tool when it failed and definitely changed nothing."""


class ArgumentError(ValueError):
    """The arguments don't match a tool's JSON Schema."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def validate_arguments(schema: dict[str, JsonValue], arguments: JsonValue) -> dict[str, JsonValue]:
    """Check arguments against a JSON Schema without changing them or adding defaults."""
    if not isinstance(arguments, dict):
        raise ArgumentError(["arguments must be a JSON object"])
    problems = argument_problems(schema, arguments)
    if problems:
        raise ArgumentError(problems)
    return arguments


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    effect: Effect
    risk: Risk
    arguments: type[BaseModel]
    function: Callable[..., Any]
    json_schema: dict[str, JsonValue] | None = None
    origin: str = "python"
    contextual: bool = False
    simulated: Callable[..., Any] | None = None
    command: CommandTemplate | None = None

    @property
    def schema(self) -> dict[str, JsonValue]:
        if self.json_schema is not None:
            return self.json_schema
        return cast("dict[str, JsonValue]", self.arguments.model_json_schema())

    def parse(self, arguments: JsonValue) -> dict[str, JsonValue]:
        """Check the arguments, add defaults, and return JSON values."""
        if self.json_schema is not None:
            return validate_arguments(self.json_schema, arguments)
        model = self.arguments.model_validate(arguments)
        return cast("dict[str, JsonValue]", model.model_dump(mode="json"))

    async def call(
        self, arguments: dict[str, JsonValue], context: ToolContext | None = None
    ) -> JsonValue:
        """Run the tool. A contextual tool receives ``context`` as its first argument."""
        if self.command is not None:
            raise RuntimeError("this tool runs through the sandbox, not by a direct call")
        if self.json_schema is not None:
            return cast("JsonValue", to_jsonable_python(await self.function(**arguments)))
        model = self.arguments.model_validate(arguments)
        values = {name: getattr(model, name) for name in self.arguments.model_fields}
        function: Callable[..., Any] = self.function
        if self.contextual:
            if context is None:
                raise RuntimeError(f"tool {self.name!r} needs a run context")
            function = functools.partial(self.function, context)
        if inspect.iscoroutinefunction(self.function):
            result = await function(**values)
        else:
            result = await asyncio.to_thread(function, **values)
        return cast("JsonValue", to_jsonable_python(result))


@overload
def tool(function: F, /) -> F: ...
@overload
def tool(
    *, name: str | None = None, effect: Effect = "change", risk: Risk = "high"
) -> Callable[[F], F]: ...
def tool(
    function: F | None = None,
    /,
    *,
    name: str | None = None,
    effect: Effect = "change",
    risk: Risk = "high",
) -> F | Callable[[F], F]:
    """Make a function available to agents. By default, it's treated as a high-risk change."""

    def mark(target: F) -> F:
        setattr(target, _MARK, _build(target, name or target.__name__, effect, risk))
        return target

    return mark if function is None else mark(function)


def _build(
    function: Callable[..., Any],
    name: str,
    effect: Effect,
    risk: Risk,
    command: CommandTemplate | None = None,
) -> Tool:
    hints = get_type_hints(function, include_extras=True)
    fields: dict[str, Any] = {}
    for key, parameter in inspect.signature(function).parameters.items():
        if parameter.kind not in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY):
            raise TypeError(f"tool {name!r} can't use *args, **kwargs or positional-only arguments")
        if key not in hints:
            raise TypeError(f"tool {name!r}: add a type hint to {key!r}")
        fields[key] = (
            hints[key],
            ... if parameter.default is parameter.empty else parameter.default,
        )
    arguments = create_model(
        f"{name}_arguments", __config__=ConfigDict(extra="forbid", strict=False), **fields
    )
    if command is not None:
        command.validate(fields)
    return Tool(
        name, inspect.getdoc(function) or name, effect, risk, arguments, function, command=command
    )


def collect(functions: Iterable[Callable[..., Any] | Tool]) -> dict[str, Tool]:
    """Build a tool list from decorated functions and ready-made ``Tool`` objects."""
    found: dict[str, Tool] = {}
    for function in functions:
        item = function if isinstance(function, Tool) else getattr(function, _MARK, None)
        if not isinstance(item, Tool):
            raise TypeError("every tool needs the @tool decorator")
        if item.name in found:
            raise FlowError((Problem("E_TOOL", "tools", f"two tools are named {item.name!r}"),))
        found[item.name] = item
    return found


def load_tools(paths: Iterable[str], root: Path) -> list[Callable[..., Any]]:
    """Import each Python file and return its decorated functions."""
    functions: list[Callable[..., Any]] = []
    for text in paths:
        path = (root / text).resolve()
        if not path.is_file() or path.suffix != ".py":
            raise FlowError((Problem("E_TOOL", "tools", f"no Python file at {text!r}"),))
        name = f"autobot_flow_tools_{hashlib.sha256(str(path).encode()).hexdigest()[:12]}"
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        sys.path.insert(0, str(path.parent))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(path.parent))
        functions += [
            value
            for value in vars(module).values()
            if isinstance(getattr(value, _MARK, None), Tool)
            and getattr(value, "__module__", None) == name
        ]
    return functions
