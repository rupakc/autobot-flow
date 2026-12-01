"""Offline JSON Schema checks: a small keyword set, hard work limits, no leaked text."""

from __future__ import annotations

import ast
import http.client
import random
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter

from autobot_flow.spec import schemas
from autobot_flow.spec.schemas import check_schema, validate
from autobot_flow.spec.values import JsonValue, Problem

DRAFT = "https://json-schema.org/draft/2020-12/schema"
SECRET = "sk-test-" + "SECRET-123"
SRC = Path(__file__).resolve().parents[3] / "src" / "autobot_flow"


def codes(problems: tuple[Problem, ...]) -> list[str]:
    return [p.code for p in problems]


def run_limited(code: str, seconds: float = 20.0) -> str:
    """Run Python code in a fresh process; a hang fails the test instead of the whole run."""
    try:
        done = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"did not finish within {seconds} seconds")
    assert done.returncode == 0, done.stderr[-600:]
    return done.stdout.strip()


# --- the one module that may import jsonschema ------------------------------------------------


def test_only_schemas_py_imports_jsonschema_or_referencing() -> None:
    importers: set[str] = set()
    for source in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            if any(n.split(".")[0] in ("jsonschema", "referencing") for n in names):
                importers.add(source.relative_to(SRC).as_posix())
    assert importers == {"spec/schemas.py"}


# --- a local server that records every request ------------------------------------------------


class _Recorder(BaseHTTPRequestHandler):
    def _record(self) -> None:
        self.server.hits.append(self.path)  # type: ignore[attr-defined]
        body = b'{"type": "string"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_POST = do_HEAD = do_PUT = _record

    def log_message(self, format: str, *args: object) -> None:
        return


class Server:
    def __init__(self, httpd: ThreadingHTTPServer) -> None:
        self.httpd = httpd
        self.hits: list[str] = httpd.hits  # type: ignore[attr-defined]
        self.url = f"http://127.0.0.1:{httpd.server_address[1]}/remote.json"


@pytest.fixture
def server() -> Iterator[Server]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    httpd.hits = []  # type: ignore[attr-defined]
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield Server(httpd)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_the_test_server_records_requests(server: Server) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", server.httpd.server_address[1], timeout=5)
    conn.request("GET", "/remote.json")
    assert conn.getresponse().status == 200
    conn.close()
    assert server.hits == ["/remote.json"]


REMOTE_CASES: dict[str, Callable[[str], JsonValue]] = {
    "root ref": lambda u: {"$ref": u},
    "ref with fragment": lambda u: {"$ref": u + "#/defs/a"},
    "nested property": lambda u: {"properties": {"a": {"$ref": u}}},
    "items": lambda u: {"items": {"$ref": u}},
    "prefixItems": lambda u: {"prefixItems": [{"type": "string"}, {"$ref": u}]},
    "allOf": lambda u: {"allOf": [{"type": "string"}, {"$ref": u}]},
    "anyOf": lambda u: {"anyOf": [{"$ref": u}]},
    "oneOf": lambda u: {"oneOf": [{"$ref": u}]},
    "not": lambda u: {"not": {"$ref": u}},
    "if-then-else": lambda u: {"if": {"type": "string"}, "then": {"$ref": u}, "else": True},
    "contains": lambda u: {"contains": {"$ref": u}},
    "propertyNames": lambda u: {"propertyNames": {"$ref": u}},
    "patternProperties": lambda u: {"patternProperties": {"^a": {"$ref": u}}},
    "additionalProperties": lambda u: {"additionalProperties": {"$ref": u}},
    "unevaluatedProperties": lambda u: {"unevaluatedProperties": {"$ref": u}},
    "unevaluatedItems": lambda u: {"unevaluatedItems": {"$ref": u}},
    "dependentSchemas": lambda u: {"dependentSchemas": {"a": {"$ref": u}}},
    "contentSchema": lambda u: {"contentSchema": {"$ref": u}},
    "defs referenced": lambda u: {"$defs": {"a": {"$ref": u}}, "$ref": "#/$defs/a"},
    "defs unreferenced": lambda u: {"$defs": {"a": {"$ref": u}}},
    "deep defs": lambda u: {"$defs": {"a": {"$defs": {"b": {"$ref": u}}}}},
    "hidden in unknown keyword": lambda u: {"$ref": "#/x/y", "x": {"y": {"$ref": u}}},
    "hidden in definitions": lambda u: {
        "$ref": "#/definitions/a",
        "definitions": {"a": {"$ref": u}},
    },
    "hidden behind properties": lambda u: {
        "$ref": "#/properties/a",
        "properties": {"a": {"$ref": u}},
    },
    "dynamicRef": lambda u: {"$dynamicRef": u},
    "dynamicRef nested": lambda u: {"properties": {"a": {"$dynamicRef": u}}},
    "dynamicRef with anchor": lambda u: {"$dynamicAnchor": "x", "$dynamicRef": u},
    "$schema": lambda u: {"$schema": u, "type": "string"},
    "$schema nested": lambda u: {"properties": {"a": {"$schema": u}}},
    "$id": lambda u: {"$id": u, "type": "string"},
    "$id nested": lambda u: {"properties": {"a": {"$id": u, "type": "string"}}},
    "$id in defs": lambda u: {"$defs": {"a": {"$id": u}}},
    "$id with ref": lambda u: {"$id": u, "$ref": "#"},
    "protocol-relative": lambda u: {"$ref": "//" + u.split("//")[1]},
    "relative file": lambda u: {"$ref": "remote.json"},
    "file url": lambda u: {"$ref": "file:///etc/hosts"},
    "urn": lambda u: {"$ref": "urn:example:thing"},
    "empty ref": lambda u: {"$ref": ""},
    "not text": lambda u: {"$ref": 5},
    "missing pointer": lambda u: {"$ref": "#/nope"},
    "missing anchor": lambda u: {"$ref": "#nope"},
    "missing def": lambda u: {"$ref": "#/$defs/zzz"},
    "missing def in def": lambda u: {"$defs": {"a": {"$ref": "#/$defs/zzz"}}},
    "hidden id behind ref": lambda u: {
        "definitions": {"A": {"$id": u, "properties": {"p": {"$ref": "#/q"}}, "q": True}},
        "$ref": "#/definitions/A/properties/p",
        "q": False,
    },
}


