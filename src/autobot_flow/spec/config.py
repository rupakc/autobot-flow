"""Workflow configuration: strict YAML reading and the typed ``WorkflowConfig``.

PyYAML follows YAML 1.1, which silently reads ``1:30`` as 90, ``010`` as 8, ``NO`` as false and
``2026-11-30`` as a date. This module reads YAML in two passes. The first checks the parser's
events (so quoted and block text is never mistaken for syntax) and rejects every form whose
meaning is unclear; the second builds the values with PyYAML's safe loader.

Before parsing, raw U+0085, U+2028, U+2029, a CR not followed by LF, other control characters
(except tab and LF) and bidirectional controls are rejected, so a comment can never hide a line
break. Escapes inside double quotes are still fine in free text, but never in a key. Settings that
take fixed choices (``autonomy``, ``amendments``, ``on_expired``, labels) are compared exactly.

Rejected with ``E_YAML``: unquoted numbers by YAML 1.2 rules too (``09``, ``1e3``, ``0o10``),
floats that would be rounded, unquoted octal, hex, binary, underscore and base-60 numbers, dates and
times, infinity and NaN, merge keys, explicit tags, anchors and aliases, directives, several
documents, invalid Unicode, nesting over 64 levels and integers over 64 digits. Quote a value to
keep it as text. Booleans follow PyYAML (``yes``, ``no``, ``on``, ``off``, ``true``, ``false``),
but a boolean where text is expected is an ``E_TYPE`` error. Keys must be text (``E_TYPE``) and
may not repeat (``E_YAML_DUPLICATE_KEY``).

Messages carry codes, defined field names, list positions and (for YAML) line numbers only.
Unknown fields and every dictionary key show as ``<unknown>`` or ``<key>``, decided by position.
Errors are raised after the handler that caught the original, so ``__cause__`` and
``__context__`` are both None and no traceback can show a value.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, ValidationError, ValidationInfo, field_validator, model_validator
from yaml.events import (
    AliasEvent,
    CollectionStartEvent,
    DocumentStartEvent,
    Event,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
)

from autobot_flow.spec.knowledge import MAX_SOURCES, KnowledgeSource
from autobot_flow.spec.mcp import SERVER_NAME, McpServer
from autobot_flow.spec.sandbox import SandboxConfig
from autobot_flow.spec.values import (
    MAX_DEPTH,
    MAX_INT_DIGITS,
    Budget,
    FlowError,
    FrozenModel,
    JsonValue,
    PathPart,
    Problem,
    float_is_exact,
    flow_value_error,
    join_path,
    problems_from_validation,
)

__all__ = [
    "BUILTIN_LABELS",
    "MAX_CONFIG_BYTES",
    "Budget",
    "Verification",
    "WorkflowConfig",
    "load_config",
    "load_yaml",
]

MAX_CONFIG_BYTES = 1_048_576
BUILTIN_LABELS = ("supervised", "semi-autonomous", "fully-autonomous")

_YAML_SUFFIXES = (".yaml", ".yml")
_PROSE_SUFFIXES = (".md", ".txt")
_BOM = b"\xef\xbb\xbf"
_SURROGATE = re.compile("[\ud800-\udfff]")
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_HIDDEN_CLASS = (
    "\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
)
_HIDDEN = re.compile(f"[{_HIDDEN_CLASS}]|\r(?!\n)")
_HIDDEN_IN_KEY = re.compile(f"[{_HIDDEN_CLASS}\r]")
_YAML_12_NUMBER = re.compile(
    r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|0o[0-7]+|0x[0-9a-fA-F]+"
)
_PLAIN_INT = re.compile(rf"[-+]?(?:0|[1-9][0-9]{{0,{MAX_INT_DIGITS - 1}}})")
_PLAIN_FLOAT = re.compile(r"[-+]?(?:0|[1-9][0-9]*)?\.[0-9]+(?:[eE][-+][0-9]+)?")
_MONEY = re.compile(r"[0-9]{1,30}(?:\.[0-9]{1,30})?")
_TAG = "tag:yaml.org,2002:"


# --- reading files -----------------------------------------------------------------------------


def _fail(code: str, message: str, path: str = "") -> FlowError:
    return FlowError((Problem(code, path, message),))


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _read_text(path: Path, bad_text_code: str) -> str:
    """Read a regular UTF-8 file of at most ``MAX_CONFIG_BYTES``; drop one leading BOM.

    Hidden line breaks and direction controls are rejected here, before any parser sees the text.
    Errors are raised outside every handler, so they carry no cause or context.
    """
    problem: Problem | None = None
    data = b""
    try:
        if stat.S_ISREG(path.stat().st_mode):
            with path.open("rb") as handle:
                data = handle.read(MAX_CONFIG_BYTES + 1)
        else:
            problem = Problem("E_CONFIG", "", "the path is not a regular file")
    except (OSError, ValueError):  # ValueError: a NUL byte in the path
        problem = Problem("E_CONFIG", "", "the file cannot be read")
    text = ""
    if problem is None and len(data) > MAX_CONFIG_BYTES:
        problem = Problem("E_CONFIG", "", "the file is larger than 1 MiB")
    if problem is None and data.startswith(_BOM):
        data = data[len(_BOM) :]
        if data.startswith(_BOM):
            problem = Problem(
                bad_text_code, "", "the file starts with more than one byte-order mark"
            )
    if problem is None:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            problem = Problem(bad_text_code, "", "the file is not valid UTF-8")
    if problem is None:
        hidden = _HIDDEN.search(text)
        if hidden is not None:
            line = _line_of(text, hidden.start())
            message = f"hidden line break, control or direction character (line {line})"
            problem = Problem(bad_text_code, "", message)
    if problem is not None:
        raise FlowError((problem,))
    return text


# --- strict YAML -------------------------------------------------------------------------------


class _Loader(yaml.SafeLoader):
    """PyYAML's safe loader; the strict checks run over its events before it builds values."""


