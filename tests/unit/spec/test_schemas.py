"""Offline JSON Schema checks: no network, no raw errors, no values in messages."""

from __future__ import annotations

import ast
import http.client
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from autobot_flow.spec import schemas
from autobot_flow.spec.schemas import check_schema, validate
from autobot_flow.spec.values import JsonValue, Problem

DRAFT = "https://json-schema.org/draft/2020-12/schema"
SECRET = "sk-test-SECRET-123"
SRC = Path(__file__).resolve().parents[3] / "src" / "autobot_flow"


def codes(problems: tuple[Problem, ...]) -> list[str]:
    return [p.code for p in problems]


# --- the one module that may import jsonschema -----------------------------------------------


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
                importers.add(str(source.relative_to(SRC)))
    assert importers == {"spec/schemas.py"}


# --- a local server that records every request ----------------------------------------------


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
    "dynamicRef not text": lambda u: {"$dynamicRef": ["#"]},
    "missing pointer": lambda u: {"$ref": "#/nope"},
    "missing anchor": lambda u: {"$ref": "#nope"},
    "missing dynamic anchor": lambda u: {"$dynamicRef": "#nope"},
    "missing pointer through defs": lambda u: {"$defs": {"a": {"$ref": "#/$defs/zzz"}}},
}


@pytest.mark.parametrize("name", sorted(REMOTE_CASES))
def test_blocked_links_make_zero_requests(server: Server, name: str) -> None:
    schema = REMOTE_CASES[name](server.url)
    found = check_schema(schema)
    assert found, name
    assert set(codes(found)) == {"E_SCHEMA"}, name
    assert server.hits == []
    for value in (None, "x", {"a": "x"}, ["x", "y"]):
        verdict = validate(schema, value)
        assert verdict == found, name
    assert server.hits == []


def test_validate_never_trusts_an_unchecked_schema(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even if the check were skipped, the registry is empty, so nothing is fetched.
    monkeypatch.setattr(schemas, "check_schema", lambda schema: ())
    found = validate({"$ref": server.url}, "x")
    assert codes(found) == ["E_SCHEMA"]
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
            "const": {"type": "string"},
        },
        "$defs": {"$ref": {"type": "string"}},
        "patternProperties": {"^\\$ref$": {"type": "string"}},
        "const": {"$ref": url, "$id": url, "$schema": url},
    }
    assert check_schema(schema) == ()
    for keyword, data in (
        ("enum", [{"$ref": url}, {"$id": url}]),
        ("default", {"$ref": url}),
        ("examples", [{"$ref": url}, {"$dynamicRef": url}]),
        ("const", {"$ref": url}),
        ("required", ["$ref", "$id"]),
    ):
        assert check_schema({keyword: data}) == (), keyword
    assert check_schema({"properties": {"$ref": {"$ref": "#/properties/$ref"}}}) != ()  # a loop
    assert check_schema({"$comment": url, "title": url, "description": url}) == ()
    assert server.hits == []


def test_property_named_ref_still_validates_data() -> None:
    schema: JsonValue = {"properties": {"$ref": {"type": "string"}}, "required": ["$ref"]}
    assert validate(schema, {"$ref": "x"}) == ()
    (problem,) = validate(schema, {"$ref": 5})
    assert (problem.code, problem.path) == ("E_VALUE", "/$ref")


# --- ids and $schema --------------------------------------------------------------------------


def test_schema_keyword_must_be_exactly_draft_2020_12() -> None:
    assert check_schema({"$schema": DRAFT}) == ()
    for bad in (
        DRAFT + "#",
        "http://json-schema.org/draft-07/schema#",
        "https://json-schema.org/draft/2019-09/schema",
        "https://json-schema.org/draft/2020-12/schema ",
        "https://JSON-schema.org/draft/2020-12/schema",
        "",
    ):
        (problem,) = check_schema({"$schema": bad})
        assert problem.code == "E_SCHEMA"
        assert problem.path == "/$schema"
    assert check_schema({"$schema": 5}) != ()