@pytest.mark.parametrize("name", sorted(REMOTE_CASES))
def test_blocked_links_make_zero_requests(server: Server, name: str) -> None:
    schema = REMOTE_CASES[name](server.url)
    found = check_schema(schema)
    assert found, name
    assert set(codes(found)) == {"E_SCHEMA"}, name
    assert server.hits == []
    for value in (None, "x", {"a": "x"}, ["x", "y"]):
        assert validate(schema, value) == found, name
    assert server.hits == []


def test_data_positions_are_not_links(server: Server) -> None:
    url = server.url
    schema: JsonValue = {
        "$schema": DRAFT,
        "type": "object",
        "properties": {
            "$ref": {"type": "string"},
            "$id": {"type": "integer"},
            "$dynamicRef": {"type": "boolean"},
            "$schema": {"type": "null"},
            "pattern": {"type": "string"},
            "anyOf": {"type": "string"},
            "$defs": {"type": "string"},
            "type": {"type": "string"},
        },
        "$defs": {"$ref": {"type": "string"}, "$id": True, "type": {"enum": [1]}},
        "const": {"$ref": url, "$id": url, "$schema": url},
        "enum": [{"$ref": url}, {"$id": url}],
        "default": {"$ref": url},
        "examples": [{"$ref": url}, {"$dynamicRef": url}],
    }
    assert check_schema(schema) == ()
    assert server.hits == []


def test_property_named_ref_still_validates_data() -> None:
    schema: JsonValue = {"properties": {"$ref": {"type": "string"}}, "required": ["$ref"]}
    assert validate(schema, {"$ref": "x"}) == ()
    (problem,) = validate(schema, {"$ref": 5})
    assert (problem.code, problem.path) == ("E_VALUE", "/<key>")


# --- the supported keywords -------------------------------------------------------------------

SUPPORTED = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "minProperties",
    "maxProperties",
    "items",
    "prefixItems",
    "minItems",
    "maxItems",
    "enum",
    "const",
    "anyOf",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "format",
    "title",
    "description",
    "default",
    "examples",
    "$ref",
    "$schema",
    "$defs",
}
UNSUPPORTED = [
    "$id",
    "$anchor",
    "$dynamicRef",
    "$dynamicAnchor",
    "$vocabulary",
    "$comment",
    "$recursiveRef",
    "$recursiveAnchor",
    "allOf",
    "oneOf",
    "not",
    "if",
    "then",
    "else",
    "dependentSchemas",
    "dependentRequired",
    "dependencies",
    "contains",
    "minContains",
    "maxContains",
    "patternProperties",
    "pattern",
    "propertyNames",
    "unevaluatedItems",
    "unevaluatedProperties",
    "additionalItems",
    "uniqueItems",
    "multipleOf",
    "contentEncoding",
    "contentMediaType",
    "contentSchema",
    "deprecated",
    "readOnly",
    "writeOnly",
    "definitions",
    "id",
    "x-extension",
    "Type",
    "ANYOF",
    "",
]
POSITIONS: dict[str, Callable[[JsonValue], JsonValue]] = {
    "root": lambda s: s,
    "property": lambda s: {"properties": {"a": s}},
    "items": lambda s: {"items": s},
    "prefixItems": lambda s: {"prefixItems": [s]},
    "anyOf": lambda s: {"anyOf": [True, s]},
    "additionalProperties": lambda s: {"additionalProperties": s},
    "def": lambda s: {"$defs": {"a": s}},
    "def used": lambda s: {"$defs": {"a": s}, "$ref": "#/$defs/a"},
    "deep": lambda s: {"properties": {"a": {"items": {"anyOf": [{"properties": {"b": s}}]}}}},
}


@pytest.mark.parametrize("position", sorted(POSITIONS))
@pytest.mark.parametrize("keyword", UNSUPPORTED)
def test_unlisted_keywords_are_refused_everywhere(position: str, keyword: str) -> None:
    schema = POSITIONS[position]({keyword: {"type": "string"}})
    found = check_schema(schema)
    assert found, (position, keyword)
    assert set(codes(found)) == {"E_SCHEMA"}
    assert validate(schema, "x") == found


@pytest.mark.parametrize("position", ["property", "items", "anyOf", "def", "deep"])
@pytest.mark.parametrize("keyword", ["$schema", "$defs"])
def test_root_only_keywords_are_refused_when_nested(position: str, keyword: str) -> None:
    value: JsonValue = DRAFT if keyword == "$schema" else {}
    found = check_schema(POSITIONS[position]({keyword: value}))
    assert found
    assert set(codes(found)) == {"E_SCHEMA"}


def test_removed_keywords_cannot_flip_long_text() -> None:
    # On the old code, "a" * 257 slipped past each of these negative rules.
    long = "a" * 257
    for schema in (
        {"not": {"pattern": "^a"}},
        {"if": {"pattern": "^a"}, "then": False},
        {"oneOf": [{"pattern": "^a"}, True]},
        {"contains": {"pattern": "^a"}, "maxContains": 0},
        {"propertyNames": {"not": {"pattern": "^a"}}},
        {"pattern": "^a"},
    ):
        assert codes(check_schema(schema)) and set(codes(check_schema(schema))) == {"E_SCHEMA"}
        assert validate(schema, long) != ()
        assert validate(schema, [long]) != ()


