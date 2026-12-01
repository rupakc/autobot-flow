"""Builders for the API tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from service_support import Script, final, make

from autobot_flow import Workflow
from autobot_flow.service.api import Api, Request
from autobot_flow.service.dispatcher import Dispatcher
from autobot_flow.service.settings import Tokens

SUBMIT, OPERATOR = "s" * 24, "o" * 24
JSON = {"content-type": "application/json"}


def api_for(
    tmp_path: Path,
    *tools: Any,
    replies: Any = None,
    operator: bool = True,
    **config: Any,
) -> tuple[Api, Workflow, Dispatcher]:
    workflow, plan = make(tmp_path, Script(replies or [final("ok")]), *tools, **config)
    workflow.save_plan(plan)
    dispatcher = Dispatcher(workflow)
    tokens = Tokens(submit=SUBMIT, operate=OPERATOR if operator else None)
    return Api(workflow, dispatcher, tokens), workflow, dispatcher


def req(
    method: str,
    path: str,
    token: str | None = None,
    body: Any = None,
    query: dict[str, str] | None = None,
    **headers: str,
) -> Request:
    base = {"authorization": f"Bearer {token}"} if token else {}
    raw = b"" if body is None else json.dumps(body).encode()
    return Request(method, path, {**base, **headers}, raw, query or {})
