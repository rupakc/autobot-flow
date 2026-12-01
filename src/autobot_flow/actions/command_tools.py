"""Command tools and code tools: functions whose body never runs.

The signature and docstring define the arguments, the schema and the description (the same code
as ``@tool``). The call runs a command as a child process through the sandbox, after the
authority gate. The standard-library sandbox is a resource and accident guard, not a security
boundary; see ``docs/wiki/Sandbox.md``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Literal, TypeVar

from autobot_flow.actions.tools import _MARK, _build
from autobot_flow.sandbox.template import CommandTemplate, PathMode
from autobot_flow.spec.flow import Effect, Risk

__all__ = ["code_tool", "command_tool"]

F = TypeVar("F", bound=Callable[..., Any])


def command_tool(
    *,
    argv: Sequence[str],
    paths: Mapping[str, PathMode] | None = None,
    effect: Effect = "change",
    risk: Risk = "high",
    name: str | None = None,
    profile: str | None = None,
    success_codes: Sequence[int] = (0,),
    no_change_codes: Sequence[int] = (),
    allow_dash: Iterable[str] = (),
    stdin: str | None = None,
) -> Callable[[F], F]:
    """Run a fixed command with the model's argument values filled in. No shell is involved.

    ``argv[0]`` is the program and can't hold a placeholder. A value that starts with ``-`` is
    refused unless its parameter is in ``allow_dash``. By default, it's a high-risk change.
    """
    template = CommandTemplate(
        argv=tuple(argv),
        paths=dict(paths or {}),
        stdin=stdin,
        allow_dash=frozenset(allow_dash),
        success_codes=tuple(success_codes),
        no_change_codes=tuple(no_change_codes),
        profile=profile,
    )

    def mark(target: F) -> F:
        setattr(target, _MARK, _build(target, name or target.__name__, effect, risk, template))
        return target

    return mark


def code_tool(
    *,
    language: Literal["python"] = "python",
    name: str | None = None,
    profile: str | None = None,
    code_param: str = "code",
) -> Callable[[F], F]:
    """Run model-written code. It is always a high-risk change and always untrusted.

    The code is written to ``main.py`` in a fresh working directory and run with this Python and
    its ``-I`` flag. On the standard-library backend that needs ``accept_weak_isolation: true`` in
    the profile; that backend is a resource and accident guard, not a security boundary, so a
    container backend is the safer choice.
    """
    template = CommandTemplate(
        argv=(sys.executable, "-I", "main.py"),
        files={"main.py": "{" + code_param + "}"},
        trust="untrusted",
        profile=profile,
    )

    def mark(target: F) -> F:
        setattr(target, _MARK, _build(target, name or target.__name__, "change", "high", template))
        return target

    return mark
