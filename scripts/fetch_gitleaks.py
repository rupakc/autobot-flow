#!/usr/bin/env python3
"""Download a pinned gitleaks release into .tools/ and print the path of its binary.

The version and the SHA-256 of each supported platform's archive are pinned below. They come
from the project's official release page (the published checksums file for the version).
An unsupported platform, a failed download or a wrong checksum is an error: nothing is
extracted and no binary is left behind. Local runs and CI both use this script.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import io
import os
import platform
import queue
import socket
import ssl
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

VERSION = "8.30.1"

# Reviewed together with VERSION (CONTRIBUTING.md, "Upgrading gitleaks"). Raising VERSION without
# updating this block fails a test. That test is offline, so it proves only that the two were edited
# together; it cannot fetch the upstream config or check the hash.
REVIEWED = {
    "version": "8.30.1",
    "default_config_sha256": "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf",
    "rules": 222,
    # The only default rules with a `path` condition. prepush.py scans every chunk under a name that
    # fits each, and refuses key-store paths: pkcs12-file looks at the name only.
    "path_rules": {
        "freemius-secret-key": r"(?i)\.php$",
        "hashicorp-tf-password": r"(?i)\.(?:tf|hcl)$",
        "kubernetes-secret-yaml": r"(?i)\.ya?ml$",
        "nuget-config-password": r"(?i)nuget\.config$",
        "pkcs12-file": r"(?i)(?:^|\/)[^\/]+\.p(?:12|fx)$",
    },
}
BASE_URL = "https://github.com/gitleaks/gitleaks/releases/download"

# platform -> (release asset, SHA-256 of that asset)
CHECKSUMS: Mapping[str, tuple[str, str]] = {
    "darwin/arm64": (
        f"gitleaks_{VERSION}_darwin_arm64.tar.gz",
        "b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5",
    ),
    "darwin/x64": (
        f"gitleaks_{VERSION}_darwin_x64.tar.gz",
        "dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709",
    ),
    "linux/arm64": (
        f"gitleaks_{VERSION}_linux_arm64.tar.gz",
        "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080",
    ),
    "linux/x64": (
        f"gitleaks_{VERSION}_linux_x64.tar.gz",
        "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
    ),
    "windows/x64": (
        f"gitleaks_{VERSION}_windows_x64.zip",
        "d29144deff3a68aa93ced33dddf84b7fdc26070add4aa0f4513094c8332afc4e",
    ),
}

_SYSTEMS = {"darwin": "darwin", "linux": "linux", "windows": "windows"}
_MACHINES = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}

Download = Callable[[str, Path], None]


class FetchError(Exception):
    """The pinned gitleaks could not be obtained and verified."""


def platform_key(system: str, machine: str) -> str:
    os_name = _SYSTEMS.get(system.lower())
    arch = _MACHINES.get(machine.lower())
    if os_name is None or arch is None:
        raise FetchError(f"unsupported platform: {system}/{machine}")
    return f"{os_name}/{arch}"


ATTEMPTS = 4
DELAYS = (1.0, 2.0, 4.0)  # seconds to wait before the 2nd, 3rd and 4th attempt
TOTAL_SECONDS = 90.0  # for everything: lookups, connections, redirects, reading and waits
MAX_DOWNLOAD = 64 << 20  # bytes; the release archives are under 10 MiB
RETRY_STATUSES = frozenset({408, 429, 618})  # 618: an expired signed redirect link; and all 5xx


_DROPPED = (ConnectionError, TimeoutError, socket.gaierror, ssl.SSLEOFError,
            http.client.IncompleteRead)  # fmt: skip
_UNREACHABLE = frozenset({errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH})


def _retryable(exc: BaseException) -> bool:
    """Temporary network and HTTP failures only. Client, certificate and local errors are final."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRY_STATUSES or 500 <= exc.code <= 599
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, OSError):
        exc = exc.reason  # urllib wraps connection errors
    return isinstance(exc, _DROPPED) or getattr(exc, "errno", None) in _UNREACHABLE


def _require_scheme(url: str, schemes: Sequence[str]) -> None:
    if urlparse(url).scheme not in schemes:
        raise OSError("only https downloads are allowed")


class _Reader(io.RawIOBase):
    """Read a socket, waiting at most the time left for each receive (headers and body alike)."""

    def __init__(self, sock: socket.socket, time_left: Callable[[], float]) -> None:
        self._sock, self._time_left = sock, time_left
        self._raw = sock.makefile("rb", buffering=0)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: bytearray) -> int | None:
        self._sock.settimeout(self._time_left())
        return self._raw.readinto(buffer)

    def close(self) -> None:
        self._raw.close()
        super().close()


