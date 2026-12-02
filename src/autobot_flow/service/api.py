"""The service API as a function from a request value to a response value. No socket in here.

Requests carry inputs only. Rules, autonomy, budgets, tools and models always come from the
workflow file and the run's stored config. The only place an item is answered is the operator
route (``_answer_item``).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import JsonValue
from pydantic_core import to_jsonable_python

from autobot_flow import __version__
from autobot_flow.app.workflow import Workflow
from autobot_flow.service.dispatcher import Dispatcher
from autobot_flow.service.settings import Scope, Tokens
from autobot_flow.spec.values import FlowError, digest
from autobot_flow.store.runs import Item

__all__ = ["ROUTES", "Api", "Request", "Response"]

log = logging.getLogger("autobot_flow.service")

_FIELD = re.compile(r"[a-z_]{1,30}")
_KEY = re.compile(r"[A-Za-z0-9._-]{1,64}")
_ID = r"[A-Za-z0-9]{1,32}"
_JSON = "application/json"


@dataclass(frozen=True)
class Request:
    """``headers`` have lowercase names; ``path`` has no query string."""

    method: str
    path: str
    headers: Mapping[str, str]
    body: bytes
    query: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Response:
    status: int
    body: JsonValue
    headers: Mapping[str, str] = field(default_factory=dict)


class _Reply(Exception):
    def __init__(self, status: int, code: str, message: str, headers: Mapping[str, str] = {}):
        super().__init__(code)
        self.response = Response(status, {"error": {"code": code, "message": message}}, headers)


Handler = Callable[["Api", Request, "re.Match[str]", "Scope | None"], Response]


def _route(method: str, pattern: str, scope: Scope | None) -> Callable[[Handler], Handler]:
    def add(handler: Handler) -> Handler:
        ROUTES.append((method, re.compile(pattern), scope, handler))
        return handler

    return add


ROUTES: list[tuple[str, re.Pattern[str], Scope | None, Handler]] = []


def _present(item: Item, scope: Scope | None) -> dict[str, JsonValue]:
    """An open item. Only ``operate`` sees details; ``submit`` sees fixed approval text only."""
    operate = scope == "operate"
    return {
        "id": item.id,
        "run": item.run,
        "step": item.step,
        "kind": item.kind,
        "prompt": item.prompt if operate or item.kind == "approval" else None,
        "details": item.details if operate else None,
    }


class Api:
    def __init__(
        self,
        workflow: Workflow,
        dispatcher: Dispatcher,
        tokens: Tokens,
        *,
        max_body: int = 1_048_576,
    ) -> None:
        self.workflow = workflow
        self.dispatcher = dispatcher
        self.tokens = tokens
        self.max_body = max_body

    def handle(self, request: Request) -> Response:
        """Never raises. Unexpected errors become a bare 500 and only the type name is logged."""
        try:
            return self._handle(request)
        except _Reply as reply:
            return reply.response
        except Exception as exc:
            log.error("internal error: %s", type(exc).__name__)
            return Response(500, {"error": {"code": "internal", "message": "internal error"}})

    def _handle(self, request: Request) -> Response:
        allowed: list[str] = []
        for method, pattern, scope, handler in ROUTES:
            match = pattern.fullmatch(request.path)
            if match is None:
                continue
            if method != request.method:
                allowed.append(method)
                continue
            granted: Scope | None = None
            if scope is not None:
                granted = self.tokens.scope_of(request.headers.get("authorization"))
                if granted is None:
                    raise _Reply(
                        401,
                        "unauthorized",
                        "a valid bearer token is required",
                        {"WWW-Authenticate": "Bearer"},
                    )
                if scope == "operate" and granted != "operate":
                    raise _Reply(403, "forbidden", "this needs the operator token")
            if len(request.body) > self.max_body:
                raise _Reply(413, "too_large", "the request body is too large")
            return handler(self, request, match, granted)
        if allowed:
            raise _Reply(
                405,
                "method_not_allowed",
                "that method isn't allowed here",
                {"Allow": ", ".join(sorted(set(allowed)))},
            )
        raise _Reply(404, "not_found", "no such route")

    # --- helpers -------------------------------------------------------------------------

    @staticmethod
    def _object(request: Request, allowed: set[str]) -> dict[str, Any]:
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind != _JSON:
            raise _Reply(415, "unsupported_media_type", f"send {_JSON}")
        try:
            body = json.loads(request.body)
        except (ValueError, RecursionError):
            raise _Reply(400, "bad_request", "the body must be valid JSON") from None
        if not isinstance(body, dict):
            raise _Reply(400, "bad_request", "the body must be a JSON object")
        for name in body:
            if name not in allowed:
                # Name the field only when it looks like a plain field name; never echo odd text.
                shown = f"field {name!r}" if _FIELD.fullmatch(name) else "field"
                raise _Reply(
                    400, "bad_request", f"unknown {shown}; allowed: " + ", ".join(sorted(allowed))
                )
        return body

    def _warnings(self) -> list[JsonValue]:
        found: Mapping[str, str] = self.workflow.forecast()
        messages: list[JsonValue] = []
        for name, outcome in found.items():
            if outcome == "holds":
                messages.append(f"tool {name} will always be held for a person")
            elif outcome == "blocked":
                messages.append(f"tool {name} will always be blocked by a rule")
        return messages

    def _unavailable(self, error: FlowError) -> _Reply:
        return _Reply(503, "unavailable", str(error))

    # --- routes --------------------------------------------------------------------------

    @_route("GET", "/healthz", None)
    def _healthz(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        return Response(200, {"status": "ok"})

    @_route("GET", "/readyz", None)
    def _readyz(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        held = self.dispatcher.held_items()
        if self.dispatcher.draining:
            return Response(503, {"ready": False, "held_items": held})
        return Response(200, {"ready": True, "held_items": held})

    @_route("GET", "/v1/info", "submit")
    def _info(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        try:
            forecast: JsonValue = dict(self.workflow.forecast())
        except FlowError as exc:
            raise self._unavailable(exc) from None
        return Response(
            200,
            {
                "version": __version__,
                "autonomy": self.workflow.config.autonomy,
                "inputs": [*sorted(self.workflow.config.inputs)],
                "forecast": forecast,
                "answering_enabled": self.tokens.open_access or self.tokens.operate is not None,
            },
        )

    @_route("POST", "/v1/runs", "submit")
    def _submit(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        key = request.headers.get("idempotency-key")
        if key is not None and not _KEY.fullmatch(key):
            raise _Reply(400, "bad_request", "Idempotency-Key must be 1-64 of A-Z a-z 0-9 . _ -")
        body = self._object(request, {"inputs"})
        inputs = body.get("inputs", {})
        if not isinstance(inputs, dict):
            raise _Reply(400, "bad_request", "inputs must be a JSON object")
        try:
            run, created = self.workflow.create_run(inputs, key=key, actor=scope or "")
            warnings = self._warnings()
        except FlowError as exc:
            if all(problem.code == "E_INPUT" for problem in exc.problems):
                raise _Reply(400, "bad_request", str(exc)) from None
            raise self._unavailable(exc) from None
        store = self.workflow.store
        if key is None:
            store.log(run, "submitted", scope or "")
        elif not created and store.submission_digest(key) != digest(inputs):
            raise _Reply(409, "conflict", "that Idempotency-Key was used with different inputs")
        if created:
            self.dispatcher.wake()
        status = store.run(run).status
        return Response(
            202 if created else 200,
            {
                "run_id": run,
                "status": status,
                "active": run in self.dispatcher.active or status == "running",
                "warnings": warnings,
            },
        )

    @_route("GET", "/v1/runs", "submit")
    def _runs(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        text = request.query.get("limit", "50")
        if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 200:
            raise _Reply(400, "bad_request", "limit must be a number from 1 to 200")
        active = self.dispatcher.active
        runs: list[JsonValue] = [
            {"id": s.id, "created": s.created, "status": s.status, "active": s.id in active}
            for s in self.workflow.store.summaries(int(text))
        ]
        return Response(200, {"runs": runs})

    @_route("GET", f"/v1/runs/({_ID})", "submit")
    def _run(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        store = self.workflow.store
        try:
            record = store.run(match.group(1))
        except KeyError:
            raise _Reply(404, "not_found", "no such run") from None
        steps = store.steps(record.id)
        result_step = json.loads(record.plan).get("result_step")
        output: JsonValue = None
        if record.status == "completed" and result_step in steps:
            output = steps[result_step].output
        # Step errors can embed tool arguments, so only ``operate`` may read them.
        operate = scope == "operate"
        errors: dict[str, JsonValue] = (
            {name: step.error for name, step in steps.items() if step.status == "failed"}
            if operate
            else {}
        )
        items: list[JsonValue] = [_present(i, scope) for i in store.open_items(record.id)]
        return Response(
            200,
            {
                "id": record.id,
                "created": record.created,
                "status": record.status,
                "active": record.id in self.dispatcher.active,
                "steps": [
                    {"id": s.id, "status": s.status, "error": s.error if operate else None}
                    for s in steps.values()
                ],
                "usage": record.usage,
                "errors": errors,
                "review": record.review,
                "output": output,
                "items": items,
            },
        )

    @_route("GET", "/v1/items", "submit")
    def _items(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        items: list[JsonValue] = [_present(i, scope) for i in self.workflow.store.open_items()]
        return Response(200, {"items": items})

    @_route("POST", f"/v1/items/({_ID})/answer", "operate")
    def _answer_item(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        body = self._object(request, {"answer"})
        text = body.get("answer")
        if not isinstance(text, str):
            raise _Reply(400, "bad_request", "answer must be a string")
        try:
            item = self.workflow.store.answer(match.group(1), text, actor=scope)  # operator-answer
        except KeyError:
            raise _Reply(404, "not_found", "no such item") from None
        except ValueError as exc:
            conflict = "already answered" in str(exc)
            raise _Reply(
                409 if conflict else 400, "conflict" if conflict else "bad_request", str(exc)
            ) from None
        self.dispatcher.wake()
        return Response(200, {"item": item.id, "run": item.run, "status": "answered"})

    @_route("POST", f"/v1/runs/({_ID})/resume", "operate")
    def _resume(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        run = match.group(1)
        try:
            self.workflow.store.run(run)
        except KeyError:
            raise _Reply(404, "not_found", "no such run") from None
        if not self.dispatcher.requeue(run):
            raise _Reply(409, "conflict", "only a failed run that isn't active can be resumed")
        return Response(202, {"run_id": run, "status": "running"})

    @_route("GET", "/v1/simulation", "submit")
    def _simulation(self, request: Request, match: re.Match[str], scope: Scope | None) -> Response:
        try:
            report = self.workflow.simulate()
        except FlowError as exc:
            raise self._unavailable(exc) from None
        return Response(200, to_jsonable_python(report))
