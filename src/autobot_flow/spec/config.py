"""Workflow configuration: strict YAML reading and the typed ``WorkflowConfig``.

PyYAML follows YAML 1.1, which silently reads ``1:30`` as 90, ``010`` as 8, ``NO`` as false and
``2026-11-30`` as a date. This module reads YAML in two passes. The first checks the parser's
events (so quoted and block text is never mistaken for syntax) and rejects every form whose
meaning is unclear; the second builds the values with PyYAML's safe loader.

Rejected with ``E_YAML``: unquoted octal, hex, binary, underscore and base-60 numbers, dates and
times, infinity and NaN, merge keys, explicit tags, anchors and aliases, directives, several
documents, invalid Unicode, nesting over 64 levels and integers over 64 digits. Quote a value to
keep it as text. Booleans follow PyYAML (``yes``, ``no``, ``on``, ``off``, ``true``, ``false``),
but a boolean where text is expected is an ``E_TYPE`` error. Keys must be text (``E_TYPE``) and
may not repeat (``E_YAML_DUPLICATE_KEY``).

Messages carry codes and field paths only, never config values, and errors are raised without a
chained cause so no traceback can show a value either. Key names are part of paths.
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
from pydantic import Field, ValidationError, field_validator, model_validator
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

from autobot_flow.spec.values import (
    MAX_DEPTH,
    MAX_INT_DIGITS,
    Budget,
    FlowError,
    FrozenModel,
    JsonValue,
    PathPart,
    Problem,
    float_in_range,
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
_PLAIN_INT = re.compile(rf"[-+]?(?:0|[1-9][0-9]{{0,{MAX_INT_DIGITS - 1}}})")
_PLAIN_FLOAT = re.compile(r"[-+]?(?:0|[1-9][0-9]*)?\.[0-9]+(?:[eE][-+][0-9]+)?")
_MONEY = re.compile(r"[0-9]{1,30}(?:\.[0-9]{1,30})?")
_TAG = "tag:yaml.org,2002:"


# --- reading files -----------------------------------------------------------------------------


def _fail(code: str, message: str, path: str = "") -> FlowError:
    return FlowError((Problem(code, path, message),))


def _read_text(path: Path, bad_text_code: str) -> str:
    """Read a regular UTF-8 file of at most ``MAX_CONFIG_BYTES``; drop one leading BOM."""
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise _fail("E_CONFIG", "the path is not a regular file")
        with path.open("rb") as handle:
            data = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        raise _fail("E_CONFIG", "the file cannot be read") from None
    if len(data) > MAX_CONFIG_BYTES:
        raise _fail("E_CONFIG", "the file is larger than 1 MiB")
    if data.startswith(_BOM):
        data = data[len(_BOM) :]
        if data.startswith(_BOM):
            raise _fail(bad_text_code, "the file starts with more than one byte-order mark")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise _fail(bad_text_code, "the file is not valid UTF-8") from None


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
    """The path of the value being read: list indexes and the keys of mappings mid-value."""
    parts: list[PathPart] = []
    for frame in frames:
        if not frame.is_map:
            parts.append(frame.index)
        elif frame.key is not None:
            parts.append(frame.key)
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
        return True
    if tag == _TAG + "int":
        if not _PLAIN_INT.fullmatch(event.value):
            message = "unclear integer: write a plain decimal of at most 64 digits, or quote it"
            raise _problem(event, "E_YAML", message, frames)
    elif tag == _TAG + "float":
        if not _PLAIN_FLOAT.fullmatch(event.value) or not float_in_range(event.value):
            message = "unclear number: write a plain decimal in range, or quote it"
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
            path = join_path((*_where(frames), event.value))
            message = f"duplicate key (line {_line(event.start_mark)})"
            raise _fail("E_YAML_DUPLICATE_KEY", message, path)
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
    try:
        _check_events(_Loader(text))
        loaded: JsonValue = yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {_line(mark)})" if mark is not None else ""
        raise _fail("E_YAML", "invalid YAML" + where) from None
    except (ValueError, OverflowError, RecursionError):
        raise _fail("E_YAML", "the YAML could not be read") from None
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
    labels: dict[str, JsonValue] = Field(default_factory=dict)
    budget: Budget = Field(default_factory=Budget)
    models: dict[str, str] = Field(default_factory=dict)
    reads: list[JsonValue] = Field(default_factory=list)
    rules: list[JsonValue] = Field(default_factory=list)
    verification: Verification = Field(default_factory=Verification)
    amendments: str = "auto"
    on_expired: str = "warn"
    scenarios: list[str] = Field(default_factory=list)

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
    def _money_from_config(cls, value: object) -> object:
        """In a config mapping, ``usd`` may be an integer or a quoted decimal, never a float."""
        if not isinstance(value, dict) or "usd" not in value:
            return value
        usd = value["usd"]
        if type(usd) is int:
            return {**value, "usd": Decimal(usd)}
        if isinstance(usd, str):
            if not _MONEY.fullmatch(usd):
                raise flow_value_error('must be a non-negative decimal such as 5 or "0.10"', "usd")
            return {**value, "usd": Decimal(usd)}
        return value

    @model_validator(mode="after")
    def _autonomy_is_known(self) -> WorkflowConfig:
        for name in self.labels:
            if name in BUILTIN_LABELS:
                raise flow_value_error("a built-in label cannot be redefined", "labels", name)
        if self.autonomy not in BUILTIN_LABELS and self.autonomy not in self.labels:
            raise flow_value_error("must be a built-in label or defined in labels", "autonomy")
        return self


def _read_prose(path: Path) -> str:
    text = _read_text(path, "E_CONFIG").strip()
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
    try:
        return WorkflowConfig.model_validate({"name": folder, **raw})
    except ValidationError as exc:
        raise FlowError(problems_from_validation(exc)) from None
