"""Pack the built program with the notices its redistribution requires."""

import hashlib
import importlib.metadata as metadata
import json
import platform
import re
import subprocess
import sys
import sysconfig
import tarfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXTS = ("LICEN", "COPYING", "NOTICE")
SOURCES = """Corresponding sources and rebuilding

zeroconf is LGPL-2.1-or-later. Its unmodified source for the version named below is
at https://pypi.org/project/zeroconf/#files and https://github.com/python-zeroconf/python-zeroconf.
To use a modified zeroconf, check out the Bluadio tag that matches `bluadio --version`,
install your zeroconf into its environment and run tools/build-linux.sh again.

libgcc and libstdc++ are unmodified copies from the build system's packages named below.
Their sources are available from that distribution's package archive.
"""


def bundled() -> list[metadata.Distribution]:
    """Bluadio and everything it requires on this platform."""
    found: dict[str, metadata.Distribution] = {}
    queue = ["bluadio"]
    while queue:
        name = re.sub(r"[-_.]+", "-", queue.pop()).lower()
        if name in found:
            continue
        found[name] = dist = metadata.distribution(name)
        for line in dist.requires or []:
            spec, _, marker = line.partition(";")
            if "extra" in marker:
                continue
            match = re.match(r"[A-Za-z0-9._-]+", spec)
            assert match
            try:
                metadata.distribution(match[0])
            except metadata.PackageNotFoundError:
                if not marker:
                    raise
                continue
            queue.append(match[0])
    return [found[name] for name in sorted(found)]


def section(title: str, body: str) -> str:
    return f"{'=' * 78}\n{title}\n{'=' * 78}\n\n{body.strip()}\n\n"


def package_texts(dist: metadata.Distribution) -> str:
    texts = [
        Path(str(dist.locate_file(f))).read_text()
        for f in dist.files or []
        if ".dist-info" in str(f) and any(k in f.name.upper() for k in TEXTS)
    ]
    if not texts:
        raise ValueError(f"No license text found for {dist.name}")
    return section(f"{dist.name} {dist.version}", "\n\n".join(texts))


def system_library(name: str) -> str:
    version = subprocess.check_output(
        ["dpkg-query", "-W", "-f", "${source:Package} ${source:Version}", name],
        text=True,
    )
    body = Path(f"/usr/share/doc/{name}/copyright").read_text(errors="replace")
    return section(f"{name} (source package {version})", body)


def notices() -> str:
    stdlib = Path(sysconfig.get_path("stdlib"))
    parts = [SOURCES + "\n"]
    parts += [package_texts(d) for d in bundled() if d.name != "bluadio"]
    parts.append(package_texts(metadata.distribution("pyinstaller")))
    parts.append(
        section(
            f"CPython {platform.python_version()}",
            (stdlib / "LICENSE.txt").read_text(),
        )
    )
    for path in sorted((ROOT / "licenses").iterdir()):
        if path.name != "README.md":
            parts.append(section(f"Python runtime: {path.stem}", path.read_text()))
    parts += [system_library(n) for n in ("libgcc-s1", "libstdc++6")]
    return "".join(parts)


def pack(binary: Path, folder: Path) -> Path:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    actual = subprocess.check_output([binary, "--version"], text=True).strip()
    if actual != version:
        raise ValueError(f"Expected {version}, the program reports {actual}")
    arch = {"aarch64": "arm64", "x86_64": "x86_64"}[platform.machine()]
    folder.mkdir(parents=True, exist_ok=True)
    third = folder / "THIRD_PARTY_LICENSES.txt"
    third.write_text(notices())
    archive = folder / f"bluadio-{version}-linux-{arch}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(binary, "bluadio")
        tar.add(ROOT / "LICENSE", "LICENSE")
        tar.add(third, third.name)
    third.unlink()
    with archive.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    (folder / "SHA256SUMS").write_text(f"{checksum}  {archive.name}\n")
    return archive


def embedded_trust(binary: Path) -> dict | None:
    """What the packed program itself will accept as an update."""
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(binary))
    name = "bluadio/trust.json"
    return json.loads(archive.extract(name)) if name in archive.toc else None


def manifest(archive: Path, unpacked: int, version: str, arch: str) -> str:
    """The build system's glibc is the oldest one known to run this program."""
    from bluadio import release

    checksum = (archive.parent / "SHA256SUMS").read_text().split()[0]
    asset = {
        "name": archive.name,
        "os": "linux",
        "arch": arch,
        "glibc": ".".join(map(str, release.libc())),
        "size": archive.stat().st_size,
        "unpacked": unpacked,
        "sha256": checksum,
    }
    return json.dumps(
        {
            "format": 1,
            "version": version,
            "supported_api_majors": [release.API],
            "release_url": f"https://github.com/eigger/bluadio/releases/tag/v{version}",
            "assets": [asset],
        }
    )


if __name__ == "__main__":
    import installer

    trust_file = ROOT / "tools/trust.json"
    binary = Path("dist/bluadio")
    archive = pack(binary, Path(sys.argv[1]))
    _, version, _, arch = archive.name.removesuffix(".tar.gz").split("-")
    if "b" in version:
        checksum = (archive.parent / "SHA256SUMS").read_text().split()[0]
        size = archive.stat().st_size
        script = installer.beta(version, arch, size, binary.stat().st_size, checksum)
        (archive.parent / "install.sh").write_text(script)
    elif re.fullmatch(r"[0-9.]+", version):
        # Signing is a separate job. Without this file updates would never work.
        trust = json.loads(trust_file.read_text())
        if embedded_trust(binary) != trust:
            sys.exit("Build again with BLUADIO_TRUST=tools/trust.json")
        body = manifest(archive, binary.stat().st_size, version, arch)
        (archive.parent / "release.json").write_text(body)
        script = installer.stable(trust, version)
        (archive.parent / "install.sh").write_text(script)
    print(archive)
