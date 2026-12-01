"""Helpers to start the real service in a thread and talk to it over loopback."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from flow_helpers import Script
from plan_support import write_plan

from autobot_flow.app import cli
from autobot_flow.app.workflow import Workflow
from autobot_flow.service import main as service_main
from autobot_flow.spec.config import load_config

TOKEN = "t" * 24
OPERATOR = "p" * 24
TOOLS = "from autobot_flow import tool\n\n\n@tool\ndef send() -> str:\n    return 'sent'\n"


class Models:
    """Replaces model creation so no provider is ever contacted."""

    def __init__(self) -> None:
        self.script = Script([])
        self.created = 0

    def __call__(self, spec: Any) -> Script:
        self.created += 1
        return self.script


def make_project(root: Path, extra: str = "", plan: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "tools.py").write_text(TOOLS, encoding="utf-8")
    path = root / "autobot.yaml"
    path.write_text(
        "goal: Say hello\nmodels: {default: fake:x}\ntools: [tools.py]\n" + extra,
        encoding="utf-8",
    )
    if plan:
        write_plan(load_config(path), root, ["send"])
    return path


def call(url: str, token: str | None, body: Any = None) -> tuple[int, Any]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@dataclass
class Running:
    base: str
    flow: Workflow
    stop: threading.Event
    thread: threading.Thread
    codes: list[int] = field(default_factory=list)

    def shut_down(self) -> None:
        self.stop.set()
        self.thread.join(10)


def start(project: Path, *more: str, env: dict[str, str] | None = None) -> Running:
    stop, ready = threading.Event(), threading.Event()
    ports: list[int] = []
    codes: list[int] = []
    args = cli._parser().parse_args(["serve", "-c", str(project), "--port", "0", *more])
    flow = Workflow.from_file(project, state_dir=service_main.state_dir_option(args, {}))
    merged = {"AUTOBOT_FLOW_SERVICE_TOKEN": TOKEN, **(env or {})}

    def on_ready(host: str, port: int) -> None:
        ports.append(port)
        ready.set()

    def work() -> None:
        codes.append(service_main.serve_command(args, flow, merged, stop, on_ready))

    thread = threading.Thread(target=work)
    thread.start()
    if not ready.wait(30):
        stop.set()
        thread.join(5)
        raise AssertionError("the service did not start")
    return Running(f"http://127.0.0.1:{ports[0]}", flow, stop, thread, codes)
