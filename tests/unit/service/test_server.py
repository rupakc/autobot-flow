"""The real server on a loopback socket."""

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from api_support import JSON, SUBMIT, api_for
from service_support import wait_until

from autobot_flow import Workflow
from autobot_flow.service.api import Api
from autobot_flow.service.server import make_server


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[str, Workflow, Api]]:
    api, workflow, _ = api_for(tmp_path)
    server = make_server(api, "127.0.0.1", 0, timeout=2.0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", workflow, api
    server.shutdown()
    server.server_close()
    thread.join(5)


def fetch(
    url: str,
    token: str | None = None,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    method: str | None = None,
) -> tuple[int, Any, Message]:
    auth = {"Authorization": f"Bearer {token}"} if token else {}
    request = urllib.request.Request(
        url, data=data, headers={**auth, **(headers or {})}, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as r:
            return r.status, json.loads(r.read()), r.headers
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), e.headers


def raw(base: str, payload: bytes) -> bytes:
    host, port = base.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(payload)
        sock.shutdown(socket.SHUT_WR)
        chunks = []
        while chunk := sock.recv(4096):
            chunks.append(chunk)
    return b"".join(chunks)


def test_health_and_auth_over_a_real_socket(served: Any) -> None:
    base, _, _ = served
    assert fetch(base + "/healthz")[:2] == (200, {"status": "ok"})
    assert fetch(base + "/v1/runs")[0] == 401
    status, _, headers = fetch(base + "/v1/runs", SUBMIT)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert headers["Content-Type"] == "application/json" and headers["Connection"] == "close"
    assert "Python" not in headers["Server"]


def test_submit_over_http_round_trip(served: Any) -> None:
    base, workflow, _ = served
    body = json.dumps({"inputs": {}}).encode()
    status, reply, _ = fetch(base + "/v1/runs", SUBMIT, body, JSON)
    assert status == 202
    run = reply["run_id"]
    status, detail, _ = fetch(f"{base}/v1/runs/{run}", SUBMIT)
    assert status == 200 and detail["status"] == "running"
    assert workflow.runs()[0].id == run


def test_unauthorized_response_carries_challenge(served: Any) -> None:
    base, _, _ = served
    status, body, headers = fetch(base + "/v1/info")
    assert status == 401 and headers["WWW-Authenticate"] == "Bearer"
    assert body["error"]["code"] == "unauthorized"


def test_other_methods_get_json_405(served: Any) -> None:
    base, _, _ = served
    status, body, _ = fetch(base + "/v1/runs", SUBMIT, method="DELETE")
    assert status == 405 and body["error"]["code"] == "method_not_allowed"


def test_oversize_body_is_rejected_before_reading(served: Any) -> None:
    base, _, _ = served
    reply = raw(
        base,
        b"POST /v1/runs HTTP/1.0\r\nContent-Length: 2000000\r\n"
        b"Content-Type: application/json\r\n\r\n{}",
    )
    assert reply.startswith(b"HTTP/1.0 413")


def test_missing_and_bad_content_length_on_post(served: Any) -> None:
    base, _, _ = served
    assert raw(base, b"POST /v1/runs HTTP/1.0\r\n\r\n").startswith(b"HTTP/1.0 411")
    assert raw(base, b"POST /v1/runs HTTP/1.0\r\nContent-Length: abc\r\n\r\n").startswith(
        b"HTTP/1.0 400"
    )
    assert raw(base, b"POST /v1/runs HTTP/1.0\r\nContent-Length: 50\r\n\r\n{}").startswith(
        b"HTTP/1.0 400"
    )


def test_garbage_request_gets_a_json_error_not_html(served: Any) -> None:
    base, _, _ = served
    reply = raw(base, b"NOT HTTP AT ALL\r\n\r\n")
    assert b"<html" not in reply.lower()
    assert b'"error"' in reply


def test_slow_client_times_out_quietly(served: Any) -> None:
    base, _, _ = served
    host, port = base.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=10) as sock:
        sock.sendall(b"POST /v1/runs HTTP/1.0\r\nContent-Length: 10\r\n\r\n{")
        assert sock.recv(4096) == b""
    assert fetch(base + "/healthz")[0] == 200


def test_logs_contain_method_path_status_only(
    served: Any, caplog: pytest.LogCaptureFixture
) -> None:
    base, _, _ = served
    caplog.set_level("INFO", logger="autobot_flow.service")
    fetch(base + "/v1/runs?limit=5", SUBMIT, headers={"X-Custom": "HEADERVALUE"})
    wait_until(lambda: "GET /v1/runs 200" in caplog.text)
    text = caplog.text
    assert SUBMIT not in text and "HEADERVALUE" not in text and "limit=5" not in text


def test_malformed_json_is_400_not_500(served: Any) -> None:
    base, _, _ = served
    status, body, _ = fetch(base + "/v1/runs", SUBMIT, b"{nope", JSON)
    assert status == 400 and body["error"]["code"] == "bad_request"


def test_handle_error_logs_the_type_only(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    api, _, _ = api_for(tmp_path)
    server = make_server(api, "127.0.0.1", 0)
    caplog.set_level("ERROR", logger="autobot_flow.service")
    try:
        raise RuntimeError("TOKEN-IN-TEXT")
    except RuntimeError:
        server.handle_error(None, ("127.0.0.1", 1))
    server.server_close()
    assert "RuntimeError" in caplog.text and "TOKEN-IN-TEXT" not in caplog.text


def test_non_loopback_bind_is_not_checked_by_this_function(tmp_path: Path) -> None:
    api, _, _ = api_for(tmp_path)
    server = make_server(api, "0.0.0.0", 0)  # settings, not the server, require a token
    server.server_close()


def test_ipv6_loopback_binds(tmp_path: Path) -> None:
    api, _, _ = api_for(tmp_path)
    try:
        server = make_server(api, "::1", 0)
    except OSError:
        pytest.skip("this machine has no IPv6 loopback")
    server.server_close()


def test_head_is_not_allowed_and_sends_no_body(served: Any) -> None:
    base, _, _ = served
    reply = raw(base, b"HEAD /healthz HTTP/1.0\r\n\r\n")
    assert reply.startswith(b"HTTP/1.0 405") and reply.endswith(b"\r\n\r\n")