@dataclass
class _Frame:
    """One open mapping or list while the events are checked."""

    is_map: bool
    seen: set[str] = field(default_factory=set)
    key: str | None = None
    index: int = 0


def _where(frames: list[_Frame]) -> tuple[PathPart, ...]:
    """Where the value being read sits: list positions and ``<key>`` for each mapping level."""
    parts: list[PathPart] = []
    for frame in frames:
        if not frame.is_map:
            parts.append(frame.index)
        elif frame.key is not None:
            parts.append("<key>")
    return tuple(parts)


def _line(mark: Any) -> int:
    return int(mark.line) + 1


def _problem(event: Event, code: str, message: str, frames: list[_Frame]) -> FlowError:
    return _fail(code, f"{message} (line {_line(event.start_mark)})", join_path(_where(frames)))


def _check_scalar(loader: _Loader, event: ScalarEvent, frames: list[_Frame]) -> bool:
    """Reject unclear scalars. Returns True if the scalar is text."""
    if _SURROGATE.search(event.value):
        raise _problem(event, "E_YAML", "text is not valid Unicode", frames)
    if not event.implicit[0]:  # quoted and block scalars are always text
        return True
    tag = loader.resolve(yaml.ScalarNode, event.value, event.implicit)  # type: ignore[no-untyped-call]
    if tag == _TAG + "str":
        if _YAML_12_NUMBER.fullmatch(event.value):
            message = "unclear number (a number in YAML 1.2): write a plain decimal or quote it"
            raise _problem(event, "E_YAML", message, frames)
        return True
    if tag == _TAG + "int":
        if not _PLAIN_INT.fullmatch(event.value):
            message = "unclear integer: write a plain decimal of at most 64 digits, or quote it"
            raise _problem(event, "E_YAML", message, frames)
    elif tag == _TAG + "float":
        if not _PLAIN_FLOAT.fullmatch(event.value) or not float_is_exact(event.value):
            message = "unclear number: write a plain decimal that is stored exactly, or quote it"
            raise _problem(event, "E_YAML", message, frames)
    elif tag not in (_TAG + "bool", _TAG + "null"):
        raise _problem(event, "E_YAML", "unclear value (date, time or special): quote it", frames)
    return False


def _finish_value(frames: list[_Frame]) -> None:
    """A value is complete: its mapping wants a key next, its list the next item."""
    if frames:
        top = frames[-1]
        if top.is_map:
            top.key = None
        else:
            top.index += 1