def test_hidden_id_cannot_change_which_schema_is_checked() -> None:
    schema: JsonValue = {
        "definitions": {
            "A": {
                "$id": "http://example.invalid/a",
                "properties": {"p": {"$ref": "#/q"}},
                "q": True,
            }
        },
        "$ref": "#/definitions/A/properties/p",
        "q": False,
    }
    assert set(codes(check_schema(schema))) == {"E_SCHEMA"}
    assert set(codes(validate(schema, "x"))) == {"E_SCHEMA"}


def test_pattern_scanner_crashes_are_gone() -> None:
    for pattern in ("[\\\\]", "^[^\\\\]+$", "^[\\][]?(a+)+$|]"):
        found = check_schema({"pattern": pattern})
        assert set(codes(found)) == {"E_SCHEMA"}
        assert pattern not in repr(found)


def test_slow_inputs_are_refused_without_hanging() -> None:
    code = """
import time
from autobot_flow.spec.schemas import validate
start = time.monotonic()
deep = None
for _ in range(40):
    deep = {"a": deep}
alt = "(a|aa)" * 42
cases = [
    ({"pattern": "^" + alt + "$"}, "a" * 84 + "!"),
    ({"pattern": "^[\\\\][]?(a+)+$|]"}, "[" + "a" * 40 + "!"),
    ({"properties": {"x": {"$schema": "https://json-schema.org/draft/2020-12/schema",
                           "pattern": "a*a*a*b"}}}, {"x": "a" * 800}),
    ({"allOf": [{"properties": {"a": {"$ref": "#"}}}] * 2}, deep),
    ({"uniqueItems": True}, [{"k": i} for i in range(2000)]),
    ({"required": [{"k": i} for i in range(1500)]}, {}),
]
out = []
for schema, value in cases:
    problems = validate(schema, value)
    out.append(sorted({p.code for p in problems}))
print(out, time.monotonic() - start < 3)
"""
    expected = [["E_SCHEMA"]] * 6
    assert run_limited(code, 30) == f"{expected} True"


# --- $schema, $ref shape and cycles -----------------------------------------------------------


def test_root_schema_keyword_must_be_exactly_draft_2020_12() -> None:
    assert check_schema({"$schema": DRAFT}) == ()
    for bad in (
        DRAFT + "#",
        "http://json-schema.org/draft-07/schema#",
        "https://json-schema.org/draft/2019-09/schema",
        DRAFT + " ",
        DRAFT.upper(),
        "",
        5,
    ):
        found = check_schema({"$schema": bad})
        assert [(p.code, p.path) for p in found] == [("E_SCHEMA", "/$schema")]


def test_nested_schema_keyword_is_refused_even_if_exact() -> None:
    for schema in (
        {"properties": {"x": {"$schema": DRAFT}}},
        {"items": {"$schema": DRAFT}},
        {"$defs": {"a": {"$schema": DRAFT}}},
        {"$schema": DRAFT, "anyOf": [{"$schema": DRAFT}]},
    ):
        assert set(codes(check_schema(schema))) == {"E_SCHEMA"}


GOOD_REFS = ["#/$defs/a", "#/$defs/A_b.c-9", "#/$defs/" + "x" * 64]
BAD_REFS = [
    "#",
    "#/",
    "#/$defs",
    "#/$defs/",
    "#/$defs/a\n",
    "\n#/$defs/a",
    "#/$defs/a ",
    "#/$defs/a/b",
    "#/$defs/a/",
    "#/$defs/a~0",
    "#/$defs/a%20",
    "#/$defs/a#",
    "#/$defs/" + "x" * 65,
    "#/$defs/caf\N{LATIN SMALL LETTER E WITH ACUTE}",
    "#/$defs/\N{ARABIC-INDIC DIGIT ONE}",
    "#/properties/a",
    "#a",
    "$defs/a",
    "/$defs/a",
    "#/$DEFS/a",
    "#/$defs/missing",
    "",
]


@pytest.mark.parametrize("ref", GOOD_REFS)
def test_references_must_be_exactly_a_def(ref: str) -> None:
    name = ref.removeprefix("#/$defs/")
    schema: JsonValue = {"$defs": {name: {"type": "integer"}}, "properties": {"a": {"$ref": ref}}}
    assert check_schema(schema) == ()
    assert validate(schema, {"a": 1}) == ()
    assert codes(validate(schema, {"a": "x"})) == ["E_VALUE"]


@pytest.mark.parametrize("ref", BAD_REFS)
def test_other_reference_shapes_are_refused(ref: str) -> None:
    defs: dict[str, JsonValue] = {"a": True, "x" * 65: True, "a\n": True, "a ": True, "": True}
    found = check_schema({"$defs": defs, "properties": {"a": {"$ref": ref}}})
    assert [p.code for p in found] == ["E_SCHEMA"], repr(ref)


def test_one_bad_link_does_not_hide_or_break_other_links() -> None:
    schema: JsonValue = {
        "$defs": {"ok": {"type": "integer"}},
        "properties": {
            "a": {"$ref": "#/$defs/missing"},
            "b": {"$ref": "#/$defs/ok"},
            "c": {"$ref": "#/$defs/also-missing"},
        },
    }
    found = check_schema(schema)
    assert [p.path for p in found] == ["/properties/<key>/$ref", "/properties/<key>/$ref"]
    assert len(found) == 2