@pytest.mark.parametrize("ident", ["urn:x:y", "#frag", "", "/relative", "https://example.com/a"])
def test_ids_are_rejected_anywhere(ident: str) -> None:
    for schema in (
        {"$id": ident},
        {"properties": {"a": {"$id": ident}}},
        {"$defs": {"a": {"$id": ident}}},
        {"items": {"allOf": [{"$id": ident}]}},
        {"$ref": "#/x", "x": {"$id": ident}},
    ):
        found = check_schema(schema)
        assert found, schema
        assert set(codes(found)) == {"E_SCHEMA"}


def test_id_problem_has_a_path() -> None:
    (problem,) = check_schema({"properties": {"a": {"$id": "urn:x:y"}}})
    assert problem.path == "/properties/a/$id"


# --- ordinary schemas -------------------------------------------------------------------------


def test_valid_schemas_and_values() -> None:
    schema: JsonValue = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "count": {"type": "integer", "minimum": 0},
            "tags": {"type": "array", "items": {"enum": ["a", "b"]}},
        },
        "required": ["name"],
        "additionalProperties": False,
    }
    assert check_schema(schema) == ()
    assert validate(schema, {"name": "x", "count": 2, "tags": ["a"]}) == ()
    problems = validate(schema, {"count": -1, "tags": ["c"], "extra": 1})
    assert [(p.code, p.path) for p in problems] == [
        ("E_VALUE", ""),
        ("E_VALUE", ""),
        ("E_VALUE", "/count"),
        ("E_VALUE", "/tags/0"),
    ]
    assert [p.message for p in problems] == [
        "value breaks rule additionalProperties",
        "value breaks rule required",
        "value breaks rule minimum",
        "value breaks rule enum",
    ]


def test_problem_order_is_stable() -> None:
    schema: JsonValue = {"properties": {"b": {"type": "string"}, "a": {"type": "string"}}}
    first = validate(schema, {"b": 1, "a": 2})
    assert first == validate(schema, {"a": 2, "b": 1})
    assert [p.path for p in first] == ["/a", "/b"]


def test_boolean_and_empty_schemas() -> None:
    assert check_schema(True) == ()
    assert check_schema(False) == ()
    assert check_schema({}) == ()
    assert validate(True, 1) == ()
    assert codes(validate(False, 1)) == ["E_VALUE"]
    assert validate({}, {"anything": [1, None]}) == ()


def test_invalid_schemas_are_problems() -> None:
    for bad in (
        {"type": 5},
        {"type": "nonsense"},
        {"properties": []},
        {"required": "a"},
        {"minimum": "x"},
        {"items": [{"type": "string"}]},
        {"enum": 5},
        {"pattern": 5},
        5,
        "text",
        None,
        [1],
        {"$defs": {"a": 5}},
    ):
        found = check_schema(bad)  # type: ignore[arg-type]
        assert found
        assert set(codes(found)) == {"E_SCHEMA"}
        assert validate(bad, 1) == found  # type: ignore[arg-type]


def test_invalid_schema_path_points_at_the_problem() -> None:
    (problem,) = check_schema({"properties": {"a": {"minimum": "x"}}})
    assert (problem.code, problem.path) == ("E_SCHEMA", "/properties/a/minimum")
    assert "type" in problem.message


def test_unknown_keywords_and_formats_are_ignored() -> None:
    assert check_schema({"x-note": 1, "format": "not-a-real-format"}) == ()
    assert validate({"type": "string", "format": "regex"}, "(") == ()
    assert validate({"type": "string", "format": "email"}, "nope") == ()
    assert validate({"contentMediaType": "application/json"}, "{") == ()


def test_numbers_and_types_follow_json_schema() -> None:
    assert validate({"type": "integer"}, 1.0) == ()
    assert codes(validate({"type": "integer"}, True)) == ["E_VALUE"]
    assert codes(validate({"type": "number"}, True)) == ["E_VALUE"]
    assert codes(validate({"const": 1}, True)) == ["E_VALUE"]
    assert codes(validate({"enum": [0]}, False)) == ["E_VALUE"]
    assert validate({"type": "boolean"}, True) == ()


# --- references that are fine -----------------------------------------------------------------


