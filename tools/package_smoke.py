"""Exercise packaging for this processor with a disposable key. Never publish these files."""

import hashlib
import json
import os
import platform
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path

import installer
from package import describe, pack

from bluadio import release
from bluadio.ledger import Fault


def check_version(program, version, tag):
    actual = subprocess.check_output([program, "--version"], text=True).strip()
    if actual != version or tag != f"v{version}" or not release.order(version)[3]:
        raise ValueError(
            "Expected a beta or stable version matching the binary and tag"
        )


def check_package(folder, archive):
    for path in (
        archive,
        folder / "SHA256SUMS",
        folder / "release.json",
        folder / "release.json.sig",
        folder / "install.sh",
    ):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing package asset: {path.name}")
    asset = release.parse((folder / "release.json").read_bytes()).asset
    if (
        not asset
        or asset["name"] != archive.name
        or archive.stat().st_size != asset["size"]
    ):
        raise ValueError("Missing or mismatched archive")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != asset["sha256"]:
            raise ValueError("Archive checksum mismatch")


def smoke(folder):
    arch = {"aarch64": "arm64", "x86_64": "x86_64"}.get(platform.machine())
    if platform.system() != "Linux" or not arch:
        raise RuntimeError("Run on a native Linux ARM64 or x86_64 worker")
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    binary = Path("dist/bluadio")
    actual = subprocess.check_output([binary, "--version"], text=True).strip()
    assert actual == version
    # Signed manifests carry stable versions only. Others test the format with a
    # stand-in, and development builds cannot pass the tag gate.
    major, minor, patch, stage, _ = release.order(version)
    stable = f"{major}.{minor}.{patch}"
    if tag := os.getenv("CANDIDATE_TAG"):
        check_version(binary, version, tag)
    if stage:
        check_version(binary, version, f"v{version}")
    try:
        check_version(binary, version, "vINVALID")
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid tag accepted")

    archive = pack(binary, folder)
    with tarfile.open(archive) as tar:
        assert tar.getnames() == ["bluadio", "LICENSE", "THIRD_PARTY_LICENSES.txt"]
        text = tar.extractfile("THIRD_PARTY_LICENSES.txt").read().decode()
    for name in (
        "zeroconf",
        "aiohttp",
        "aiosendspin",
        "cryptography",
        "CPython",
        "openssl-3",
        "libstdc++6",
    ):
        assert name in text, f"Missing license notice for {name}"
    from PyInstaller.archive.readers import CArchiveReader

    carchive = CArchiveReader(str(binary))
    pyz_entries = set()
    for name in carchive.toc:
        if name.endswith(".pyz"):
            pyz = carchive.open_embedded_archive(name)
            pyz_entries.update(pyz.toc.keys())
    all_entries = set(carchive.toc.keys()) | pyz_entries
    for forbidden in ("av", "numpy"):
        assert not any(
            entry == forbidden or entry.startswith((forbidden + ".", forbidden + "/"))
            for entry in all_entries
        ), f"Dev dependency {forbidden} leaked into bundle"
    asset = describe(archive, binary.stat().st_size, version, arch)["asset"]
    assert asset["name"] == f"bluadio-{version}-linux-{arch}.tar.gz"
    (folder / "SHA256SUMS").write_text(f"{asset['sha256']}  {archive.name}\n")
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=folder, check=True)
    manifest = {
        "format": 1,
        "version": stable,
        "supported_api_majors": [1],
        "release_url": "https://example.invalid/test",
        # The build for the other processor must be passed over.
        "assets": [asset | {"arch": "other", "name": "other.tar.gz"}, asset],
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
    trust = {"feed": "https://example.invalid/test", "keys": [public]}
    (folder / "install.sh").write_text(installer.render(trust))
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
    print(f"{platform.machine()} package rehearsal passed")
