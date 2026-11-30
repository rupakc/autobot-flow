"""Tests for the pinned gitleaks downloader. No network: downloads are faked."""

from __future__ import annotations

import hashlib
import io
import re
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest
from support import load_script


@pytest.fixture(scope="module")
def fg() -> ModuleType:
    return load_script("fetch_gitleaks")


def _tar_gz(binary: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in (("LICENSE", b"license"), ("gitleaks", binary), ("../evil", b"x")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _fake(fg: ModuleType, payload: bytes) -> tuple[dict[str, tuple[str, str]], list[str]]:
    sha = hashlib.sha256(payload).hexdigest()
    return {"linux/x64": ("gitleaks_x.tar.gz", sha)}, []


def test_pins_cover_required_platforms_with_real_looking_hashes(fg: ModuleType) -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", fg.VERSION)
    for platform in ("darwin/arm64", "linux/x64"):
        asset, digest = fg.CHECKSUMS[platform]
        assert fg.VERSION in asset
        assert re.fullmatch(r"[0-9a-f]{64}", digest)


def test_platform_names_map_or_fail(fg: ModuleType) -> None:
    assert fg.platform_key("Darwin", "arm64") == "darwin/arm64"
    assert fg.platform_key("Linux", "x86_64") == "linux/x64"
    assert fg.platform_key("Linux", "AMD64") == "linux/x64"
    assert fg.platform_key("Windows", "AMD64") == "windows/x64"
    with pytest.raises(fg.FetchError):
        fg.platform_key("Plan9", "mips")
    with pytest.raises(fg.FetchError):
        fg.platform_key("Linux", "riscv64")


def test_downloads_verifies_and_extracts_only_the_binary(fg: ModuleType, tmp_path: Path) -> None:
    payload = _tar_gz(b"binary")
    checksums, calls = _fake(fg, payload)

    def download(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(payload)

    binary = fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)
    assert binary.read_bytes() == b"binary"
    assert binary.parent.parent == tmp_path
    assert calls == [
        f"https://github.com/gitleaks/gitleaks/releases/download/v{fg.VERSION}/gitleaks_x.tar.gz"
    ]
    assert not (tmp_path / "evil").exists()
    # a second call reuses the verified archive
    fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)
    assert len(calls) == 1


def test_wrong_checksum_fails_and_leaves_nothing(fg: ModuleType, tmp_path: Path) -> None:
    checksums = {"linux/x64": ("gitleaks_x.tar.gz", "0" * 64)}

    def download(url: str, dest: Path) -> None:
        dest.write_bytes(_tar_gz(b"tampered"))

    with pytest.raises(fg.FetchError, match="checksum"):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)
    assert not list(tmp_path.rglob("gitleaks"))
    assert not list(tmp_path.rglob("*.tar.gz"))


def test_corrupt_cached_archive_is_replaced(fg: ModuleType, tmp_path: Path) -> None:
    payload = _tar_gz(b"binary")
    checksums, calls = _fake(fg, payload)
    cache = tmp_path / f"gitleaks-{fg.VERSION}"
    cache.mkdir()
    (cache / "gitleaks_x.tar.gz").write_bytes(b"corrupt")

    def download(url: str, dest: Path) -> None:
        calls.append(url)
        dest.write_bytes(payload)

    fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)
    assert len(calls) == 1


def test_download_failure_fails(fg: ModuleType, tmp_path: Path) -> None:
    checksums = {"linux/x64": ("gitleaks_x.tar.gz", "0" * 64)}

    def download(url: str, dest: Path) -> None:
        raise OSError("offline")

    with pytest.raises(fg.FetchError, match="download"):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)


def test_unsupported_platform_fails_before_downloading(fg: ModuleType, tmp_path: Path) -> None:
    def download(url: str, dest: Path) -> None:
        raise AssertionError("must not download")

    with pytest.raises(fg.FetchError, match="unsupported"):
        fg.ensure_gitleaks(tmp_path, "Plan9", "mips", download=download)


def test_windows_zip_is_supported(fg: ModuleType, tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("gitleaks.exe", b"exe")
    payload = buf.getvalue()
    checksums = {"windows/x64": ("gitleaks_x.zip", hashlib.sha256(payload).hexdigest())}

    def download(url: str, dest: Path) -> None:
        dest.write_bytes(payload)

    binary = fg.ensure_gitleaks(
        tmp_path, "Windows", "AMD64", checksums=checksums, download=download
    )
    assert binary.name == "gitleaks.exe"
    assert binary.read_bytes() == b"exe"


def test_archive_without_the_binary_fails(fg: ModuleType, tmp_path: Path) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("README")
        t.addfile(info, io.BytesIO(b""))
    payload = buf.getvalue()
    checksums = {"linux/x64": ("gitleaks_x.tar.gz", hashlib.sha256(payload).hexdigest())}

    def download(url: str, dest: Path) -> None:
        dest.write_bytes(payload)

    with pytest.raises(fg.FetchError, match="binary"):
        fg.ensure_gitleaks(tmp_path, "Linux", "x86_64", checksums=checksums, download=download)


def test_main_reports_failure_with_exit_code(
    fg: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert fg.main(["--tools-dir", str(tmp_path)], system="Plan9", machine="mips") == 2
    assert "unsupported" in capsys.readouterr().err


def test_reviewed_defaults_travel_with_the_pinned_version(fg: ModuleType) -> None:
    """Offline: proves VERSION and the reviewed block were edited together, nothing more.

    It cannot fetch the upstream default config, so it cannot check that config's hash; the
    upgrade steps in CONTRIBUTING.md are what review it."""
    reviewed = fg.REVIEWED
    assert reviewed["version"] == fg.VERSION, "review the new default config, then update REVIEWED"
    assert re.fullmatch(r"[0-9a-f]{64}", reviewed["default_config_sha256"])
    assert set(reviewed["path_rules"]) == {
        "freemius-secret-key",
        "hashicorp-tf-password",
        "kubernetes-secret-yaml",
        "nuget-config-password",
        "pkcs12-file",
    }
    assert reviewed["rules"] == 222


def test_scan_names_satisfy_every_reviewed_path_rule() -> None:
    import re as regex

    from support import load_script

    pp = load_script("prepush")
    fg = load_script("fetch_gitleaks")
    names = [template.format("c00000001") for template in pp.NAMES]
    for rule, pattern in fg.REVIEWED["path_rules"].items():
        if rule != "pkcs12-file":  # name only: refused in the tree, never scanned
            assert any(regex.search(pattern, name) for name in names), rule
        else:
            assert not any(regex.search(pattern, name) for name in names)
    assert pp.KEY_STORES == (".p12", ".pfx")