def test_reference_cycles_are_refused() -> None:
    for defs, ref in (
        ({"a": {"$ref": "#/$defs/a"}}, "#/$defs/a"),
        ({"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}}, "#/$defs/a"),
        ({"a": {"items": {"$ref": "#/$defs/a"}}}, "#/$defs/a"),
        (
            {
                "a": {"anyOf": [True, {"properties": {"x": {"$ref": "#/$defs/b"}}}]},
                "b": {"$ref": "#/$defs/a"},
            },
            "#/$defs/a",
        ),
        ({"a": {"$ref": "#/$defs/a"}}, "#/$defs/zzz"),  # unused loop, bad root link
    ):
        found = check_schema({"$defs": defs, "$ref": ref})
        assert found
        assert set(codes(found)) == {"E_SCHEMA"}
    unused_loop = check_schema({"$defs": {"a": {"$ref": "#/$defs/a"}}})
    assert [p.code for p in unused_loop] == ["E_SCHEMA"]
    assert "recurs" in unused_loop[0].message


def test_every_def_is_checked_even_if_unused() -> None:
    for bad in ({"type": 5}, {"pattern": "x"}, {"$ref": "#/$defs/none"}, 5, {"minimum": "x"}):
        found = check_schema({"$defs": {"unused": bad}})
        assert [p.path for p in found][:1] == ["/$defs/<key>"] or found
        assert set(codes(found)) == {"E_SCHEMA"}
    assert check_schema({"$defs": {"unused": {"type": "string"}}}) == ()
    assert check_schema({"$defs": {"unused": True, "other": False}}) == ()


def test_shared_references_count_every_use() -> None:
    defs: dict[str, JsonValue] = {"d0": {"type": "string"}}
    for i in range(1, 25):
        defs[f"d{i}"] = {"anyOf": [{"$ref": f"#/$defs/d{i - 1}"}, {"$ref": f"#/$defs/d{i - 1}"}]}
    started = time.monotonic()
    found = check_schema({"$defs": defs, "$ref": "#/$defs/d24"})
    assert time.monotonic() - started < 2
    assert [(p.code, p.path) for p in found] == [("E_SCHEMA", "")]
    assert "expanded" in found[0].message
    small = {"$defs": {k: defs[k] for k in ("d0", "d1", "d2", "d3")}, "$ref": "#/$defs/d3"}
    assert check_schema(small) == ()


# --- ordinary schemas -------------------------------------------------------------------------


def test_ordinary_schemas_work() -> None:
    schema: JsonValue = {
        "$schema": DRAFT,
        "type": "object",
        "title": "args",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 20, "description": "who"},
            "count": {"type": "integer", "minimum": 0, "exclusiveMaximum": 100, "default": 1},
            "ratio": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
            "mode": {"enum": ["a", "b", None]},
            "kind": {"const": "fixed"},
            "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
            "pair": {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}]},
            "maybe": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "multi": {"type": ["string", "integer"], "format": "anything"},
            "nested": {"$ref": "#/$defs/point"},
            "extra": {"type": "object", "additionalProperties": {"type": "integer"}},
        },
        "required": ["name"],
        "additionalProperties": False,
        "minProperties": 1,
        "maxProperties": 11,
        "$defs": {"point": {"type": "object", "properties": {"x": {"type": "number"}}}},
    }
    assert check_schema(schema) == ()
    good: JsonValue = {
        "name": "n",
        "count": 99,
        "ratio": 1,
        "mode": None,
        "kind": "fixed",
        "tags": ["a"],
        "pair": ["a", 1],
        "maybe": None,
        "multi": 3,
        "nested": {"x": 1.5},
        "extra": {"k": 1},
    }
    assert validate(schema, good) == ()
    assert validate(schema, {"name": "n"}) == ()
    bad: JsonValue = {
        "name": "",
        "count": 100,
        "ratio": 0,
        "mode": "c",
        "kind": "other",
        "tags": ["a", 1, "c", "d"],
        "pair": [1, "a"],
        "maybe": 5,
        "multi": 1.5,
        "nested": {"x": "s"},
        "extra": {"k": "s"},
        "zzz": 1,
    }
    found = validate(schema, bad)
    assert set(codes(found)) == {"E_VALUE"}
    # sorted by the real (hidden) path, so equal-looking paths keep a fixed order
    assert [(p.path, p.message.split()[-1]) for p in found] == [
        ("", "additionalProperties"),
        ("", "maxProperties"),
        ("/<key>", "exclusiveMaximum"),
        ("/<key>/<key>", "type"),
        ("/<key>", "const"),
        ("/<key>", "anyOf"),
        ("/<key>", "enum"),
        ("/<key>", "type"),
        ("/<key>", "minLength"),
        ("/<key>/<key>", "type"),
        ("/<key>/0", "type"),
        ("/<key>/1", "type"),
        ("/<key>", "exclusiveMinimum"),
        ("/<key>", "maxItems"),
        ("/<key>/1", "type"),
    ]


def test_boolean_and_empty_schemas() -> None:
    for schema in (True, False, {}):
        assert check_schema(schema) == ()
    assert validate(True, 1) == ()
    assert codes(validate(False, 1)) == ["E_VALUE"]
    assert validate({}, {"anything": [1, None]}) == ()
    assert check_schema({"properties": {"a": True, "b": False}, "items": False}) == ()


