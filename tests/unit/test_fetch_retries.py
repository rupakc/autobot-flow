"""Download retries, tested against a local HTTP server (no real network)."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import http.server
import io
import socket
import ssl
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
    now = [0.0]

    def slow_failure(h: http.server.BaseHTTPRequestHandler) -> None:
        now[0] += 40  # the fake clock: each request takes 40 s; moved before the client can reply
        status(503)(h)

    server = serve({"/release/x": [slow_failure]})
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    with pytest.raises((urllib.error.HTTPError, TimeoutError)):
        fg.download(
            server.url + "/release/x",
            tmp_path / "out",
            total=60,
            schemes=("http",),
            sleep=wait,
            clock=lambda: now[0],
        )
    assert len(server.hits) == 2 and waits == [1.0]


# --- one deadline for everything ------------------------------------------------------------


def drip(head: bytes, body: bytes) -> Responder:
    """Send `head` at once, then `body` one byte at a time, each well inside a socket timeout."""

    def respond(h: http.server.BaseHTTPRequestHandler) -> None:
        h.close_connection = True
        try:
            h.wfile.write(head)
            for byte in body:
                time.sleep(0.1)
                h.wfile.write(bytes([byte]))
        except OSError:
            pass  # the client gave up, as it should

    return respond


def pause(seconds: float, then: Responder) -> Responder:
    def respond(h: http.server.BaseHTTPRequestHandler) -> None:
        time.sleep(seconds)
        with contextlib.suppress(OSError):  # the client gave up, as it should
            then(h)

    return respond


FULL = b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n"
CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
SLOW = {
    "body": {"/release/x": [drip(FULL, b"x" * 40)]},
    "body-without-length": {"/release/x": [drip(b"HTTP/1.0 200 OK\r\n\r\n", b"x" * 40)]},
    "chunked": {"/release/x": [drip(CHUNKED, b"1\r\nx\r\n" * 6 + b"0\r\n\r\n")]},
    "headers": {"/release/x": [drip(b"", b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")]},
    "redirects": {
        "/release/x": [pause(0.7, redirect("/cdn/1"))],
        "/cdn/1": [pause(0.7, redirect("/cdn/2"))],
        "/cdn/2": [pause(2.0, ok(b"late"))],
    },
}


@pytest.mark.parametrize("routes", SLOW.values(), ids=SLOW.keys())
def test_a_slow_server_cannot_pass_the_deadline(
    fg: ModuleType,
    serve: Callable[..., Server],
    tmp_path: Path,
    routes: dict[str, list[Responder]],
) -> None:
    server = serve(routes)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        fetch(fg, server, tmp_path / "out", total=1.0)
    assert time.monotonic() - start < 2.5  # one second, and room for a busy computer
    assert server.hits.count("/release/x") == 1 and not (tmp_path / "out").exists()


def test_a_slow_dns_lookup_cannot_pass_the_deadline(
    fg: ModuleType,
    serve: Callable[..., Server],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lookup ignores socket timeouts, so the caller must stop waiting for it."""
    server = serve({"/release/x": [ok(b"late")]})
    real = socket.getaddrinfo

    def slow_lookup(*args: object, **kwargs: object) -> object:
        time.sleep(3)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "getaddrinfo", slow_lookup)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        fetch(fg, server, tmp_path / "out", total=0.5)
    assert time.monotonic() - start < 2
    assert not (tmp_path / "out").exists()