def _check_node(
    loader: _Loader, event: ScalarEvent | CollectionStartEvent, frames: list[_Frame]
) -> None:
    if event.anchor is not None:
        raise _problem(event, "E_YAML", "anchors are not allowed", frames)
    if event.tag is not None:
        raise _problem(event, "E_YAML", "explicit tags are not allowed", frames)
    is_text = _check_scalar(loader, event, frames) if isinstance(event, ScalarEvent) else False
    top = frames[-1] if frames else None
    if top is not None and top.is_map and top.key is None:  # this node is a mapping key
        if not isinstance(event, ScalarEvent) or not is_text:
            raise _problem(event, "E_TYPE", "mapping keys must be text", frames)
        if event.value in top.seen:
            path = join_path((*_where(frames), "<key>"))
            message = f"duplicate key (line {_line(event.start_mark)})"
            raise _fail("E_YAML_DUPLICATE_KEY", message, path)
        if _HIDDEN_IN_KEY.search(event.value):
            raise _problem(event, "E_YAML", "a key contains a hidden control character", frames)
        top.seen.add(event.value)
        top.key = event.value
    elif isinstance(event, CollectionStartEvent):
        if len(frames) >= MAX_DEPTH:
            raise _problem(event, "E_YAML", "nested too deeply", frames)
        frames.append(_Frame(is_map=isinstance(event, MappingStartEvent)))
    else:
        _finish_value(frames)


def _check_events(loader: _Loader) -> None:
    """Walk the parser's events and reject everything whose meaning is unclear."""
    frames: list[_Frame] = []
    documents = 0
    while loader.check_event():
        event = loader.get_event()  # type: ignore[no-untyped-call]
        if isinstance(event, DocumentStartEvent):
            documents += 1
            if documents > 1 or event.version is not None or event.tags:
                raise _problem(
                    event, "E_YAML", "directives and several documents are not allowed", frames
                )
        elif isinstance(event, AliasEvent):
            raise _problem(event, "E_YAML", "aliases are not allowed", frames)
        elif isinstance(event, MappingEndEvent | SequenceEndEvent):
            frames.pop()
            _finish_value(frames)
        elif isinstance(event, ScalarEvent | CollectionStartEvent):
            _check_node(loader, event, frames)


def _parse_yaml(text: str) -> JsonValue:
    problem: Problem | None = None
    loaded: JsonValue = None
    try:
        _check_events(_Loader(text))
        loaded = yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {_line(mark)})" if mark is not None else ""
        problem = Problem("E_YAML", "", "invalid YAML" + where)
    except (ValueError, OverflowError, RecursionError):
        problem = Problem("E_YAML", "", "the YAML could not be read")
    if problem is not None:
        raise FlowError((problem,))
    return loaded


def load_yaml(path: Path) -> JsonValue:
    """Read one YAML document strictly (see the module notes); the result is plain JSON data."""
    return _parse_yaml(_read_text(path, "E_YAML"))


# --- the config model --------------------------------------------------------------------------


def _check_text(value: str) -> str:
    if not value.strip():
        raise flow_value_error("must not be empty")
    if _CONTROL.search(value):
        raise flow_value_error("must not contain control characters")
    return value


class Verification(FrozenModel):
    """How outputs are verified. Model-only checks stay off unless the user turns them on."""

    allow_model_checks: bool = False