def test_json_schema_type_rules() -> None:
    assert validate({"type": "integer"}, 1.0) == ()
    assert codes(validate({"type": "integer"}, True)) == ["E_VALUE"]
    assert codes(validate({"type": "number"}, True)) == ["E_VALUE"]
    assert codes(validate({"const": 1}, True)) == ["E_VALUE"]
    assert codes(validate({"enum": [0]}, False)) == ["E_VALUE"]
    assert validate({"enum": [1]}, 1.0) == ()
    assert validate({"type": "boolean"}, True) == ()
    assert validate({"format": "email", "type": "string"}, "nope") == ()


def test_pydantic_schemas_with_defs_work() -> None:
    class Point(BaseModel):
        x: int
        y: int | None = None

    class Shape(BaseModel):
        name: str = Field(min_length=1)
        points: list[Point]
        mode: Literal["a", "b"] = "a"
        extra: dict[str, int] = {}
        pair: tuple[str, int] = ("a", 1)
        ratio: float = Field(default=0.5, ge=0, le=1)

    schema = Shape.model_json_schema()
    assert "$defs" in schema
    assert check_schema(schema) == ()
    assert validate(schema, {"name": "n", "points": [{"x": 1}], "pair": ["a", 1]}) == ()
    assert codes(validate(schema, {"name": "", "points": [{"x": "s"}]})) == ["E_VALUE"] * 2


def test_pydantic_hints_that_need_unsupported_keywords() -> None:
    class Cat(BaseModel):
        kind: Literal["cat"]

    class Dog(BaseModel):
        kind: Literal["dog"]

    class Old(BaseModel):
        x: int = Field(deprecated=True)

    cases: dict[str, Any] = {
        "pattern": Annotated[str, StringConstraints(pattern="^a+$")],
        "multiple_of": Annotated[int, Field(multiple_of=5)],
        "set (uniqueItems)": set[int],
        "frozenset (uniqueItems)": frozenset[str],
        "discriminated union (oneOf)": Annotated[Cat | Dog, Field(discriminator="kind")],
        "deprecated": Old,
    }
    for name, hint in cases.items():
        found = check_schema(TypeAdapter(hint).json_schema())
        assert set(codes(found)) == {"E_SCHEMA"}, name
    plain = [int, str, bool, float, list[int], dict[str, int], int | None, tuple[int, str]]
    for hint in plain:
        assert check_schema(TypeAdapter(hint).json_schema()) == (), hint


# --- limits -----------------------------------------------------------------------------------


def test_limits_are_documented_numbers() -> None:
    assert schemas.MAX_SCHEMA_BYTES == 65_536
    assert schemas.MAX_SCHEMA_NODES == 4_000
    assert schemas.MAX_EXPANDED == 5_000
    assert schemas.MAX_VALUE_BYTES == 262_144
    assert schemas.MAX_VALUE_NODES == 10_000
    assert schemas.MAX_WORK == 100_000


def test_schema_size_limit_at_and_over() -> None:
    base = len(b'{"description":""}')
    limit = schemas.MAX_SCHEMA_BYTES
    assert check_schema({"description": "x" * (limit - base)}) == ()
    found = check_schema({"description": "x" * (limit - base + 1)})
    assert [(p.code, p.path) for p in found] == [("E_SCHEMA", "")]
    assert "too large" in found[0].message


def test_schema_node_limit_at_and_over() -> None:
    limit = schemas.MAX_SCHEMA_NODES
    assert check_schema({"enum": [0] * (limit - 2)}) == ()  # root + list + items
    found = check_schema({"enum": [0] * (limit - 1)})
    assert [(p.code, p.path) for p in found] == [("E_SCHEMA", "")]
    assert "too many parts" in found[0].message


def test_expanded_limit_at_and_over() -> None:
    # definition d weighs 48 (1 + 47 names); each use in anyOf costs 1 + 1 + 48 = 50
    d: JsonValue = {"required": [f"r{i}" for i in range(47)]}
    root: dict[str, JsonValue] = {
        "$defs": {"d": d},
        "anyOf": [{"$ref": "#/$defs/d"}] * 99,  # 1 + 99 * 50 = 4951
        "required": [f"q{i}" for i in range(40)],  # 41 -> 4992
        "minProperties": 0,
        "maxProperties": 9,
        "minItems": 0,
        "maxItems": 9,
        "minLength": 0,
        "maxLength": 9,  # 6 -> 4998
        "minimum": 0,
        "maximum": 9,  # 2 -> 5000
    }
    assert schemas.MAX_EXPANDED == 5000
    assert check_schema(root) == ()
    found = check_schema({**root, "exclusiveMinimum": 0})  # 5001
    assert [(p.code, p.path) for p in found] == [("E_SCHEMA", "")]
    assert "expanded" in found[0].message


def test_value_node_limit_at_and_over() -> None:
    limit = schemas.MAX_VALUE_NODES
    assert validate(True, [None] * (limit - 1)) == ()
    found = validate(True, [None] * limit)
    assert [(p.code, p.path) for p in found] == [("E_VALUE", "")]
    assert "too many parts" in found[0].message
    wide = {f"k{i}": 0 for i in range(limit - 1)}
    assert validate(True, wide) == ()
    assert codes(validate(True, {**wide, "extra": 0})) == ["E_VALUE"]


def test_value_size_limit_at_and_over() -> None:
    limit = schemas.MAX_VALUE_BYTES
    assert validate({"type": "string"}, "x" * (limit - 2)) == ()
    found = validate({"type": "string"}, "x" * (limit - 1))
    assert [(p.code, p.path) for p in found] == [("E_VALUE", "")]
    assert "too large" in found[0].message


def test_value_depth_limit_at_and_over() -> None:
    def nest(depth: int) -> JsonValue:
        out: JsonValue = 0
        for _ in range(depth):
            out = [out]
        return out

    assert validate(True, nest(64)) == ()
    assert codes(validate(True, nest(65))) == ["E_VALUE"]


