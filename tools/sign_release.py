"""Check a packed stable release, sign it, and check the signature.

Uses only the standard library and openssl, so the job that holds the key does
not install or run anything from the build."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import zlib
from pathlib import Path

import installer
from combine import ARCHES

TRUST = Path(__file__).with_name("trust.json")
SIGNATURE = "release.json.sig"
# The start of a 64-bit little-endian ELF file, and its processor numbers.
ELF = b"\x7fELF\x02\x01"
MACHINES = {"arm64": 183, "x86_64": 62}


def program_size(archive: Path, arch: str) -> int:
    try:
        with tarfile.open(archive, "r:gz") as tar:
            [program] = [m for m in tar.getmembers() if m.name == "bluadio"]
            stream = tar.extractfile(program) if program.isreg() else None
            head = stream.read(20) if stream else b""
    except (tarfile.TarError, EOFError, zlib.error):
        raise ValueError(f"{archive.name} is damaged") from None
    if not head.startswith(ELF) or head[18:] != MACHINES[arch].to_bytes(2, "little"):
        raise ValueError(f"{archive.name} does not hold a program for {arch}")
    return program.size


def check(folder: Path, tag: str, trust: dict) -> None:
    """The build made these files. Accept only what this tag should contain."""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Only a stable tag may be signed")
    version = tag[1:]
    names = [f"bluadio-{version}-linux-{arch}.tar.gz" for arch in ARCHES]
    expected = {*names, "SHA256SUMS", "install.sh", "release.json"}
    if found := {path.name for path in folder.iterdir()} - {SIGNATURE} ^ expected:
        raise ValueError(f"Missing or unexpected files: {sorted(found)}")
    checksums = [hashlib.sha256((folder / n).read_bytes()).hexdigest() for n in names]
    lines = [f"{c}  {n}\n" for c, n in zip(checksums, names, strict=True)]
    if (folder / "SHA256SUMS").read_text() != "".join(lines):
        raise ValueError("SHA256SUMS does not match the archives")
    text = (folder / "release.json").read_text()
    listed = json.loads(text)["assets"]
    if len(listed) != len(ARCHES):
        raise ValueError("release.json does not list one build for each processor")
    assets = []
    for arch, name, checksum, entry in zip(
        ARCHES, names, checksums, listed, strict=True
    ):
        # Only glibc comes from the build. Everything else must be exactly this.
        glibc = entry["glibc"]
        if not re.fullmatch(r"2\.[0-9]{2}", glibc):
            raise ValueError(f"The glibc version for {arch} is not valid")
        assets.append(
            {
                "name": name,
                "os": "linux",
                "arch": arch,
                "glibc": glibc,
                "size": (folder / name).stat().st_size,
                "unpacked": program_size(folder / name, arch),
                "sha256": checksum,
            }
        )
    manifest = {
        "format": 1,
        "version": version,
        "supported_api_majors": [1],
        "release_url": f"https://github.com/eigger/bluadio/releases/tag/{tag}",
        "assets": assets,
    }
    if text != json.dumps(manifest):
        raise ValueError("release.json does not match the archives and tag")
    if (folder / "install.sh").read_text() != installer.stable(trust, version):
        raise ValueError("install.sh differs from the source in this commit")


def verify(folder: Path, trust: dict) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        public = Path(tmp) / "public"
        for key in trust["keys"]:
            public.write_text(key)
            command = ["openssl", "dgst", "-sha256", "-verify", public, "-signature"]
            files = [folder / SIGNATURE, folder / "release.json"]
            if subprocess.run([*command, *files], capture_output=True).returncode == 0:
                return
    raise ValueError("The signature does not match a key in tools/trust.json")


def sign(folder: Path, private: str) -> None:
    if not private.strip():
        raise ValueError("RELEASE_KEY is empty. Run tools/new-key.sh as the owner")
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "key"
        key.touch(0o600)
        key.write_text(private.strip() + "\n")
        command = ["openssl", "dgst", "-sha256", "-sign", key, "-out"]
        files = [folder / SIGNATURE, folder / "release.json"]
        if subprocess.run([*command, *files], capture_output=True).returncode:
            raise ValueError("openssl could not sign with RELEASE_KEY")


def main(action: str, folder: str, tag: str) -> None:
    trust = json.loads(TRUST.read_text())
    out = Path(folder)
    check(out, tag, trust)
    if action == "sign":
        sign(out, os.environ.pop("RELEASE_KEY", ""))
    elif action != "verify":
        raise ValueError("Use sign or verify")
    verify(out, trust)
    print(f"{tag}: files and signature match")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, LookupError, TypeError) as exc:
        sys.exit(f"Not signed for release: {exc}")
