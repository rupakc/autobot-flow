"""Offline JSON Schema checks (Draft 2020-12). The only module that imports ``jsonschema``.

Safety rules, all enforced before any value is checked:

* Links stay inside the file. Every ``$ref`` and ``$dynamicRef`` must be text starting with ``#``
  and must resolve; ``$id`` is rejected; ``$schema`` must be exactly the Draft 2020-12 address.
  Keywords count only where JSON Schema reads them: a property *named* ``$ref``, or data under
  ``const``, ``enum``, ``default`` or ``examples``, is not a link. A schema that only a ``$ref``
  can reach is checked like any other. Checking always uses an empty ``referencing`` registry,
  so nothing is ever fetched.
* Recursion is allowed only if it looks deeper into the value (a tree of ``properties`` or
  ``items``). A loop that does not (``{"$ref": "#"}``), a chain of references deeper than
  ``MAX_CHAIN``, or a schema whose references expand past ``MAX_EXPANSION`` is rejected.
* Regular expressions use Python's backtracking engine, so a slow ``pattern`` could hang a check.
  A pattern must compile, be at most ``MAX_PATTERN_LENGTH`` characters, and avoid group repeats
  (except ``?``), look-arounds, back-references, inline flags and more than ``MAX_REPEATS``
  repeating quantifiers. Text longer than ``MAX_PATTERN_INPUT`` is never matched; it counts as a
  violation. Remaining limit: a permitted pattern with three quantifiers can still need
  roughly cubic time in the (capped) text length, which measured in tenths of a second.

Results are tuples of ``Problem``; an empty tuple means the check passed. Schema problems use code
``E_SCHEMA`` and a JSON Pointer path into the schema; a value that breaks the schema is ``E_VALUE``
with a JSON Pointer path into the value. Messages name the rule that failed and never the value.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from autobot_flow.spec.values import FlowError, JsonValue, Problem, canonical_json

__all__ = [
    "MAX_CHAIN",
    "MAX_EXPANSION",
    "MAX_PATTERN_INPUT",
    "MAX_PATTERN_LENGTH",
    "MAX_REPEATS",
    "check_schema",
    "validate",
]

DRAFT_URI = "https://json-schema.org/draft/2020-12/schema"
MAX_CHAIN = 64
MAX_EXPANSION = 10_000
MAX_PATTERN_LENGTH = 256
MAX_PATTERN_INPUT = 256
MAX_REPEATS = 3

# Keywords whose value is a schema (or schemas) applied to the SAME value, and ones that look at
# parts of the value. Only the first group can loop forever without progress.
_SAME_ONE = ("not", "if", "then", "else")
_SAME_LIST = ("allOf", "anyOf", "oneOf")
_SAME_MAP = ("dependentSchemas",)
_DEEPER_ONE = (
    "additionalProperties",
    "items",
    "contains",
    "propertyNames",
    "unevaluatedItems",
    "unevaluatedProperties",
    "contentSchema",
)
_DEEPER_LIST = ("prefixItems",)
_DEEPER_MAP = ("properties", "patternProperties")
_DEFS = "$defs"  # reachable only through a reference


def _problem(path: str, message: str) -> Problem:
    return Problem("E_SCHEMA", path, message)


def _pointer(parts: Any) -> str:
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


# --- regular expressions -----------------------------------------------------------------------

_BRACE = re.compile(r"\{(\d*)(,(\d*))?\}")


def _pattern_risk(pattern: str) -> str | None:
    """Why a regular expression is refused, or None if it is acceptable."""
    if len(pattern) > MAX_PATTERN_LENGTH:
        return "pattern is too long"
    try:
        re.compile(pattern)
    except (re.error, OverflowError, RecursionError):
        return "pattern is not a valid regular expression"
    repeats = 0
    i = 0
    after_group = False
    while i < len(pattern):
        ch = pattern[i]
        was_group, after_group = after_group, False
        if ch == "\\":
            if pattern[i + 1] in "123456789":
                return "pattern uses a back-reference"
            i += 2
        elif ch == "[":
            i += 2 if pattern[i + 1 : i + 2] != "^" else 3
            while pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1
        elif ch == "(":
            if pattern.startswith("(?:", i):
                i += 3
            elif pattern.startswith("(?", i):
                return "pattern uses look-arounds, named groups, flags or comments"
            else:
                i += 1
        elif ch == ")":
            after_group = True
            i += 1
        elif ch in "*+?" or (ch == "{" and _is_repeat(pattern, i)):
            if was_group and ch != "?":
                return "pattern repeats a group"
            width = 1
            if ch == "{":
                match = _BRACE.match(pattern, i)
                assert match is not None
                width = match.end() - i
                if match.group(2) is None:  # {m}: exact, so no extra choices
                    i += width
                    continue
            repeats += 1
            i += width
            if pattern[i : i + 1] in ("?", "+"):  # lazy or possessive suffix
                i += 1
        else:
            i += 1
    if repeats > MAX_REPEATS:
        return "pattern has too many repeating parts"
    return None


def _is_repeat(pattern: str, i: int) -> bool:
    match = _BRACE.match(pattern, i)
    return match is not None and (match.group(1) != "" or match.group(2) is not None)


class _TooLong(ValidationError):
    """Text was too long to match against a pattern."""


def _pattern(validator: Any, pattern: str, instance: Any, schema: Any) -> Iterator[ValidationError]:
    if not validator.is_type(instance, "string"):
        return
    if len(instance) > MAX_PATTERN_INPUT:
        yield _TooLong("too long")
    elif re.search(pattern, instance) is None:
        yield ValidationError("no match")


_Validator = validators.extend(Draft202012Validator, {"pattern": _pattern})  # type: ignore[no-untyped-call]
_META = Draft202012Validator(Draft202012Validator.META_SCHEMA, registry=Registry())


# --- checking a schema -------------------------------------------------------------------------


def _meta_problems(node: Any, prefix: str) -> list[Problem]:
    try:
        found = sorted(
            _META.iter_errors(node),
            key=lambda e: (_pointer(e.absolute_path), str(e.validator)),
        )
    except RecursionError:  # only if the caller is already very deep in the stack
        return [_problem(prefix, "schema is too complex to check")]
    return [
        _problem(prefix + _pointer(e.absolute_path), f"schema breaks rule {e.validator}")
        for e in found
    ]


class _Walk:
    """Explores every schema reachable from the root, in keywords or through references."""

    def __init__(self, root: Any) -> None:
        self.root = root
        self.problems: list[Problem] = []
        self.paths: dict[int, str] = {}
        self.edges: dict[int, list[int]] = {}
        self.dynamic: dict[str, list[int]] = {}
        self.dynamic_refs: list[tuple[int, str]] = []
        self._stack: list[tuple[dict[str, Any], str]] = []
        self._refs: list[tuple[dict[str, Any], str, str]] = []
        self._resolver: Any = None
        self._resolver_failed = False

    def run(self) -> list[Problem]:
        if isinstance(self.root, dict):
            self._stack.append((self.root, ""))
        while self._stack or self._refs:
            while self._stack:
                self._visit(*self._stack.pop())
            if self._refs:
                self._follow(*self._refs.pop(0))
        for source, ref in self.dynamic_refs:
            for target in self.dynamic.get(ref[1:], ()):
                self.edges.setdefault(source, []).append(target)
        return self.problems

    def _visit(self, node: dict[str, Any], path: str) -> None:
        if id(node) in self.paths:
            return
        self.paths[id(node)] = path
        if "$id" in node:
            self.problems.append(_problem(path + "/$id", "$id is not allowed: links stay inside"))
        if "$schema" in node and node["$schema"] != DRAFT_URI:
            self.problems.append(_problem(path + "/$schema", "$schema must be Draft 2020-12"))
        for keyword in ("$ref", "$dynamicRef"):
            if keyword in node:
                ref = node[keyword]
                if not ref.startswith("#"):
                    self.problems.append(_problem(f"{path}/{keyword}", "links must start with #"))
                else:
                    self._refs.append((node, keyword, f"{path}/{keyword}"))
        if "$dynamicAnchor" in node:
            self.dynamic.setdefault(node["$dynamicAnchor"], []).append(id(node))
        if "pattern" in node:
            self._check_pattern(node["pattern"], path + "/pattern")
        for key in node.get("patternProperties", {}):
            self._check_pattern(key, f"{path}/patternProperties/{_pointer([key])[1:]}")
        self._push_children(node, path)

    def _check_pattern(self, pattern: str, path: str) -> None:
        risk = _pattern_risk(pattern)
        if risk is not None:
            self.problems.append(_problem(path, risk))

    def _push_children(self, node: dict[str, Any], path: str) -> None:
        for keyword in _SAME_ONE + _DEEPER_ONE:
            if keyword in node:
                self._child(node, node[keyword], f"{path}/{keyword}", keyword in _SAME_ONE)
        for keyword in _SAME_LIST + _DEEPER_LIST:
            for index, item in enumerate(node.get(keyword, ())):
                self._child(node, item, f"{path}/{keyword}/{index}", keyword in _SAME_LIST)
        for keyword in _SAME_MAP + _DEEPER_MAP + (_DEFS,):
            for name, item in node.get(keyword, {}).items():
                where = f"{path}/{keyword}{_pointer([name])}"
                self._child(node, item, where, keyword in _SAME_MAP)

    def _child(self, parent: dict[str, Any], child: Any, path: str, same: bool) -> None:
        if not isinstance(child, dict):
            return
        self._stack.append((child, path))
        if same:
            self.edges.setdefault(id(parent), []).append(id(child))

    def _lookup(self, ref: str) -> Any:
        """The schema a reference points at; None if it does not resolve."""
        try:
            if self._resolver is None and not self._resolver_failed:
                resource = Resource.from_contents(self.root, default_specification=DRAFT202012)
                self._resolver = Registry().resolver_with_root(resource)
            return self._resolver.lookup(ref).contents
        except Exception:  # unresolvable, odd ids, anything: the link is refused
            self._resolver_failed = True
            return None

    def _follow(self, node: dict[str, Any], keyword: str, path: str) -> None:
        ref = node[keyword]
        if keyword == "$dynamicRef":
            self.dynamic_refs.append((id(node), ref))
        target = self._lookup(ref) if not self._resolver_failed else None
        if target is None:
            self.problems.append(_problem(path, "reference does not resolve inside this file"))
        elif isinstance(target, dict):
            if id(target) not in self.paths:
                bad = _meta_problems(target, ref)
                if bad:
                    self.problems.extend(bad)
                    return
                self._stack.append((target, ref))
            self.edges.setdefault(id(node), []).append(id(target))
        elif not isinstance(target, bool):
            self.problems.extend(_meta_problems(target, ref))


def _graph_problems(walk: _Walk) -> list[Problem]:
    """Reject loops that never look deeper into the value, and runaway expansion."""
    color: dict[int, int] = {}
    size: dict[int, int] = {}
    height: dict[int, int] = {}
    for start in walk.paths:
        if start in color:
            continue
        color[start] = 1
        stack = [(start, iter(walk.edges.get(start, ())))]
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                stack.pop()
                kids = walk.edges.get(node, ())
                size[node] = min(MAX_EXPANSION, 1 + sum(size[k] for k in kids))
                height[node] = 1 + max((height[k] for k in kids), default=0)
                color[node] = 2
            elif color.get(child) == 1:
                message = "schema recurses without looking deeper into the value"
                return [_problem(walk.paths[child], message)]
            elif child not in color:
                color[child] = 1
                stack.append((child, iter(walk.edges.get(child, ()))))
    out: list[Problem] = []
    for node, path in walk.paths.items():
        if height[node] > MAX_CHAIN:
            out.append(_problem(path, "references are chained too deeply"))
            break
    for node, path in walk.paths.items():
        if size[node] >= MAX_EXPANSION:
            out.append(_problem(path, "schema is too large once references are expanded"))
            break
    return out


def check_schema(schema: JsonValue) -> tuple[Problem, ...]:
    """Check a schema offline. An empty result means it is a usable Draft 2020-12 schema."""
    try:
        canonical_json(schema)
    except FlowError as exc:
        return (_problem("", f"schema is not plain JSON: {exc.problems[0].message}"),)
    bad = _meta_problems(schema, "")
    if bad:
        return tuple(bad)
    walk = _Walk(schema)
    problems = walk.run()
    if problems:
        return tuple(problems)
    return tuple(_graph_problems(walk))


# --- checking a value --------------------------------------------------------------------------


def _long_keys(value: Any) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if any(len(key) > MAX_PATTERN_INPUT for key in item):
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def validate(schema: JsonValue, value: JsonValue) -> tuple[Problem, ...]:
    """Check ``value`` against ``schema``, offline. An empty result means the value is valid."""
    problems = check_schema(schema)
    if problems:
        return problems
    try:
        canonical_json(value)
    except FlowError as exc:
        return exc.problems
    if b'"patternProperties"' in canonical_json(schema) and _long_keys(value):
        message = "a property name is too long to check against a pattern"
        return (Problem("E_VALUE", "", message),)
    try:
        errors = sorted(
            _Validator(schema, registry=Registry()).iter_errors(value),
            key=lambda e: (
                _pointer(e.absolute_path),
                str(e.validator),
                _pointer(e.absolute_schema_path),
            ),
        )
    except Exception:  # recursion, resolver or engine failures: never show their text
        return (_problem("", "the schema could not be evaluated"),)
    return tuple(_value_problem(error) for error in errors)


def _value_problem(error: ValidationError) -> Problem:
    path = _pointer(error.absolute_path)
    if isinstance(error, _TooLong):
        return Problem("E_VALUE", path, "text is too long to check against a pattern")
    if error.validator is None:
        return Problem("E_VALUE", path, "the schema allows no value here")
    return Problem("E_VALUE", path, f"value breaks rule {error.validator}")