def test_work_limit_at_and_over() -> None:
    limit = schemas.MAX_WORK
    ten = {"required": list("abcdefghi")}  # weight 1 + 9 = 10
    eleven = {"required": list("abcdefghij")}  # weight 11
    units = limit // 10
    value: JsonValue = [None] * (units - 1)  # 1 + (units - 1) nodes
    assert validate(ten, value) == ()
    found = validate(eleven, value)
    assert [(p.code, p.path) for p in found] == [("E_VALUE", "")]
    assert "too much work" in found[0].message
    assert codes(validate(ten, [None] * units)) == ["E_VALUE"]


def test_enum_and_const_contents_count_as_work() -> None:
    entries = [list(range(30)) for _ in range(60)]  # about 1900 nodes of enum data
    schema: JsonValue = {"enum": entries}
    assert check_schema(schema) == ()
    assert validate(schema, entries[0]) == ()
    assert codes(validate(schema, [list(range(31))] * 60)) == ["E_VALUE"]  # too much work
    long_text = "y" * 20_000
    heavy: JsonValue = {"enum": [long_text + str(i) for i in range(3)]}
    assert check_schema(heavy) == ()
    found = validate(heavy, [long_text] * 10)
    assert [(p.code, p.path) for p in found] == [("E_VALUE", "")]
    assert "too much work" in found[0].message
    const_heavy: JsonValue = {"const": [list(range(40))] * 40}
    assert codes(validate(const_heavy, [[0]] * 100)) == ["E_VALUE"]


def test_limits_are_top_level_even_under_anyof() -> None:
    schema: JsonValue = {"anyOf": [{"maxItems": 5}, True]}
    found = validate(schema, [None] * schemas.MAX_VALUE_NODES)
    assert [(p.code, p.path) for p in found] == [("E_VALUE", "")]
    ten = {"anyOf": [{"required": list("abcdefghi")}, True]}
    assert validate(ten, [None] * 5000) == ()
    assert codes(validate(ten, [None] * 9999)) == ["E_VALUE"]
    assert [p.path for p in validate(ten, [None] * 9999)] == [""]


def test_worst_case_at_the_limits_finishes_quickly() -> None:
    # a failing anyOf evaluates every alternative and collects errors: the slowest shape
    alternatives: list[JsonValue] = [{"type": "string", "minLength": 3}] * 3 + [{"type": "null"}]
    schema: JsonValue = {"items": {"anyOf": alternatives}}
    value: JsonValue = [5] * 7000
    started = time.monotonic()
    result = validate(schema, value)
    elapsed = time.monotonic() - started
    print(f"worst-case anyOf shape: {elapsed:.3f}s, {len(result)} problems")
    assert elapsed < 5
    assert len(result) == 7000  # one failing anyOf per element, none cut short by a limit


def test_wide_value_with_deep_schema_is_bounded() -> None:
    schema: JsonValue = {"type": "string"}
    for _ in range(30):
        schema = {"anyOf": [schema, {"type": "null"}]}
    value: JsonValue = [[None] * 99 for _ in range(99)]
    started = time.monotonic()
    found = validate({"items": {"items": schema}}, value)
    assert time.monotonic() - started < 5
    assert set(codes(found)) <= {"E_VALUE"}
    assert [p.path for p in found] == [""] or found == ()


# --- invalid inputs, messages, order ----------------------------------------------------------


def test_invalid_schemas_are_problems() -> None:
    for bad in (
        {"type": 5},
        {"type": "nonsense"},
        {"type": []},
        {"type": ["string", "string"]},
        {"type": ["string", 5]},
        {"properties": []},
        {"properties": {"a": 5}},
        {"required": "a"},
        {"required": ["a", "a"]},
        {"required": [1]},
        {"minimum": "x"},
        {"minimum": True},
        {"minLength": -1},
        {"minLength": 1.5},
        {"minLength": True},
        {"maxItems": "3"},
        {"items": [{"type": "string"}]},
        {"prefixItems": {}},
        {"prefixItems": []},
        {"prefixItems": [5]},
        {"enum": 5},
        {"anyOf": []},
        {"anyOf": 5},
        {"anyOf": [5]},
        {"additionalProperties": 5},
        {"format": 5},
        {"title": 5},
        {"description": []},
        {"examples": {}},
        {"$defs": []},
        {"$defs": {"a": 5}},
        {"$ref": 5},
        5,
        "text",
        None,
        [1],
    ):
        found = check_schema(bad)  # type: ignore[arg-type]
        assert found, bad
        assert set(codes(found)) == {"E_SCHEMA"}
        assert validate(bad, 1) == found  # type: ignore[arg-type]


def test_non_json_inputs_are_problems_not_crashes() -> None:
    loop: list[JsonValue] = []
    loop.append(loop)
    assert check_schema(loop) != ()  # type: ignore[arg-type]
    assert check_schema({"enum": loop}) != ()
    assert check_schema({1: "a"}) != ()  # type: ignore[dict-item]
    assert check_schema({"const": float("nan")}) != ()
    assert check_schema({"const": ("a",)}) != ()  # type: ignore[dict-item]
    assert validate({}, loop) != ()
    assert validate({}, float("inf")) != ()
    assert validate({}, {"a": object()}) != ()  # type: ignore[dict-item]
    assert validate({}, "\ud800") != ()
    deep: JsonValue = {}
    for _ in range(100_000):
        deep = {"items": deep}
    found = check_schema(deep)
    assert [p.code for p in found] == ["E_SCHEMA"]