def test_local_references_work() -> None:
    schema: JsonValue = {
        "$defs": {
            "id": {"type": "string", "minLength": 2},
            "n": {"$anchor": "num", "type": "integer"},
        },
        "properties": {
            "a": {"$ref": "#/$defs/id"},
            "b": {"$ref": "#num"},
            "c": {"$ref": "#/properties/a"},
            "d": {"$ref": "#/$defs/id", "maxLength": 3},
        },
    }
    assert check_schema(schema) == ()
    assert validate(schema, {"a": "xy", "b": 1, "c": "zz", "d": "abc"}) == ()
    found = validate(schema, {"a": "x", "b": "s", "c": "y", "d": "abcd"})
    assert [p.path for p in found] == ["/a", "/b", "/c", "/d"]


def test_percent_and_escaped_pointers() -> None:
    schema: JsonValue = {
        "$defs": {"a b": {"type": "integer"}, "x/y": {"type": "string"}, "t~u": {"type": "null"}},
        "properties": {
            "p": {"$ref": "#/$defs/a%20b"},
            "q": {"$ref": "#/$defs/x~1y"},
            "r": {"$ref": "#/$defs/t~0u"},
        },
    }
    assert check_schema(schema) == ()
    assert validate(schema, {"p": 1, "q": "s", "r": None}) == ()


def test_recursive_data_schemas_are_fine() -> None:
    tree: JsonValue = {
        "type": "object",
        "properties": {
            "value": {"type": "integer"},
            "children": {"type": "array", "items": {"$ref": "#"}},
        },
    }
    assert check_schema(tree) == ()
    leaf: JsonValue = {"value": 1, "children": []}
    deep: JsonValue = leaf
    for _ in range(30):
        deep = {"value": 1, "children": [deep]}
    assert validate(tree, deep) == ()
    bad: JsonValue = {"value": 1, "children": [{"value": "x"}]}
    assert [p.path for p in validate(tree, bad)] == ["/children/0/value"]
    nested_lists: JsonValue = {"type": "array", "items": {"$ref": "#"}}
    assert validate(nested_lists, [[[], [[]]], []]) == ()
    assert (
        validate(
            {"anyOf": [{"type": "integer"}, {"type": "array", "items": {"$ref": "#"}}]},
            [1, [2, [3]]],
        )
        == ()
    )


def test_dynamic_references_work_locally() -> None:
    schema: JsonValue = {
        "$dynamicAnchor": "node",
        "type": "object",
        "properties": {"next": {"$dynamicRef": "#node"}, "v": {"type": "integer"}},
    }
    assert check_schema(schema) == ()
    assert validate(schema, {"v": 1, "next": {"v": 2, "next": {}}}) == ()
    assert codes(validate(schema, {"next": {"v": "x"}})) == ["E_VALUE"]


def test_a_hidden_target_is_checked_like_any_schema() -> None:
    for schema in (
        {"$ref": "#/x", "x": {"type": 5}},
        {"$ref": "#/x", "x": 5},
        {"$ref": "#/x", "x": "text"},
        {"$ref": "#/x/y", "x": {"y": {"minimum": "a"}}},
        {"$ref": "#/x", "x": {"properties": {"a": {"$id": "urn:x:y"}}}},
        {"$ref": "#/x", "x": {"$schema": "https://example.com/other"}},
        {"$ref": "#/x", "x": {"$ref": "#/y"}, "y": {"enum": 5}},
    ):
        found = check_schema(schema)
        assert found, schema
        assert set(codes(found)) == {"E_SCHEMA"}


def test_a_hidden_target_that_is_valid_works() -> None:
    schema: JsonValue = {"$ref": "#/x/y", "x": {"y": {"type": "string"}}}
    assert check_schema(schema) == ()
    assert validate(schema, "s") == ()
    assert codes(validate(schema, 1)) == ["E_VALUE"]


# --- recursion and size -----------------------------------------------------------------------

