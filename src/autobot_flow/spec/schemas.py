"""Offline JSON Schema checks for action arguments. The only module that imports ``jsonschema``.

Only a small keyword set is supported; anything else is ``E_SCHEMA``. Every keyword value is
checked here (type, range, shape) before ``jsonschema`` ever sees the schema, and ``jsonschema``
(Draft 2020-12, empty registry, no format checking) does the final validation.

Supported keywords
    types and objects  ``type`` (a name, or a nonempty list of unique names), ``properties``,
                       ``required``, ``additionalProperties`` (boolean or schema),
                       ``minProperties``, ``maxProperties``
    arrays             ``items`` (a schema), ``prefixItems``, ``minItems``, ``maxItems``
    values             ``enum``, ``const``, ``anyOf``, ``minLength``, ``maxLength``, ``minimum``,
                       ``maximum``, ``exclusiveMinimum``, ``exclusiveMaximum``
    descriptions       ``format`` (never checked), ``title``, ``description``, ``default``,
                       ``examples``
    root only          ``$schema`` (exactly the Draft 2020-12 address) and ``$defs``
    references         ``$ref`` exactly ``#/$defs/<name>`` with name ``[A-Za-z0-9_.-]{1,64}``
Boolean schemas are allowed. A word is a keyword only where a schema is expected: property names,
``$defs`` names and data under ``const``, ``enum``, ``default`` and ``examples`` are never read as
keywords. Every ``$defs`` entry is checked even if unused; reference cycles are errors.

Work limits (checked before ``jsonschema`` runs; nothing relies on a timeout)
    schema:  ``MAX_SCHEMA_BYTES`` canonical bytes, ``MAX_SCHEMA_NODES`` JSON nodes, and
             ``MAX_EXPANDED`` weight after every reference is expanded (each use counts).
    value:   ``MAX_VALUE_BYTES`` canonical bytes, ``MAX_VALUE_NODES`` nodes, nesting 64.
    both:    expanded schema weight times value units must not exceed ``MAX_WORK``.
Schema weight counts one per keyword that does work, plus the length of ``required``, ``type``
lists, ``properties`` and ``prefixItems``, plus every node and 1/256 per character of ``enum`` and
``const`` data. Value units count one per node plus 1/256 per character of each text and key.
Over-limit schemas give ``E_SCHEMA``; over-limit values or combinations give ``E_VALUE``, as one
top-level problem with an empty path, never as an ordinary failure an ``anyOf`` could discard.

Results are tuples of ``Problem``; an empty tuple means success. Messages name a rule or a limit
and never include schema or value text: only allowed keywords, list positions and the
placeholders ``<key>`` and ``<keyword>`` appear in paths (JSON Pointer style).
"""

from __future__ import annotations

import re
from typing import Any, cast

from jsonschema import Draft202012Validator
from jsonschema.validators import validator_for
from referencing import Registry

from autobot_flow.spec.values import FlowError, JsonValue, Problem, canonical_json

__all__ = [
    "MAX_EXPANDED",
    "MAX_SCHEMA_BYTES",
    "MAX_SCHEMA_NODES",
    "MAX_VALUE_BYTES",
    "MAX_VALUE_NODES",
    "MAX_WORK",
    "argument_problems",
    "check_schema",
    "validate",
]

DRAFT_URI = "https://json-schema.org/draft/2020-12/schema"
MAX_SCHEMA_BYTES = 65_536
MAX_SCHEMA_NODES = 4_000
MAX_EXPANDED = 5_000
MAX_VALUE_BYTES = 262_144
MAX_VALUE_NODES = 10_000
MAX_WORK = 100_000
_MAX_COUNT = 2**31 - 1

_TYPES = frozenset({"null", "boolean", "object", "array", "number", "integer", "string"})
_COUNTS = frozenset(
    {"minProperties", "maxProperties", "minItems", "maxItems", "minLength", "maxLength"}
)
_NUMBERS = frozenset({"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"})
_TEXT = frozenset({"format", "title", "description"})
_ROOT_ONLY = frozenset({"$schema", "$defs"})
_KEYWORDS = (
    _COUNTS
    | _NUMBERS
    | _TEXT
    | _ROOT_ONLY
    | {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "prefixItems",
        "enum",
        "const",
        "anyOf",
        "default",
        "examples",
        "$ref",
    }
)
_REF = re.compile(r"#/\$defs/([A-Za-z0-9_.-]{1,64})")


Path = tuple[str | int, ...]
Refs = list[tuple[Path, str]]


def _problem(path: Path, message: str) -> Problem:
    return Problem("E_SCHEMA", "".join(f"/{part}" for part in path), message)