def test_unexpected_engine_failures_are_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(schemas.Draft202012Validator, "iter_errors", explode)
    found = validate({"type": "string"}, "x")
    assert codes(found) == ["E_SCHEMA"]
    assert SECRET not in repr(found)
    monkeypatch.setattr(
        schemas.Draft202012Validator,
        "iter_errors",
        lambda *a, **k: (_ for _ in ()).throw(RecursionError()),
    )
    assert codes(validate({"type": "string"}, "x")) == ["E_SCHEMA"]


def test_messages_name_rules_not_values_or_keys() -> None:
    schema: JsonValue = {
        "type": "object",
        "properties": {
            "s": {"type": "integer"},
            "e": {"enum": ["a", "b"]},
            "c": {"const": "fixed"},
            "m": {"maxLength": 2},
            "n": {"minimum": 100},
        },
        "required": ["needed"],
        "additionalProperties": False,
    }
    value: JsonValue = {"s": SECRET, "e": SECRET, "c": SECRET, "m": SECRET, "n": 5, SECRET: 1}
    found = validate(schema, value)
    assert len(found) >= 6
    assert SECRET not in repr(found)
    open_map: JsonValue = {"additionalProperties": {"type": "integer"}}
    (problem,) = validate(open_map, {SECRET: SECRET})
    assert problem.path == "/<key>"
    assert SECRET not in repr(problem)
    (inner,) = validate({"items": {"type": "integer"}}, [1, "x"])
    assert inner.path == "/1"


def test_schema_problems_show_only_allowed_words() -> None:
    schema: JsonValue = {
        SECRET: 1,
        "properties": {SECRET: {SECRET: 1, "type": 5}, "type": {"required": SECRET}},
        "$defs": {SECRET: {"$ref": "#/$defs/" + SECRET}, "$ref": {"minimum": SECRET}},
        "$ref": SECRET,
        "enum": 5,
    }
    found = check_schema(schema)
    assert found
    assert SECRET not in repr(found)
    allowed = {
        "properties",
        "$defs",
        "$ref",
        "type",
        "required",
        "enum",
        "minimum",
        "<key>",
        "<keyword>",
        "",
    }
    for p in found:
        assert set(p.path.split("/")) <= allowed, p.path


def test_problem_order_does_not_depend_on_mapping_order() -> None:
    first: JsonValue = {"properties": {"a": {"type": 5}, "b": {"minimum": "x"}}, "zzz": 1, "aaa": 2}
    second: JsonValue = {
        "aaa": 2,
        "zzz": 1,
        "properties": {"b": {"minimum": "x"}, "a": {"type": 5}},
    }
    assert check_schema(first) == check_schema(second)
    assert len(check_schema(first)) == 4
    schema: JsonValue = {"properties": {"b": {"type": "string"}, "a": {"type": "string"}}}
    assert validate(schema, {"b": 1, "a": 2}) == validate(schema, {"a": 2, "b": 1})


def test_problem_codes_and_value_paths() -> None:
    schema: JsonValue = {"items": {"type": "integer"}, "maxItems": 2}
    found = validate(schema, [1, "x", 3])
    assert [(p.code, p.path, p.message) for p in found] == [
        ("E_VALUE", "", "value breaks rule maxItems"),
        ("E_VALUE", "/1", "value breaks rule type"),
    ]


# --- a small independent checker for the allowed keywords -------------------------------------


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return bool(a == b)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return type(a) is type(b) and bool(a == b)


def _is(kind: str, v: Any) -> bool:
    return {
        "null": v is None,
        "boolean": isinstance(v, bool),
        "integer": not isinstance(v, bool)
        and (isinstance(v, int) or (isinstance(v, float) and v == int(v))),
        "number": not isinstance(v, bool) and isinstance(v, (int, float)),
        "string": isinstance(v, str),
        "array": isinstance(v, list),
        "object": isinstance(v, dict),
    }[kind]


def reference_valid(schema: Any, v: Any, defs: dict[str, Any]) -> bool:
    if isinstance(schema, bool):
        return schema
    if "$ref" in schema and not reference_valid(defs[schema["$ref"].rsplit("/", 1)[1]], v, defs):
        return False
    t = schema.get("type")
    if t is not None and not any(_is(k, v) for k in ([t] if isinstance(t, str) else t)):
        return False
    if "enum" in schema and not any(_same(v, e) for e in schema["enum"]):
        return False
    if "const" in schema and not _same(v, schema["const"]):
        return False
    if "anyOf" in schema and not any(reference_valid(s, v, defs) for s in schema["anyOf"]):
        return False
    if _is("number", v):
        for kw, ok in (
            ("minimum", lambda x, b: x >= b),
            ("maximum", lambda x, b: x <= b),
            ("exclusiveMinimum", lambda x, b: x > b),
            ("exclusiveMaximum", lambda x, b: x < b),
        ):
            if kw in schema and not ok(v, schema[kw]):
                return False
    if isinstance(v, str):
        if "minLength" in schema and len(v) < schema["minLength"]:
            return False
        if "maxLength" in schema and len(v) > schema["maxLength"]:
            return False
    if isinstance(v, list):
        if "minItems" in schema and len(v) < schema["minItems"]:
            return False
        if "maxItems" in schema and len(v) > schema["maxItems"]:
            return False
        prefix = schema.get("prefixItems", [])
        for i, item in enumerate(v):
            if i < len(prefix):
                if not reference_valid(prefix[i], item, defs):
                    return False
            elif "items" in schema and not reference_valid(schema["items"], item, defs):
                return False
    if isinstance(v, dict):
        if "minProperties" in schema and len(v) < schema["minProperties"]:
            return False
        if "maxProperties" in schema and len(v) > schema["maxProperties"]:
            return False
        if any(r not in v for r in schema.get("required", [])):
            return False
        props = schema.get("properties", {})
        for k, item in v.items():
            if k in props:
                if not reference_valid(props[k], item, defs):
                    return False
            elif "additionalProperties" in schema and not reference_valid(
                schema["additionalProperties"], item, defs
            ):
                return False
    return True


