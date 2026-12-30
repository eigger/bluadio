"""Exercise ARM64 packaging with a disposable key. Never publish these files."""

import hashlib
import json
import os
import platform
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path

from bluadio import release
from bluadio.ledger import Fault


def check_version(program, version, tag):
    actual = subprocess.check_output([program, "--version"], text=True).strip()
    if actual != version or tag != f"v{version}" or not release.order(version)[3]:
        raise ValueError("Expected a stable version matching the binary and tag")


def check_package(folder, archive):
    for path in (
        archive,
        folder / "SHA256SUMS",
        folder / "release.json",
        folder / "release.json.sig",
    ):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing package asset: {path.name}")
    asset = release.parse((folder / "release.json").read_bytes()).asset
    if (
        not asset
        or asset["name"] != archive.name
        or archive.stat().st_size != asset["size"]
    ):
        raise ValueError("Missing or mismatched ARM64 archive")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != asset["sha256"]:
            raise ValueError("Archive checksum mismatch")


def smoke(folder):
    if platform.machine() != "aarch64":
        raise RuntimeError("Run on a native Linux ARM64 worker")
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    binary = Path("dist/bluadio")
    actual = subprocess.check_output([binary, "--version"], text=True).strip()
    assert actual == version
    # Development builds can test the archive format but cannot pass the tag gate.
    stable = version.split(".dev")[0]
    if tag := os.getenv("CANDIDATE_TAG"):
        check_version(binary, version, tag)
    if stable == version:
        check_version(binary, version, f"v{version}")
    try:
        check_version(binary, version, "vINVALID")
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid tag accepted")

    archive = folder / f"bluadio-{version}-linux-arm64.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(binary, "bluadio")
    with archive.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    (folder / "SHA256SUMS").write_text(f"{checksum}  {archive.name}\n")
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=folder, check=True)
    asset = {
        "name": archive.name,
        "os": "linux",
        "arch": "arm64",
        "glibc": ".".join(map(str, release.libc())),
        "size": archive.stat().st_size,
        "unpacked": binary.stat().st_size,
        "sha256": checksum,
    }
    manifest = {
        "format": 1,
        "version": stable,
        "supported_api_majors": [1],
        "release_url": "https://example.invalid/test",
        "assets": [asset],
    }
    body = json.dumps(manifest).encode()
    (folder / "release.json").write_bytes(body)
    key = folder / "temporary.key"
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", key],
        check=True,
    )
    public = subprocess.check_output(
        ["openssl", "pkey", "-in", key, "-pubout"], text=True
    )
    sig = subprocess.check_output(
        ["openssl", "dgst", "-sha256", "-sign", key], input=body
    )
    (folder / "release.json.sig").write_bytes(sig)
    release.verify((public,), body, sig)
    try:
        release.verify((public,), body, sig[:-1])
    except Fault as exc:
        assert exc.code == "signature_invalid"
    else:
        raise AssertionError("Truncated signature accepted")
    assert release.parse(body).asset == asset
    check_package(folder, archive)
    extracted = folder / "bluadio"
    release.unpack(archive, asset, extracted)
    assert extracted.read_bytes() == binary.read_bytes()
    assert (
        subprocess.check_output([extracted, "--version"], text=True).strip() == version
    )

    archive.unlink()
    try:
        check_package(folder, archive)
    except ValueError as exc:
        assert archive.name in str(exc)
    else:
        raise AssertionError("Missing archive accepted")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        smoke(Path(tmp))
    print("ARM64 package rehearsal passed")