def _fetch(url: str, schemes: Sequence[str], time_left: Callable[[], float]) -> bytes:
    """One attempt. Every connection, including after a redirect, starts with the time left."""

    def response(sock: socket.socket, *args: object, **kwargs: object) -> http.client.HTTPResponse:
        reader = SimpleNamespace(makefile=lambda mode: io.BufferedReader(_Reader(sock, time_left)))
        return http.client.HTTPResponse(reader, *args, **kwargs)

    def connection(base: type[http.client.HTTPConnection]) -> Callable[..., object]:
        def connect(host: str, **kwargs: object) -> http.client.HTTPConnection:
            made = base(host, **{**kwargs, "timeout": time_left()})
            made.response_class = response
            return made

        return connect

    class Http(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(connection(http.client.HTTPConnection), req)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(connection(http.client.HTTPSConnection), req)

    class Redirects(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore
            _require_scheme(newurl, schemes)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    data = bytearray()
    with urllib.request.build_opener(Http, Https, Redirects).open(url) as reply:
        while piece := reply.read(1 << 16):  # a truncated chunked body raises IncompleteRead
            data += piece
            if len(data) > MAX_DOWNLOAD:
                raise FetchError("the download is too large")
        if reply.length:  # bytes still missing; read() does not report them
            raise http.client.IncompleteRead(b"", reply.length)
    return bytes(data)


def _wait_for(fetch: Callable[[], bytes], seconds: float) -> bytes:
    """Run fetch in a thread and stop waiting after `seconds`, dropping any later result.

    Name lookups, and connecting to several addresses, can outlast any socket timeout."""
    results: queue.SimpleQueue[bytes | BaseException] = queue.SimpleQueue()

    def work() -> None:
        try:
            results.put(fetch())
        except BaseException as exc:
            results.put(exc)

    threading.Thread(target=work, daemon=True).start()
    try:
        result = results.get(timeout=seconds)
    except queue.Empty:
        raise TimeoutError("the download took too long") from None
    if isinstance(result, BaseException):
        raise result
    return result


def download(
    url: str,
    dest: Path,
    *,
    attempts: int = ATTEMPTS,
    delays: Sequence[float] = DELAYS,
    total: float = TOTAL_SECONDS,
    timeout: float = 60,
    schemes: Sequence[str] = ("https",),
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Fetch url into dest, retrying temporary failures until one deadline. Each retry starts from
    the original URL (so it gets a fresh redirect). Nothing is written unless the whole body arrived
    in time, and a failed write is never retried."""
    _require_scheme(url, schemes)
    deadline = clock() + total

    def time_left() -> float:
        left = deadline - clock()
        if left <= 0:
            raise TimeoutError("the download took too long")
        return left

    def fetch() -> bytes:
        return _fetch(url, schemes, lambda: min(timeout, time_left()))

    for attempt in range(attempts):
        try:
            data = _wait_for(fetch, time_left())
            time_left()  # fails if the data arrived too late
            break
        except (OSError, http.client.HTTPException) as exc:
            wait = delays[min(attempt, len(delays) - 1)]
            if not _retryable(exc) or attempt == attempts - 1 or clock() + wait > deadline:
                raise
            sleep(wait)
    dest.write_bytes(data)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _extract_binary(archive: Path, binary_name: str, dest: Path) -> None:
    """Copy only the binary out of the archive; never extract anything else."""
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            names = set(z.namelist())
            if binary_name not in names:
                raise FetchError("release archive does not contain the gitleaks binary")
            data = z.read(binary_name)
    else:
        with tarfile.open(archive, "r:gz") as t:
            member = next((m for m in t.getmembers() if m.name == binary_name and m.isfile()), None)
            stream = t.extractfile(member) if member else None
            if stream is None:
                raise FetchError("release archive does not contain the gitleaks binary")
            data = stream.read()
    dest.write_bytes(data)
    dest.chmod(0o755)


def ensure_gitleaks(
    tools_dir: Path,
    system: str,
    machine: str,
    *,
    checksums: Mapping[str, tuple[str, str]] = CHECKSUMS,
    download: Download = download,
) -> Path:
    """Return the path of a verified gitleaks binary, downloading it when needed."""
    key = platform_key(system, machine)
    if key not in checksums:
        raise FetchError(f"unsupported platform: {key}")
    asset, expected = checksums[key]
    folder = tools_dir / f"gitleaks-{VERSION}"
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / asset
    binary = folder / ("gitleaks.exe" if key.startswith("windows") else "gitleaks")
    binary.unlink(missing_ok=True)
    if not archive.is_file() or _sha256(archive) != expected:
        archive.unlink(missing_ok=True)
        try:
            with tempfile.TemporaryDirectory(prefix="download-", dir=folder) as tmp:
                fresh = Path(tmp) / asset
                download(f"{BASE_URL}/v{VERSION}/{asset}", fresh)
                if _sha256(fresh) != expected:
                    raise FetchError("checksum mismatch for the downloaded gitleaks archive")
                os.replace(fresh, archive)  # it gets its real name only once verified
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise FetchError(f"download failed ({type(exc).__name__})") from exc
    try:
        _extract_binary(archive, binary.name, binary)
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
        binary.unlink(missing_ok=True)
        raise FetchError(f"could not read the gitleaks archive ({type(exc).__name__})") from exc
    return binary


def main(
    argv: Sequence[str] | None = None, *, system: str | None = None, machine: str | None = None
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--tools-dir", default=".tools", type=Path)
    args = parser.parse_args(argv)
    try:
        binary = ensure_gitleaks(
            args.tools_dir, system or platform.system(), machine or platform.machine()
        )
    except FetchError as exc:
        print(f"fetch_gitleaks: error: {exc}", file=sys.stderr)
        return 2
    print(binary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
