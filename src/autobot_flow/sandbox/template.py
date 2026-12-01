"""Command templates: render an argument list and files from validated arguments.

There is no shell. ``{name}`` is replaced inside one argument-list element by the argument's
text, in a single pass, so a replacement is never scanned again. This module checks the shape of
values (no NUL byte, no leading dash). It does not confine paths; see ``paths.py``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Literal

from pydantic import JsonValue

from autobot_flow.sandbox.errors import SandboxRefused

__all__ = ["CommandTemplate", "PathMode", "RenderedCommand"]

PathMode = Literal["read", "write"]
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


@dataclass(frozen=True)
class RenderedCommand:
    """What to run. ``paths`` still has to be confined by the caller."""

    argv: tuple[str, ...]
    files: Mapping[str, str]
    stdin: str | None
    paths: Mapping[str, tuple[str, PathMode]]


def _text(name: str, value: JsonValue | None) -> str:
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, str):
        text = value
    elif isinstance(value, int | float):
        text = str(value)
    else:
        raise SandboxRefused(f"argument {name!r} must be text, a number or a boolean")
    if "\0" in text:
        raise SandboxRefused(f"argument {name!r} contains a NUL byte")
    return text


@dataclass(frozen=True)
class CommandTemplate:
    """The fixed part of a command tool. Only the model's argument values vary."""

    argv: tuple[str, ...]
    paths: Mapping[str, PathMode] = field(default_factory=dict)
    files: Mapping[str, str] = field(default_factory=dict)
    stdin: str | None = None
    allow_dash: frozenset[str] = frozenset()
    success_codes: tuple[int, ...] = (0,)
    no_change_codes: tuple[int, ...] = ()
    trust: Literal["trusted", "untrusted"] = "trusted"
    profile: str | None = None

    def validate(self, parameters: Collection[str]) -> None:
        """Check the template against the function's parameters when the tool is declared."""
        known = set(parameters)

        def need(name: str, where: str) -> None:
            if name not in known:
                raise TypeError(
                    f"{where} uses {name!r}, but the function has no parameter {name!r}"
                )

        if not self.argv or not self.argv[0] or _PLACEHOLDER.search(self.argv[0]):
            raise TypeError("the program (first argv element) must be fixed text, never a value")
        for element in self.argv:
            for name in _PLACEHOLDER.findall(element):
                need(name, "argv")
        for name in self.paths:
            need(name, "paths")
        for name in self.allow_dash:
            need(name, "allow_dash")
        if self.stdin is not None:
            need(self.stdin, "stdin")
        for file_name, content in self.files.items():
            if not _FILE_NAME.fullmatch(file_name):
                raise TypeError(f"{file_name!r} isn't a plain file name")
            whole = _PLACEHOLDER.fullmatch(content)
            if whole:
                need(whole.group(1), "files")
        if not self.success_codes:
            raise TypeError("success_codes needs at least one exit code")

    def render(self, arguments: Mapping[str, JsonValue]) -> RenderedCommand:
        """Fill the template. Raises ``SandboxRefused`` for a value that must not be used."""

        def value(name: str) -> JsonValue:
            if name not in arguments:
                raise SandboxRefused(f"argument {name!r} is missing")
            return arguments[name]

        def fill(match: re.Match[str]) -> str:
            name = match.group(1)
            text = _text(name, value(name))
            if text.startswith("-") and name not in self.allow_dash:
                raise SandboxRefused(
                    f"argument {name!r} starts with '-', which could be read as an option"
                )
            return text

        argv = tuple(_PLACEHOLDER.sub(fill, element) for element in self.argv)
        files: dict[str, str] = {}
        for file_name, content in self.files.items():
            whole = _PLACEHOLDER.fullmatch(content)
            files[file_name] = _text(whole.group(1), value(whole.group(1))) if whole else content
        stdin = None if self.stdin is None else _text(self.stdin, value(self.stdin))
        paths = {name: (_text(name, value(name)), mode) for name, mode in self.paths.items()}
        return RenderedCommand(argv, files, stdin, paths)
