"""A small ``http.server`` wrapper around the socket-free API.

It adds limits and redacted logging only. It logs the method, the path without its query string
and the status, never headers, bodies or tokens.
"""

from __future__ import annotations

import json
import logging
import socket
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from autobot_flow.service.api import Api, Request, Response

__all__ = ["make_server"]

log = logging.getLogger("autobot_flow.service")
_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")


def _error(status: int, code: str, message: str) -> Response:
    return Response(status, {"error": {"code": code, "message": message}})


def _printable(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text[:200])


def make_server(
    api: Api, host: str, port: int, *, max_body: int = 1_048_576, timeout: float = 15.0
) -> ThreadingHTTPServer:
    """Build (but don't start) a threaded server. Tokens and bind rules are checked elsewhere."""

    wait = timeout

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        server_version = "autobot-flow"
        sys_version = ""
        timeout = wait

        def log_message(self, format: str, *args: Any) -> None:
            """Silenced: ``_serve`` logs one redacted line per request."""

        def send_error(
            self, code: int, message: str | None = None, explain: str | None = None
        ) -> None:
            self._send("-", _error(code, "bad_request", "the request couldn't be handled"))

        def _send(self, path: str, response: Response) -> None:
            payload = json.dumps(response.body).encode()
            self.send_response(response.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
            log.info("%s %s %d", self.command, _printable(path), response.status)

        def _body(self) -> tuple[bytes, Response | None]:
            if self.command != "POST":
                return b"", None
            raw = self.headers.get("Content-Length")
            if raw is None:
                return b"", _error(411, "length_required", "Content-Length is required")
            if not raw.isascii() or not raw.isdigit():
                return b"", _error(400, "bad_request", "Content-Length isn't valid")
            length = int(raw)
            if length > max_body:
                return b"", _error(413, "too_large", "the request body is too large")
            body = self.rfile.read(length)
            if len(body) != length:
                return b"", _error(400, "bad_request", "the body was cut short")
            return body, None

        def _serve(self) -> None:
            parts = urlsplit(self.path)
            try:
                body, refusal = self._body()
                if refusal is not None:
                    self._send(parts.path, refusal)
                    return
                request = Request(
                    self.command,
                    parts.path,
                    {name.lower(): value for name, value in self.headers.items()},
                    body,
                    dict(parse_qsl(parts.query)),
                )
                self._send(parts.path, api.handle(request))
            except (ConnectionError, TimeoutError):
                self.close_connection = True

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _serve

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

        def server_bind(self) -> None:
            # HTTPServer.server_bind looks up the host name, which can stall without DNS.
            socketserver.TCPServer.server_bind(self)
            self.server_name = host
            self.server_port = self.server_address[1]

        def handle_error(self, request: Any, client_address: Any) -> None:
            log.error("connection error: %s", type(sys.exception()).__name__)

    return Server((host, port), Handler)