def _data_weight(value: Any) -> int:
    """Nodes in plain data plus one per 256 characters of text and keys. Iterative."""
    total = 0
    stack = [value]
    while stack:
        item = stack.pop()
        total += 1
        if isinstance(item, str):
            total += len(item) // 256
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            total += sum(len(key) // 256 for key in item)
            stack.extend(item.values())
    return total


def _count_nodes(value: Any, limit: int) -> int:
    """Number of JSON nodes, stopping as soon as ``limit`` is passed."""
    total = 0
    stack = [value]
    while stack and total <= limit:
        item = stack.pop()
        total += 1
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
    return total


class _Scan:
    """Checks every keyword value and adds up the work one pass of a schema costs."""

    def __init__(self) -> None:
        self.problems: list[Problem] = []
        self.defs: dict[str, tuple[int, Refs]] = {}

    def bad(self, path: Path, message: str) -> int:
        self.problems.append(_problem(path, message))
        return 1

    def schema(self, node: Any, path: Path, refs: Refs, *, root: bool = False) -> int:
        if isinstance(node, bool):
            return 1
        if not isinstance(node, dict):
            return self.bad(path, "a schema must be an object or a boolean")
        weight = 0
        for key in sorted(node):
            if key not in _KEYWORDS or (key in _ROOT_ONLY and not root):
                self.bad((*path, "<keyword>"), "keyword is not supported here")
            else:
                weight += self.keyword(key, node[key], (*path, key), refs)
        return weight

    def keyword(self, key: str, value: Any, path: Path, refs: Refs) -> int:
        if key == "properties":
            if not isinstance(value, dict):
                return self.bad(path, "must be an object")
            inner = sum(self.schema(value[name], (*path, "<key>"), refs) for name in sorted(value))
            return 1 + len(value) + inner
        if key in ("additionalProperties", "items"):
            return 1 + self.schema(value, path, refs)
        if key in ("anyOf", "prefixItems"):
            if not isinstance(value, list) or not value:
                return self.bad(path, "must be a nonempty list")
            return (
                1 + len(value) + sum(self.schema(v, (*path, i), refs) for i, v in enumerate(value))
            )
        if key == "$ref":
            match = _REF.fullmatch(value) if isinstance(value, str) else None
            if match is None:
                return self.bad(path, "a reference must be exactly #/$defs/<name>")
            refs.append((path, match.group(1)))
            return 1
        if key == "$defs":
            if not isinstance(value, dict):
                self.bad(path, "must be an object")
                return 0
            for name in sorted(value):
                found: Refs = []
                self.defs[name] = (self.schema(value[name], (*path, "<key>"), found), found)
            return 0
        return self.simple(key, value, path)

    def simple(self, key: str, value: Any, path: Path) -> int:
        if key == "$schema":
            if value != DRAFT_URI:
                self.bad(path, "$schema must be exactly the Draft 2020-12 address")
            return 0
        if key == "type":
            names = [value] if isinstance(value, str) else value
            if not (
                isinstance(names, list)
                and names
                and all(isinstance(n, str) and n in _TYPES for n in names)
                and len(set(names)) == len(names)
            ):
                return self.bad(path, "must be a type name or a nonempty list of unique names")
            return len(names) + (0 if isinstance(value, str) else 1)
        if key == "required":
            if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
                return self.bad(path, "must be a list of text")
            if len(set(value)) != len(value):
                self.bad(path, "names must be unique")
            return 1 + len(value)
        if key in _COUNTS:
            if type(value) is not int or not 0 <= value <= _MAX_COUNT:
                self.bad(path, "must be a whole number from 0 to 2147483647")
            return 1
        if key in _NUMBERS:
            if isinstance(value, bool) or not isinstance(value, int | float):
                self.bad(path, "must be a number")
            return 1
        if key in ("enum", "const"):
            if key == "enum" and not isinstance(value, list):
                return self.bad(path, "must be a list")
            return 1 + _data_weight(value)
        if key in _TEXT and not isinstance(value, str):
            self.bad(path, "must be text")
        if key == "examples" and not isinstance(value, list):
            self.bad(path, "must be a list")
        return 1 if key == "format" else 0  # title, description, default, examples: notes only


def _expand(scan: _Scan, weight: int, refs: Refs) -> tuple[list[Problem], int]:
    """Resolve references, refuse cycles, and total the weight with every use counted."""
    every = [refs, *(inner for _, inner in scan.defs.values())]
    missing = [
        _problem(p, "reference does not resolve") for r in every for p, n in r if n not in scan.defs
    ]
    if missing:
        return missing, 0
    state: dict[str, int] = {}
    total: dict[str, int] = {}
    for start in sorted(scan.defs):
        state.setdefault(start, 1)
        stack = [(start, iter([n for _, n in scan.defs[start][1]]))]
        while stack and total.get(start) is None:
            name, pending = stack[-1]
            child = next(pending, None)
            if child is None:
                stack.pop()
                own, inner = scan.defs[name]
                total[name] = min(MAX_EXPANDED + 1, own + sum(total[n] for _, n in inner))
                state[name] = 2
            elif state.get(child) == 1:
                return [_problem((), "a reference cycle: the schema recurses without end")], 0
            elif child not in state:
                state[child] = 1
                stack.append((child, iter([n for _, n in scan.defs[child][1]])))
    expanded = weight + sum(total[n] for _, n in refs)
    if expanded > MAX_EXPANDED:
        return [_problem((), "schema is too large once references are expanded")], 0
    return [], expanded


def _analyze(schema: Any) -> tuple[list[Problem], int]:
    """Problems with a schema, or (empty list, its expanded weight)."""
    try:
        raw = canonical_json(schema)
    except FlowError as exc:
        return [_problem((), f"schema is not plain JSON: {exc.problems[0].message}")], 0
    if len(raw) > MAX_SCHEMA_BYTES:
        return [_problem((), "schema is too large")], 0
    if _count_nodes(schema, MAX_SCHEMA_NODES) > MAX_SCHEMA_NODES:
        return [_problem((), "schema has too many parts")], 0
    scan = _Scan()
    refs: Refs = []
    weight = scan.schema(schema, (), refs, root=True)
    if scan.problems:
        return sorted(scan.problems, key=lambda p: (p.path, p.message)), 0
    return _expand(scan, weight, refs)


def check_schema(schema: JsonValue) -> tuple[Problem, ...]:
    """Check a schema offline. An empty result means it uses only supported, bounded rules."""
    return tuple(_analyze(schema)[0])


# --- checking a value --------------------------------------------------------------------------


def _value_units(value: Any) -> int:
    """Value units (nodes plus text length / 256), or -1 once ``MAX_VALUE_NODES`` is passed."""
    units = nodes = 0
    stack = [value]
    while stack:
        item = stack.pop()
        nodes += 1
        if nodes > MAX_VALUE_NODES:
            return -1
        units += 1
        if isinstance(item, str):
            units += len(item) // 256
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            units += sum(len(key) // 256 for key in item if isinstance(key, str))
            stack.extend(item.values())
    return units


def _limit(message: str) -> tuple[Problem, ...]:
    return (Problem("E_VALUE", "", message),)


_OPEN_KEYS = (
    "additionalProperties",
    "patternProperties",
    "unevaluatedProperties",
    "allOf",
    "anyOf",
    "oneOf",
    "$ref",
    "if",
)
MAX_PROBLEMS = 8
MAX_PROBLEM = 200


def argument_problems(schema: dict[str, JsonValue], arguments: JsonValue) -> list[str]:
    """List up to 8 short problems with tool arguments. The root is closed unless it's open."""
    checked = schema
    if "properties" in schema and not any(key in schema for key in _OPEN_KEYS):
        checked = {**schema, "additionalProperties": False}
    try:
        cls = validator_for(checked, default=Draft202012Validator)
        cls.check_schema(checked)
        validator = cls(cast(Any, checked), registry=Registry())
        errors = sorted(validator.iter_errors(arguments), key=lambda e: [str(p) for p in e.path])
    except Exception as exc:  # bad schemas and refs that can't be resolved offline
        return [f"(schema): the tool's schema can't be used ({type(exc).__name__})"]
    return [
        f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message}"[:MAX_PROBLEM]
        for e in errors[:MAX_PROBLEMS]
    ]


def validate(schema: JsonValue, value: JsonValue) -> tuple[Problem, ...]:
    """Check ``value`` against ``schema``, offline. An empty result means the value is valid."""
    problems, weight = _analyze(schema)
    if problems:
        return tuple(problems)
    units = _value_units(value)
    if units < 0:
        return _limit("value has too many parts")
    try:
        raw = canonical_json(value)
    except FlowError as exc:
        return exc.problems
    if len(raw) > MAX_VALUE_BYTES:
        return _limit("value is too large")
    if weight * units > MAX_WORK:
        return _limit("schema and value together need too much work")
    try:
        errors = sorted(
            Draft202012Validator(cast(Any, schema), registry=Registry()).iter_errors(value),
            key=lambda e: (
                "/".join(map(str, e.absolute_path)),
                str(e.validator),
                "/".join(map(str, e.absolute_schema_path)),
            ),
        )
    except Exception:  # recursion or engine failures: never show their text
        return (_problem((), "the schema could not be evaluated"),)
    return tuple(
        Problem(
            "E_VALUE",
            "".join(f"/{p}" if isinstance(p, int) else "/<key>" for p in e.absolute_path),
            "the schema allows no value here"
            if e.validator is None
            else f"value breaks rule {e.validator}",
        )
        for e in errors
    )
