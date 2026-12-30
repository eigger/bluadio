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

TRUST = Path(__file__).with_name("trust.json")
SIGNATURE = "release.json.sig"


def check(folder: Path, tag: str, trust: dict) -> None:
    """The build made these files. Accept only what this tag should contain."""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("Only a stable tag may be signed")
    version = tag[1:]
    name = f"bluadio-{version}-linux-arm64.tar.gz"
    archive = folder / name
    expected = {name, "SHA256SUMS", "install.sh", "release.json"}
    if found := {path.name for path in folder.iterdir()} - {SIGNATURE} ^ expected:
        raise ValueError(f"Missing or unexpected files: {sorted(found)}")
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    if (folder / "SHA256SUMS").read_text() != f"{checksum}  {name}\n":
        raise ValueError("SHA256SUMS does not match the archive")
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
    except (tarfile.TarError, EOFError, zlib.error):
        raise ValueError("The archive is damaged") from None
    [program] = [member for member in members if member.name == "bluadio"]
    text = (folder / "release.json").read_text()
    glibc = json.loads(text)["assets"][0]["glibc"]
    if not program.isreg() or not re.fullmatch(r"2\.[0-9]{2}", glibc):
        raise ValueError("The archive or its glibc version is not valid")
    # Only glibc comes from the build. Everything else must be exactly this.
    asset = {
        "name": name,
        "os": "linux",
        "arch": "arm64",
        "glibc": glibc,
        "size": archive.stat().st_size,
        "unpacked": program.size,
        "sha256": checksum,
    }
    manifest = {
        "format": 1,
        "version": version,
        "supported_api_majors": [1],
        "release_url": f"https://github.com/eigger/bluadio/releases/tag/{tag}",
        "assets": [asset],
    }
    if text != json.dumps(manifest):
        raise ValueError("release.json does not match the archive and tag")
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