def test_socket_timeouts_never_exceed_the_time_left(
    fg: ModuleType,
    serve: Callable[..., Server],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = serve(
        {
            "/release/x": [pause(0.3, redirect("/cdn/1"))],
            "/cdn/1": [drip(FULL, b"x" * 20), ok(b"done")],  # truncated, so there is a retry
        }
    )
    total = 10.0
    start = time.monotonic()
    seen: list[tuple[float, float]] = []

    class Recording(socket.socket):
        def settimeout(self, value: float | None) -> None:
            seen.append((float("inf") if value is None else value, time.monotonic() - start))
            super().settimeout(value)

        def recv_into(self, *args: object) -> int:
            active = self.gettimeout()  # what this receive waits for, whenever it was set
            seen.append((float("inf") if active is None else active, time.monotonic() - start))
            return super().recv_into(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "socket", Recording)
    fetch(fg, server, tmp_path / "out", total=total, timeout=60)
    client = [(value, at) for value, at in seen if value != float("inf")]
    assert (tmp_path / "out").read_bytes() == b"done"
    assert len(client) >= 4  # two attempts with two connections each
    for value, at in client:
        assert value <= total - at + 1, (value, at)  # room for a busy computer


def test_data_that_arrives_after_the_deadline_is_never_used(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    now = [0.0]

    def late(h: http.server.BaseHTTPRequestHandler) -> None:
        now[0] = 100.0
        ok(b"late")(h)

    server = serve({"/release/x": [late]})
    with pytest.raises(TimeoutError):
        fetch(fg, server, tmp_path / "out", total=60, clock=lambda: now[0])
    assert server.hits == ["/release/x"] and not (tmp_path / "out").exists()


def test_a_wait_that_oversleeps_does_not_start_another_request(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    now = [0.0]
    server = serve({"/release/x": [status(503), ok(b"late")]})

    def oversleep(seconds: float) -> None:
        now[0] += 100

    with pytest.raises(TimeoutError):
        fg.download(
            server.url + "/release/x",
            tmp_path / "out",
            total=60,
            schemes=("http",),
            sleep=oversleep,
            clock=lambda: now[0],
        )
    assert server.hits == ["/release/x"] and not (tmp_path / "out").exists()


# --- only temporary network failures are retried; writing is outside the retries ----------------


@pytest.mark.parametrize("looks_temporary", [False, True])
def test_a_local_write_error_downloads_only_once(
    fg: ModuleType,
    serve: Callable[..., Server],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    looks_temporary: bool,
) -> None:
    """Even a write that times out (a network drive) must not cause another download."""
    server = serve({"/release/x": [ok(b"data")]})

    def time_out(self: Path, data: bytes) -> int:
        raise TimeoutError(errno.ETIMEDOUT, "the drive timed out")

    if looks_temporary:
        monkeypatch.setattr(Path, "write_bytes", time_out)
    with pytest.raises(TimeoutError if looks_temporary else FileNotFoundError):
        fetch(fg, server, tmp_path / "no-such-folder" / "out")
    assert server.hits == ["/release/x"]


CERTIFICATE = ssl.SSLCertVerificationError(1, "certificate verify failed")


@pytest.mark.parametrize(
    ("failure", "attempts"),
    [
        (CERTIFICATE, 1),
        (ssl.SSLError(1, "wrong version number"), 1),
        (PermissionError(errno.EACCES, "denied"), 1),
        (OSError(errno.ENOSPC, "disk full"), 1),
        (http.client.BadStatusLine("garbage"), 1),
        (ConnectionResetError(errno.ECONNRESET, "reset"), 4),
        (TimeoutError("timed out"), 4),
        (OSError(errno.ENETUNREACH, "network unreachable"), 4),
        (socket.gaierror(socket.EAI_AGAIN, "try again"), 4),
        (ssl.SSLEOFError(8, "connection dropped during TLS"), 4),
        (http.client.RemoteDisconnected("closed"), 4),
    ],
    ids=lambda v: str(v) if isinstance(v, int) else type(v).__name__,
)
def test_only_temporary_connection_failures_are_retried(
    fg: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    attempts: int,
) -> None:
    """Through the real urllib path, which wraps connection errors in URLError."""
    tried: list[int] = []

    def connect(self: http.client.HTTPSConnection) -> None:
        tried.append(1)
        raise failure

    monkeypatch.setattr(http.client.HTTPSConnection, "connect", connect)
    with pytest.raises((OSError, http.client.HTTPException)):
        fg.download("https://example.invalid/x", tmp_path / "out", sleep=lambda s: None)
    assert len(tried) == attempts


def test_a_redirect_away_from_the_allowed_schemes_is_refused(
    fg: ModuleType, serve: Callable[..., Server], tmp_path: Path
) -> None:
    """An FTP connection would ignore the deadline's socket timeouts."""
    server = serve({"/release/x": [redirect("ftp://127.0.0.1:9/x")]})
    with pytest.raises(OSError, match="only https downloads"):
        fetch(fg, server, tmp_path / "out")
    assert server.hits == ["/release/x"]


@pytest.mark.parametrize("length", [True, False], ids=["with-length", "without-length"])
def test_a_download_that_is_too_large_stops_at_once(
    fg: ModuleType,
    serve: Callable[..., Server],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    length: bool,
) -> None:
    monkeypatch.setattr(fg, "MAX_DOWNLOAD", 100, raising=False)
    endless = drip(b"HTTP/1.0 200 OK\r\n\r\n" + b"x" * 101, b"")
    server = serve({"/release/x": [ok(b"x" * 101) if length else endless]})
    with pytest.raises(fg.FetchError, match="too large"):
        fetch(fg, server, tmp_path / "out")
    assert server.hits == ["/release/x"] and not (tmp_path / "out").exists()
    exact = serve({"/release/x": [ok(b"x" * 100)]})
    fetch(fg, exact, tmp_path / "out")
    assert (tmp_path / "out").stat().st_size == 100


@pytest.mark.parametrize("failure", [KeyboardInterrupt(), OSError(errno.ENOSPC, "disk full")])
def test_a_partial_archive_is_never_left_where_it_could_be_used(
    fg: ModuleType, tmp_path: Path, failure: BaseException
) -> None:
    seen: list[Path] = []

    def download(url: str, dest: Path) -> None:
        dest.write_bytes(b"partial")
        seen.append(dest)
        raise failure

    checksums = {"linux/x64": ("gitleaks_x.tar.gz", "0" * 64)}
    with pytest.raises((KeyboardInterrupt, fg.FetchError)):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)
    assert seen[0].parent != tmp_path / f"gitleaks-{fg.VERSION}"  # not beside the real archive
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_an_old_binary_is_removed_when_its_archive_cannot_be_verified(
    fg: ModuleType, tmp_path: Path
) -> None:
    folder = tmp_path / f"gitleaks-{fg.VERSION}"
    folder.mkdir()
    for name in ("gitleaks_x.tar.gz", "gitleaks"):
        (folder / name).write_bytes(b"not verified")

    def offline(url: str, dest: Path) -> None:
        raise OSError("offline")

    checksums = {"linux/x64": ("gitleaks_x.tar.gz", "0" * 64)}
    with pytest.raises(fg.FetchError, match="download"):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=offline)
    assert list(folder.iterdir()) == []


def test_the_archive_gets_its_real_name_only_after_its_checksum_matches(
    fg: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _archive(b"binary")
    name = "gitleaks_x.tar.gz"
    real_path = tmp_path / f"gitleaks-{fg.VERSION}" / name
    checks: list[bool] = []
    real = fg._sha256

    def check(path: Path) -> str:
        checks.append(real_path.exists())
        return str(real(path))

    monkeypatch.setattr(fg, "_sha256", check)
    checksums = {"linux/x64": (name, hashlib.sha256(payload).hexdigest())}
    binary = fg.ensure_gitleaks(
        tmp_path,
        "Linux",
        "x86_64",
        checksums=checksums,
        download=lambda url, dest: dest.write_bytes(payload),
    )
    assert checks == [False] and real_path.read_bytes() == payload
    assert sorted(p.name for p in real_path.parent.iterdir()) == ["gitleaks", name]
    assert binary.read_bytes() == b"binary"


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