LOOPS: dict[str, JsonValue] = {
    "self": {"$ref": "#"},
    "two": {
        "$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}},
        "$ref": "#/$defs/a",
    },
    "allOf": {"allOf": [{"$ref": "#"}]},
    "not": {"not": {"$ref": "#"}},
    "if": {"if": {"$ref": "#"}},
    "anyOf nested": {"anyOf": [{"type": "string"}, {"oneOf": [{"$ref": "#"}]}]},
    "dependentSchemas": {"dependentSchemas": {"a": {"$ref": "#"}}},
    "anchor": {"$anchor": "me", "allOf": [{"$ref": "#me"}]},
    "dynamic": {"$dynamicAnchor": "x", "allOf": [{"$dynamicRef": "#x"}]},
    "pointer into self": {"allOf": [{"$ref": "#/allOf/0"}]},
    "unreferenced loop": {"$defs": {"a": {"$ref": "#/$defs/a"}}},
}


@pytest.mark.parametrize("name", sorted(LOOPS))
def test_loops_without_progress_are_problems(name: str) -> None:
    found = check_schema(LOOPS[name])
    assert found, name
    assert set(codes(found)) == {"E_SCHEMA"}
    assert "recurs" in found[0].message
    assert validate(LOOPS[name], {"a": 1}) == found


def test_long_reference_chains_are_refused() -> None:
    defs: dict[str, JsonValue] = {f"d{i}": {"$ref": f"#/$defs/d{i + 1}"} for i in range(100)}
    defs["d100"] = {"type": "string"}
    schema: JsonValue = {"$defs": defs, "$ref": "#/$defs/d0"}
    found = check_schema(schema)
    assert codes(found) == ["E_SCHEMA"]
    assert "too deep" in found[0].message
    short: dict[str, JsonValue] = {f"d{i}": {"$ref": f"#/$defs/d{i + 1}"} for i in range(10)}
    short["d10"] = {"type": "string"}
    assert check_schema({"$defs": short, "$ref": "#/$defs/d0"}) == ()


def test_expansion_bombs_are_refused_quickly() -> None:
    defs: dict[str, JsonValue] = {}
    for i in range(40):
        nxt: JsonValue = {"$ref": f"#/$defs/l{i + 1}"}
        defs[f"l{i}"] = {"allOf": [nxt, nxt], "anyOf": [nxt, nxt]}
    defs["l40"] = {"type": "string"}
    schema: JsonValue = {"$defs": defs, "$ref": "#/$defs/l0"}
    started = time.monotonic()
    found = check_schema(schema)
    assert time.monotonic() - started < 5
    assert set(codes(found)) == {"E_SCHEMA"}
    assert any("large" in p.message for p in found)
    started = time.monotonic()
    assert validate(schema, "x") == found
    assert time.monotonic() - started < 5


def test_deeply_nested_schemas_and_values() -> None:
    schema: JsonValue = {}
    for _ in range(100_000):
        schema = {"not": schema}
    found = check_schema(schema)
    assert codes(found) == ["E_SCHEMA"]
    assert "deeply" in found[0].message
    deep: JsonValue = 0
    for _ in range(100):
        deep = [deep]
    found = validate({}, deep)
    assert len(found) == 1
    assert "deeply" in found[0].message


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