NAMES = ["a", "b", "c"]
SCALARS: list[Any] = [None, True, False, 0, 1, 2, -1, 1.0, 2.5, "", "a", "ab", "abc"]


def random_value(rng: random.Random, depth: int = 0) -> Any:
    roll = rng.random()
    if depth > 2 or roll < 0.55:
        return rng.choice(SCALARS)
    if roll < 0.78:
        return [random_value(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return {k: random_value(rng, depth + 1) for k in rng.sample(NAMES, rng.randint(0, 3))}


def random_constraint(rng: random.Random, depth: int, defs: list[str]) -> tuple[str, Any]:
    kinds = [
        "type",
        "enum",
        "const",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "minProperties",
        "maxProperties",
        "required",
    ]
    if depth < 2:
        kinds += ["properties", "additionalProperties", "items", "prefixItems", "anyOf"]
    if defs:
        kinds.append("$ref")
    kind = rng.choice(kinds)
    if kind == "type":
        names = ["null", "boolean", "integer", "number", "string", "array", "object"]
        return kind, rng.choice(names) if rng.random() < 0.6 else rng.sample(
            names, rng.randint(1, 3)
        )
    if kind == "enum":
        return kind, [random_value(rng, 2) for _ in range(rng.randint(0, 3))]
    if kind == "const":
        return kind, random_value(rng, 1)
    if kind in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        return kind, rng.choice([-1, 0, 1, 2, 2.5])
    if kind.endswith(("Length", "Items", "Properties")) and kind != "additionalProperties":
        if kind.startswith("prefix"):
            return kind, [random_schema(rng, depth + 1, defs) for _ in range(rng.randint(1, 2))]
        return kind, rng.randint(0, 3)
    if kind == "required":
        return kind, rng.sample(NAMES, rng.randint(0, 2))
    if kind == "properties":
        return kind, {
            k: random_schema(rng, depth + 1, defs) for k in rng.sample(NAMES, rng.randint(0, 2))
        }
    if kind == "anyOf":
        return kind, [random_schema(rng, depth + 1, defs) for _ in range(rng.randint(1, 3))]
    if kind == "$ref":
        return kind, "#/$defs/" + rng.choice(defs)
    return kind, random_schema(rng, depth + 1, defs)


def random_schema(rng: random.Random, depth: int, defs: list[str]) -> Any:
    if rng.random() < 0.08:
        return rng.random() < 0.5
    return dict(random_constraint(rng, depth, defs) for _ in range(rng.randint(0, 3)))


def build_case(rng: random.Random) -> tuple[Any, dict[str, Any]]:
    defs = {"d0": random_schema(rng, 1, []), "d1": random_schema(rng, 1, ["d0"])}
    schema = random_schema(rng, 0, ["d0", "d1"])
    if not isinstance(schema, dict):
        schema = {"anyOf": [schema]}
    schema["$defs"] = defs
    return schema, defs


def test_validation_matches_the_independent_checker() -> None:
    rng = random.Random(20261201)
    checked = valid = 0
    for _ in range(3000):
        schema, defs = build_case(rng)
        assert check_schema(schema) == (), schema
        for _ in range(4):
            value = random_value(rng)
            expected = reference_valid(schema, value, defs)
            actual = validate(schema, value) == ()
            assert actual == expected, (schema, value)
            checked += 1
            valid += expected
    assert valid > 300
    assert checked - valid > 300


def test_adding_a_constraint_never_makes_an_invalid_value_valid() -> None:
    rng = random.Random(77)
    flips = 0
    for _ in range(3000):
        schema, _ = build_case(rng)
        kind, extra = random_constraint(rng, 0, ["d0", "d1"])
        if kind in schema:
            continue
        tighter = {**schema, kind: extra}
        for _ in range(4):
            value = random_value(rng)
            if validate(schema, value) != ():
                flips += 1
                assert validate(tighter, value) != (), (schema, kind, extra, value)
    assert flips > 500


def _junk(rng: random.Random, depth: int = 0) -> Any:
    keys = [*sorted(SUPPORTED), "pattern", "not", "x", "$id", "allOf"]
    roll = rng.random()
    if depth > 3 or roll < 0.4:
        return rng.choice(
            [None, True, False, 0, 1, -1, 2.5, "", "string", "integer", "#/$defs/a", DRAFT, [], {}]
        )
    if roll < 0.7:
        return [_junk(rng, depth + 1) for _ in range(rng.randint(0, 3))]
    return {rng.choice(keys): _junk(rng, depth + 1) for _ in range(rng.randint(0, 4))}


def test_garbage_schemas_never_raise() -> None:
    rng = random.Random(4242)
    accepted = 0
    for _ in range(6000):
        schema = _junk(rng)
        found = check_schema(schema)
        assert isinstance(found, tuple)
        assert all(p.code == "E_SCHEMA" for p in found)
        if not found:
            accepted += 1
            for value in (None, 1, "s", [1, "a"], {"a": [None]}):
                assert all(p.code in ("E_VALUE", "E_SCHEMA") for p in validate(schema, value))
    assert accepted > 100


def test_unhashable_keyword_values_are_problems() -> None:
    for schema in ({"type": [[1]]}, {"type": [{}]}, {"type": {}}, {"required": [[]]}):
        assert codes(check_schema(schema)) == ["E_SCHEMA"], schema
