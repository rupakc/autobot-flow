"""The ``autobot-flow serve`` command."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from types import FrameType
from urllib.parse import urlsplit

from autobot_flow.app.workflow import Workflow
from autobot_flow.service.api import Api
from autobot_flow.service.dispatcher import Dispatcher
from autobot_flow.service.lock import StateLock, StateLockError
from autobot_flow.service.server import make_server
from autobot_flow.service.settings import ServiceSettings, load_tokens

__all__ = ["probe", "resolve", "serve_command", "state_dir_option", "stop_handler"]

OK, FAILED, USAGE = 0, 1, 2
log = logging.getLogger("autobot_flow.service")


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def state_dir_option(args: argparse.Namespace, env: Mapping[str, str]) -> Path | None:
    """The state directory from ``--state-dir`` or ``AUTOBOT_FLOW_STATE_DIR``, if either is set."""
    text = args.state_dir or env.get("AUTOBOT_FLOW_STATE_DIR")
    return Path(text) if text else None


def resolve(
    args: argparse.Namespace, workflow: Workflow, env: Mapping[str, str]
) -> ServiceSettings:
    """Flags win over ``AUTOBOT_FLOW_HOST`` and ``AUTOBOT_FLOW_PORT``. Raises ValueError."""
    host = args.host or env.get("AUTOBOT_FLOW_HOST") or "127.0.0.1"
    try:
        port = int(args.port if args.port is not None else env.get("AUTOBOT_FLOW_PORT", "8080"))
    except ValueError:
        raise ValueError("the port must be a number") from None
    if not 0 <= port <= 65535:
        raise ValueError("the port must be from 0 to 65535")
    if args.workers < 1:
        raise ValueError("--workers must be at least 1")
    if args.drain_seconds < 0:
        raise ValueError("--drain-seconds can't be negative")
    return ServiceSettings(
        host=host,
        port=port,
        state_dir=workflow.state_dir,
        workers=args.workers,
        drain_seconds=args.drain_seconds,
        allow_fully_autonomous=args.allow_fully_autonomous,
        require_no_holds=args.require_no_holds,
    )


def stop_handler(stop: threading.Event) -> Callable[[int, FrameType | None], None]:
    """A signal handler that only asks the service to stop."""

    def handler(signum: int, frame: FrameType | None) -> None:
        stop.set()

    return handler


def probe(url: str) -> int:
    """Used by the container health check: 0 if ``<url>/healthz`` says ok."""
    if urlsplit(url).scheme not in ("http", "https"):
        _say("Error: the probe address must start with http:// or https://")
        return USAGE
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/healthz", timeout=3) as reply:
            ok = json.loads(reply.read()).get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        ok = False
    if ok:
        print("ok")
        return OK
    _say("the service is not answering")
    return FAILED


def _configure_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            stream=sys.stderr,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )


def serve_command(
    args: argparse.Namespace,
    workflow: Workflow,
    env: Mapping[str, str],
    stop: threading.Event | None = None,
    ready: Callable[[str, int], None] | None = None,
) -> int:
    """Check, start and run the service until ``stop`` is set (SIGTERM or SIGINT by default)."""
    try:
        settings = resolve(args, workflow, env)
        plan = workflow.load_plan()  # the service never plans
        label = workflow.config.autonomy
        if label == "fully-autonomous" and not settings.allow_fully_autonomous:
            raise ValueError(
                "this workflow is fully-autonomous; start with --allow-fully-autonomous to "
                "confirm that is intended (the file's setting is never changed)"
            )
        forecast = workflow.forecast(plan)
        always_held = sorted(name for name, outcome in forecast.items() if outcome == "holds")
        if settings.require_no_holds and always_held:
            raise ValueError(
                "--require-no-holds: these tools would always be held for a person: "
                + ", ".join(always_held)
            )
        tokens = load_tokens(env, no_auth=args.no_auth, host=settings.host)
        answering = tokens.open_access or tokens.operate is not None
        if args.check:
            report = {
                "autonomy": label,
                "forecast": dict(forecast),
                "inputs": sorted(workflow.config.inputs),
                "answering_enabled": answering,
            }
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                _say(f"Autonomy: {label}")
                for name, outcome in forecast.items():
                    _say(f"  {name}: {outcome}")
                _say(f"Answering over the API: {'on' if answering else 'off (use the CLI)'}")
            return OK
        if not tokens.open_access and tokens.submit is None:
            raise ValueError(
                "set AUTOBOT_FLOW_SERVICE_TOKEN (or _FILE), or use --no-auth on a loopback address"
            )
    except (ValueError, OSError) as exc:
        _say(f"Error: {exc}")
        return USAGE
    lock = StateLock(settings.state_dir)
    try:
        lock.acquire()
    except StateLockError as exc:
        _say(f"Error: {exc}")
        return USAGE
    _configure_logging()
    stopping = stop or threading.Event()
    if stop is None:
        for name in ("SIGINT", "SIGTERM"):
            number = getattr(signal, name, None)
            if number is not None:
                signal.signal(number, stop_handler(stopping))
    dispatcher = Dispatcher(workflow, workers=settings.workers, max_claims=settings.max_claims)
    api = Api(workflow, dispatcher, tokens, max_body=settings.max_body)
    try:
        server = make_server(api, settings.host, settings.port, max_body=settings.max_body)
    except OSError as exc:
        lock.release()
        _say(f"Error: can't listen on {settings.host}:{settings.port} ({exc.strerror or 'failed'})")
        return USAGE
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    workflow.store.log(
        "",
        "started",
        "service",
        {"autonomy": label, "fully_autonomous_acknowledged": settings.allow_fully_autonomous},
    )
    log.info("serving %s on %s:%d (state %s)", label, settings.host, port, settings.state_dir)
    if not tokens.open_access and tokens.operate is None:
        log.info("no operator token: held items can only be answered with the command line")
    if tokens.open_access:
        log.warning("--no-auth: every caller on this loopback address can approve actions")
    dispatcher.start()
    thread.start()
    if ready is not None:
        ready(settings.host, port)
    try:
        stopping.wait()
        log.info("stopping; waiting up to %s seconds for running steps", settings.drain_seconds)
        if not dispatcher.stop(settings.drain_seconds):
            log.warning("some runs were still working; they resume on the next start")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        lock.release()
    return OK