def test_unexpected_failures_are_problems_without_values(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(schemas._Validator, "iter_errors", explode)
    found = validate({"type": "string"}, "x")
    assert codes(found) == ["E_SCHEMA"]
    assert SECRET not in repr(found)
    monkeypatch.undo()
    monkeypatch.setattr(
        schemas._Validator, "iter_errors", lambda *a, **k: (_ for _ in ()).throw(RecursionError())
    )
    assert codes(validate({"type": "string"}, "x")) == ["E_SCHEMA"]


# --- regular expressions ----------------------------------------------------------------------

SAFE_PATTERNS = [
    "^[a-z0-9_-]+$",
    r"^\d{3}-\d{4}$",
    "^(?:ab)?c$",
    "^(foo|bar)$",
    r"^[\w.+-]+@[\w-]+\.[\w.]+$",
    "^v[0-9]+$",
    "abc",
    "",
    "^.{1,64}$",
    r"^\[x\]$",
    "^[]a]+$",
    "^[^]a]+$",
    r"^a\+\*$",
    "^[a-z]{2,10}$",
    "a*a*a*b",
    "^[a-z]+-[0-9]{3}-[a-z]?$",
    "a{3}b{2}c{1000}",
    "a{,5}",
    "a{x}",
    "a{}",
    "^a*?b+?c??$",
    "^a++b$",
    "(?:a|b)?",
]
UNSAFE_PATTERNS = [
    "(a+)+$",
    "(a*)*$",
    "(a|aa)+$",
    "(a|a?)+b",
    "^(a+){2,}$",
    "(?:a+)*",
    "(?:ab)+",
    "(?:ab)*",
    "(?:ab){2}",
    "(?:ab){1,3}",
    "(a?){30}a{30}",
    "(?=x)a",
    "(?!x)a",
    "(?<=x)a",
    "(?<!x)a",
    r"(a)\1",
    r"(a)\2",
    "(?P<n>a)(?P=n)",
    "(?P<n>a)",
    "(?i)abc",
    "(?i:abc)",
    "(?(1)a|b)",
    "a*a*a*a*b",
    "a+a+a+a+",
    "^.*.*.*.*$",
    "a{1,}a{2,}a{3,}a{4,}",
    "a?a?a?a?",
    "x" * 257,
    "(",
    ")",
    "[",
    "a**",
    "a{2,1}",
    "(?#comment)",
    "\\",
]


@pytest.mark.parametrize("pattern", SAFE_PATTERNS)
def test_simple_patterns_are_allowed(pattern: str) -> None:
    assert check_schema({"pattern": pattern}) == ()
    assert check_schema({"patternProperties": {pattern: {"type": "string"}}}) == ()


@pytest.mark.parametrize("pattern", UNSAFE_PATTERNS)
def test_risky_patterns_are_refused(pattern: str) -> None:
    for schema in (
        {"pattern": pattern},
        {"patternProperties": {pattern: {}}},
        {"properties": {"a": {"items": {"pattern": pattern}}}},
        {"$defs": {"a": {"pattern": pattern}}},
        {"$ref": "#/x", "x": {"pattern": pattern}},
    ):
        found = check_schema(schema)
        assert found, (pattern, schema)
        assert set(codes(found)) == {"E_SCHEMA"}
        assert "pattern" in found[0].message
        assert pattern not in found[0].message or pattern == ""


def test_catastrophic_pattern_is_refused_before_it_can_run() -> None:
    schema: JsonValue = {"pattern": "(a+)+$"}
    started = time.monotonic()
    found = validate(schema, "a" * 40 + "b")
    assert time.monotonic() - started < 2
    assert codes(found) == ["E_SCHEMA"]


def test_patterns_match_like_python_search() -> None:
    assert validate({"pattern": "^a"}, "abc") == ()
    assert validate({"pattern": "b"}, "abc") == ()
    assert codes(validate({"pattern": "^b"}, "abc")) == ["E_VALUE"]
    assert validate({"pattern": "^b"}, 5) == ()  # only text is matched
    schema: JsonValue = {"patternProperties": {"^x_": {"type": "integer"}}}
    assert validate(schema, {"x_a": 1, "y": "free"}) == ()
    assert [p.path for p in validate(schema, {"x_a": "s"})] == ["/x_a"]
    assert validate(schema, [1]) == ()
    assert (
        validate({"additionalProperties": False, "patternProperties": {"^x": {}}}, {"x": 1}) == ()
    )
    assert codes(
        validate({"additionalProperties": False, "patternProperties": {"^x": {}}}, {"y": 1})
    ) == ["E_VALUE"]


def test_long_text_is_never_matched_against_a_pattern() -> None:
    limit = schemas.MAX_PATTERN_INPUT
    ok = "a" * limit
    assert validate({"pattern": "^a+$"}, ok) == ()
    (problem,) = validate({"pattern": "^a+$"}, ok + "a")
    assert (problem.code, problem.path) == ("E_VALUE", "")
    assert "too long" in problem.message
    schema: JsonValue = {"properties": {"a": {"pattern": "x"}}}
    assert [p.path for p in validate(schema, {"a": "y" * (limit + 1)})] == ["/a"]
    keyed: JsonValue = {"patternProperties": {"^a": {"type": "integer"}}}
    assert validate(keyed, {"a" * limit: 1}) == ()
    found = validate(keyed, {"a" * (limit + 1): 1})
    assert codes(found) == ["E_VALUE"]
    assert "too long" in found[0].message
    # keys only matter when the schema matches key names against patterns
    assert validate({"properties": {"a": {}}}, {"a" * (limit + 1): 1}) == ()
    assert codes(validate({"propertyNames": {"pattern": "^a"}}, {"a" * (limit + 1): 1})) == [
        "E_VALUE"
    ]


def test_worst_allowed_pattern_is_bounded() -> None:
    schema: JsonValue = {"pattern": "a*a*a*b"}
    started = time.monotonic()
    found = validate(schema, "a" * schemas.MAX_PATTERN_INPUT)
    elapsed = time.monotonic() - started
    assert codes(found) == ["E_VALUE"]
    assert elapsed < 20, elapsed


# --- no values in messages --------------------------------------------------------------------


def test_messages_never_contain_the_checked_value() -> None:
    schema: JsonValue = {
        "type": "object",
        "properties": {
            "s": {"type": "integer"},
            "e": {"enum": ["a", "b"]},
            "c": {"const": "fixed"},
            "p": {"pattern": "^zzz$"},
            "m": {"maxLength": 2},
            "n": {"minimum": 100},
            "u": {"uniqueItems": True},
            "o": {"propertyNames": {"maxLength": 2}},
            "t": {"type": "string", "not": {"const": SECRET}},
        },
        "required": ["needed"],
        "additionalProperties": False,
    }
    value: JsonValue = {
        "s": SECRET,
        "e": SECRET,
        "c": SECRET,
        "p": SECRET,
        "m": SECRET,
        "n": 5,
        "u": [SECRET, SECRET],
        "o": {"xyz": SECRET},
        "t": SECRET,
    }
    found = validate(schema, value)
    assert len(found) >= 8
    assert SECRET not in repr(found)
    assert SECRET not in str([p.message for p in found])


def test_instance_keys_may_appear_in_paths_but_values_never() -> None:
    schema: JsonValue = {"additionalProperties": {"type": "integer"}}
    (problem,) = validate(schema, {"k": SECRET})
    assert problem.path == "/k"
    assert SECRET not in repr(problem)


def test_json_pointer_paths_are_escaped() -> None:
    schema: JsonValue = {"additionalProperties": {"type": "integer"}}
    (problem,) = validate(schema, {"a/b~c": "x"})
    assert problem.path == "/a~1b~0c"
    (inner,) = validate({"items": {"type": "integer"}}, [1, "x"])
    assert inner.path == "/1"


def test_remote_looking_text_inside_values_is_just_data(server: Server) -> None:
    schema: JsonValue = {"properties": {"u": {"type": "string"}}}
    assert validate(schema, {"u": server.url, "$ref": server.url}) == ()
    assert server.hits == []


def test_references_to_boolean_schemas() -> None:
    allow: JsonValue = {"properties": {"a": {"$ref": "#/$defs/yes"}}, "$defs": {"yes": True}}
    deny: JsonValue = {"properties": {"a": {"$ref": "#/$defs/no"}}, "$defs": {"no": False}}
    assert check_schema(allow) == ()
    assert validate(allow, {"a": 1}) == ()
    assert [p.path for p in validate(deny, {"a": 1})] == ["/a"]
    hidden: JsonValue = {"$ref": "#/x", "x": True}
    assert check_schema(hidden) == ()


def test_odd_ids_with_references_do_not_crash() -> None:
    for ident in ("http://[bad", "urn:x:y", "https://example.com/a b"):
        found = check_schema({"$id": ident, "properties": {"a": {"$ref": "#"}}})
        assert found
        assert set(codes(found)) == {"E_SCHEMA"}


def test_null_and_non_schema_reference_targets() -> None:
    for schema in (
        {"$ref": "#/x", "x": None},
        {"$ref": "#/x", "x": [1]},
        {"$ref": "#/x/0", "x": [5]},
        {"$ref": "#/properties", "properties": {"a": {"type": 5}}},
    ):
        assert check_schema(schema) != (), schema


def test_a_nearly_exhausted_stack_is_a_problem_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_args: object, **_kwargs: object) -> object:
        raise RecursionError

    monkeypatch.setattr(type(schemas._META), "iter_errors", explode)
    found = check_schema({"type": "string"})
    assert [(p.code, p.message) for p in found] == [("E_SCHEMA", "schema is too complex to check")]
