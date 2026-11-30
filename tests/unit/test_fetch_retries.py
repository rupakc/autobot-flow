"""Download retries, tested against a local HTTP server (no real network)."""

from __future__ import annotations

import hashlib
import http.client
import http.server
import io
import tarfile
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import helpers
import pytest
from support import load_script

Responder = Callable[[http.server.BaseHTTPRequestHandler], None]


def ok(body: bytes) -> Responder:
    def respond(h: http.server.BaseHTTPRequestHandler) -> None:
        h.send_response(200)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    return respond


def status(code: int, message: str = "x") -> Responder:
    def respond(h: http.server.BaseHTTPRequestHandler) -> None:
        h.send_response(code, message)
        h.send_header("Content-Length", "0")
        h.end_headers()

    return respond


def redirect(location: str) -> Responder:
    def respond(h: http.server.BaseHTTPRequestHandler) -> None:
        h.send_response(302)
        h.send_header("Location", location)
        h.send_header("Content-Length", "0")
        h.end_headers()

    return respond


def truncated(h: http.server.BaseHTTPRequestHandler) -> None:
    h.send_response(200)
    h.send_header("Content-Length", "100")
    h.end_headers()
    h.wfile.write(b"only ten b")
    h.close_connection = True


def slow(h: http.server.BaseHTTPRequestHandler) -> None:
    time.sleep(1.0)
    ok(b"late")(h)


class Server:
    def __init__(self, routes: dict[str, list[Responder]]) -> None:
        self.hits: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.hits.append(self.path)
                queue = routes[self.path]
                (queue.pop(0) if len(queue) > 1 else queue[0])(self)

            def log_message(self, *args: object) -> None:
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def serve() -> Iterator[Callable[[dict[str, list[Responder]]], Server]]:
    servers: list[Server] = []

    def start(routes: dict[str, list[Responder]]) -> Server:
        servers.append(Server(routes))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


@pytest.fixture(scope="module")
def fg() -> ModuleType:
    return load_script("fetch_gitleaks")


def fetch(fg: ModuleType, server: Server, dest: Path, **kwargs: object) -> list[float]:
    waits: list[float] = []
    fg.download(
        server.url + "/release/x",
        dest,
        schemes=("http",),
        sleep=waits.append,
        timeout=kwargs.pop("timeout", 5),
        **kwargs,
    )
    return waits


def test_an_expired_redirect_link_is_retried_from_the_original_url(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    server = serve(
        {
            "/release/x": [redirect("/cdn/1"), redirect("/cdn/2")],
            "/cdn/1": [status(618, "jwt:expired")],
            "/cdn/2": [ok(b"data")],
        }
    )
    waits = fetch(fg, server, tmp_path / "out")
    assert (tmp_path / "out").read_bytes() == b"data"
    assert server.hits == ["/release/x", "/cdn/1", "/release/x", "/cdn/2"]  # a fresh redirect
    assert waits == [1.0]


@pytest.mark.parametrize("code", [404, 401, 403, 400, 410, 600])
def test_final_client_errors_are_not_retried(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path, code: int
) -> None:
    server = serve({"/release/x": [status(code)]})
    with pytest.raises(urllib.error.HTTPError) as caught:
        fetch(fg, server, tmp_path / "out")
    assert caught.value.code == code
    assert server.hits == ["/release/x"]
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("code", [408, 429, 500, 502, 503, 504, 618])
def test_temporary_statuses_are_retried(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path, code: int
) -> None:
    server = serve({"/release/x": [status(code), ok(b"fine")]})
    fetch(fg, server, tmp_path / "out")
    assert (tmp_path / "out").read_bytes() == b"fine" and len(server.hits) == 2


def test_a_truncated_body_is_retried_and_never_written(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    server = serve({"/release/x": [truncated, ok(b"complete")]})
    fetch(fg, server, tmp_path / "out")
    assert (tmp_path / "out").read_bytes() == b"complete"
    always = serve({"/release/x": [truncated]})
    with pytest.raises(http.client.IncompleteRead):
        fetch(fg, always, tmp_path / "never")
    assert not (tmp_path / "never").exists()  # a partial download is never kept


def test_a_timeout_is_retried(fg: ModuleType, serve: Callable[..., Server], tmp_path: Path) -> None:
    server = serve({"/release/x": [slow, ok(b"quick")]})
    fetch(fg, server, tmp_path / "out", timeout=0.2)
    assert (tmp_path / "out").read_bytes() == b"quick"


def test_connection_errors_are_retried_until_the_limit(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    server = serve({"/release/x": [ok(b"x")]})
    server.close()  # nothing listens any more: connection refused
    waits: list[float] = []
    with pytest.raises(OSError):
        fg.download(
            server.url + "/release/x", tmp_path / "o", schemes=("http",), sleep=waits.append
        )
    assert waits == [1.0, 2.0, 4.0]  # four attempts


def test_retries_stop_at_the_attempt_limit(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    server = serve({"/release/x": [status(503)]})
    with pytest.raises(urllib.error.HTTPError):
        fetch(fg, server, tmp_path / "out", attempts=3)
    assert len(server.hits) == 3


def test_retries_stop_at_the_total_time_limit(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    server = serve({"/release/x": [status(503)]})
    ticks = iter(range(0, 1000, 50))  # the fake clock jumps 50 s per reading
    with pytest.raises(urllib.error.HTTPError):
        fetch(fg, server, tmp_path / "out", total=60, clock=lambda: next(ticks))
    assert len(server.hits) == 2


def test_only_https_is_accepted_by_default(fg: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(OSError, match="https"):
        fg.download("http://127.0.0.1:9/x", tmp_path / "out")


def _archive(payload: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("gitleaks")
        info.size = len(payload)
        t.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def test_a_wrong_checksum_is_not_retried_and_stops_everything(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    server = serve({"/release/x": [ok(_archive(b"tampered"))]})
    checksums = {"linux/x64": ("gitleaks_x.tar.gz", hashlib.sha256(b"something else").hexdigest())}

    def download(url: str, dest: Path) -> None:
        fg.download(server.url + "/release/x", dest, schemes=("http",), sleep=lambda s: None)

    with pytest.raises(fg.FetchError, match="checksum"):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)
    assert server.hits == ["/release/x"]
    assert not list(tmp_path.rglob("gitleaks")) and not list(tmp_path.rglob("*.tar.gz"))


def test_http_exceptions_become_a_fetch_error(fg: ModuleType, tmp_path: Path) -> None:
    def download(url: str, dest: Path) -> None:
        raise http.client.BadStatusLine("garbage")

    checksums = {"linux/x64": ("gitleaks_x.tar.gz", "0" * 64)}
    with pytest.raises(fg.FetchError, match="download"):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)


def test_a_failed_download_is_tried_once_per_session_not_once_per_test(
    fg: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[str] = []

    def refuse(*args: object, **kwargs: object) -> Path:
        attempts.append("one full set of downloads")
        raise fg.FetchError("offline")

    monkeypatch.setattr(fg, "ensure_gitleaks", refuse)
    monkeypatch.setattr("support.load_script", lambda name: fg)
    monkeypatch.setattr(helpers, "_GITLEAKS", {})
    for _ in range(3):
        with pytest.raises(pytest.fail.Exception):
            helpers.get_gitleaks(Path("/nonexistent"))
    assert attempts == ["one full set of downloads"]
