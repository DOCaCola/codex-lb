import io
import tarfile

import pytest

from app.modules.claude import version
from app.modules.claude.version import RejectedRelease, extract_runtime_version

pytestmark = pytest.mark.unit

# The shapes found in published Claude Code binaries (2.1.355), which hold compiled bytecode.
SDK = b"\x06\x00\x00\x800.128.0\x00\x00\x0b\x00\x00\x80X-Stainless-OS"
RUNTIME = b"https://nodejs.org/download/release/v26.12.1/node-v26.12.1-headers.tar.gz\x00"


def package(tmp_path, binary: bytes, *, member: str = "package/claude") -> str:
    path = tmp_path / "claude-code.tgz"
    with tarfile.open(path, "w:gz") as archive:
        for name, data in (("package/package.json", b"{}"), (member, binary)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return str(path)


def test_reads_sdk_and_runtime_versions(tmp_path, monkeypatch):
    filler = b"x" * 1000
    path = package(tmp_path, filler + SDK + filler + RUNTIME + filler)
    assert extract_runtime_version(path, sdk_version="0.128.0") == "v26.12.1"
    # Matches spanning read boundaries are found whole.
    monkeypatch.setattr(version, "_CHUNK", 7)
    assert extract_runtime_version(path, sdk_version="0.128.0") == "v26.12.1"


@pytest.mark.parametrize(
    "binary,reason",
    [
        (SDK, "no unambiguous runtime version"),
        (SDK + RUNTIME + RUNTIME.replace(b"26.12.1", b"26.3.0"), "no unambiguous runtime version"),
        (RUNTIME, "verified SDK version 0.128.0"),
        (RUNTIME + b"\x000.130.0\x00", "verified SDK version 0.128.0"),
        # Parts of other versions.
        (RUNTIME + b"\x0010.128.0\x001.0.128.0\x000.128.01\x000.128.0.1\x00", "verified SDK version 0.128.0"),
    ],
)
@pytest.mark.parametrize("chunk", [1, 7, 4096])
def test_ambiguous_or_missing_values_are_rejected(tmp_path, monkeypatch, binary, reason, chunk):
    monkeypatch.setattr(version, "_CHUNK", chunk)
    with pytest.raises(RejectedRelease, match=reason):
        extract_runtime_version(package(tmp_path, b"x" * 1000 + binary + b"x" * 1000), sdk_version="0.128.0")


def test_package_without_native_binary_is_rejected(tmp_path):
    with pytest.raises(RejectedRelease, match="no native binary"):
        extract_runtime_version(package(tmp_path, SDK + RUNTIME, member="package/cli.js"), sdk_version="0.128.0")


def test_unreadable_package_is_rejected(tmp_path):
    path = tmp_path / "claude-code.tgz"
    path.write_bytes(b"not an archive")
    with pytest.raises(RejectedRelease, match="unreadable"):
        extract_runtime_version(str(path), sdk_version="0.128.0")