class WorkflowConfig(FrozenModel):
    """A workflow description. Only ``goal`` is required.

    ``reads``, ``rules`` and ``labels`` stay plain JSON values until the policy types exist.
    """

    version: int = 1
    name: str = "workflow"
    goal: str
    inputs: dict[str, str] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)
    evaluation: list[str] = Field(default_factory=list)
    autonomy: str = "semi-autonomous"
    labels: dict[str, dict[str, JsonValue]] = Field(default_factory=dict)
    budget: Budget = Field(default_factory=Budget)
    models: dict[str, str] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    reads: list[JsonValue] = Field(default_factory=list)
    rules: list[JsonValue] = Field(default_factory=list)
    verification: Verification = Field(default_factory=Verification)
    amendments: str = "auto"
    on_expired: str = "warn"
    scenarios: list[str] = Field(default_factory=list)
    mcp: dict[str, McpServer] = Field(default_factory=dict)
    knowledge: list[KnowledgeSource] = Field(default_factory=list)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)

    @field_validator("version")
    @classmethod
    def _version_is_one(cls, value: int) -> int:
        if value != 1:
            raise flow_value_error("only version 1 is supported")
        return value

    @field_validator("name", "goal")
    @classmethod
    def _text_is_not_blank(cls, value: str) -> str:
        return _check_text(value)

    @field_validator("amendments")
    @classmethod
    def _amendments_choice(cls, value: str) -> str:
        if value not in ("auto", "ask"):
            raise flow_value_error("must be auto or ask")
        return value

    @field_validator("on_expired")
    @classmethod
    def _on_expired_choice(cls, value: str) -> str:
        if value not in ("warn", "stop"):
            raise flow_value_error("must be warn or stop")
        return value

    @field_validator("budget", mode="before")
    @classmethod
    def _money_from_config(cls, value: object, info: ValidationInfo) -> object:
        """In a config mapping, ``usd`` may be an integer or a quoted decimal, never a float.

        Only for config data (python mode). Saved JSON keeps its own rule: money is decimal text.
        """
        if info.mode != "python" or not isinstance(value, dict) or "usd" not in value:
            return value
        usd = value["usd"]
        if type(usd) is int:
            return {**value, "usd": Decimal(usd)}
        if isinstance(usd, str):
            if not _MONEY.fullmatch(usd):
                raise flow_value_error('must be a non-negative decimal such as 5 or "0.10"', "usd")
            return {**value, "usd": Decimal(usd)}
        return value

    @field_validator("mcp")
    @classmethod
    def _server_names(cls, value: dict[str, McpServer]) -> dict[str, McpServer]:
        if not all(SERVER_NAME.fullmatch(name) for name in value):
            raise flow_value_error("names are lower-case letters, digits, _ and -", "<key>")
        return value

    @field_validator("knowledge")
    @classmethod
    def _sources(cls, value: list[KnowledgeSource]) -> list[KnowledgeSource]:
        if len(value) > MAX_SOURCES:
            raise flow_value_error(f"at most {MAX_SOURCES} sources")
        if len({source.name for source in value}) != len(value):
            raise flow_value_error("source names must be unique")
        return value

    @model_validator(mode="after")
    def _autonomy_is_known(self) -> WorkflowConfig:
        for name in self.labels:
            if name in BUILTIN_LABELS:
                raise flow_value_error("a built-in label cannot be redefined", "labels", "<key>")
        if self.autonomy not in BUILTIN_LABELS and self.autonomy not in self.labels:
            raise flow_value_error("must be a built-in label or defined in labels", "autonomy")
        return self


def _read_prose(path: Path) -> str:
    text = _read_text(path, "E_CONFIG").replace("\r\n", "\n").strip()
    if not text:
        raise _fail("E_CONFIG", "the file is empty")
    return text


def load_config(path: Path) -> WorkflowConfig:
    """Load ``autobot.yaml`` (or ``.yml``), or a ``.md``/``.txt`` file whose prose is the goal."""
    suffix = path.suffix.lower()
    raw: dict[str, JsonValue]
    if suffix in _PROSE_SUFFIXES:
        raw = {"goal": _read_prose(path)}
    elif suffix in _YAML_SUFFIXES:
        loaded = load_yaml(path)
        if loaded is None:
            raise _fail("E_CONFIG", "the file has no content")
        if not isinstance(loaded, dict):
            raise _fail("E_TYPE", "the top level must be a mapping")
        raw = loaded
    else:
        raise _fail("E_CONFIG", "unsupported file type: use .yaml, .yml, .md or .txt")
    folder = Path(os.path.abspath(path)).parent.name or "workflow"
    problems: tuple[Problem, ...] = ()
    config: WorkflowConfig | None = None
    try:
        config = WorkflowConfig.model_validate({"name": folder, **raw})
    except ValidationError as exc:
        problems = problems_from_validation(exc, model=WorkflowConfig)
    if config is None:
        raise FlowError(problems)
    return config
