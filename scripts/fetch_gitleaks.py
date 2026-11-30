#!/usr/bin/env python3
"""Download a pinned gitleaks release into .tools/ and print the path of its binary.

The version and the SHA-256 of each supported platform's archive are pinned below. They come
from the project's official release page (the published checksums file for the version).
An unsupported platform, a failed download or a wrong checksum is an error: nothing is
extracted and no binary is left behind. Local runs and CI both use this script.
"""

from __future__ import annotations

import argparse
import hashlib
import platform
import sys
import tarfile
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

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


def _download(url: str, dest: Path) -> None:
    if not url.startswith("https://"):
        raise OSError("only https downloads are allowed")
    with urllib.request.urlopen(url, timeout=120) as response:
        dest.write_bytes(response.read())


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
    download: Download = _download,
) -> Path:
    """Return the path of a verified gitleaks binary, downloading it when needed."""
    key = platform_key(system, machine)
    if key not in checksums:
        raise FetchError(f"unsupported platform: {key}")
    asset, expected = checksums[key]
    folder = tools_dir / f"gitleaks-{VERSION}"
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / asset
    if not archive.is_file() or _sha256(archive) != expected:
        archive.unlink(missing_ok=True)
        try:
            download(f"{BASE_URL}/v{VERSION}/{asset}", archive)
        except (OSError, ValueError) as exc:
            archive.unlink(missing_ok=True)
            raise FetchError(f"download failed ({type(exc).__name__})") from exc
        if _sha256(archive) != expected:
            archive.unlink(missing_ok=True)
            raise FetchError("checksum mismatch for the downloaded gitleaks archive")
    binary = folder / ("gitleaks.exe" if key.startswith("windows") else "gitleaks")
    binary.unlink(missing_ok=True)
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
