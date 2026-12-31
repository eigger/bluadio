"""Join the builds of every processor into the files of one release.

Uses only the standard library and does not run the programs, so any Linux runner
can do it. Signing is a separate job."""

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

import installer

# The order is part of the release list that tools/sign_release.py expects.
ARCHES = ("arm64", "x86_64")


def combine(source: Path, out: Path, trust: dict) -> str:
    builds = []
    for arch in ARCHES:
        path = source / f"build-{arch}.json"
        if not path.is_file():
            raise ValueError(f"The {arch} build is missing")
        build = json.loads(path.read_text())
        asset = build["asset"]
        name = f"bluadio-{build['version']}-linux-{arch}.tar.gz"
        if (asset["name"], asset["arch"]) != (name, arch):
            raise ValueError(f"build-{arch}.json describes another build")
        body = (source / name).read_bytes()
        if (len(body), hashlib.sha256(body).hexdigest()) != (
            asset["size"],
            asset["sha256"],
        ):
            raise ValueError(f"{name} does not match its description")
        builds.append(build)
    if any(
        (b["version"], b["apis"]) != (builds[0]["version"], builds[0]["apis"])
        for b in builds
    ):
        raise ValueError("The builds are of different versions")

    version, assets = builds[0]["version"], [b["asset"] for b in builds]
    out.mkdir(parents=True)
    for asset in assets:
        shutil.copy(source / asset["name"], out)
    lines = [f"{a['sha256']}  {a['name']}\n" for a in assets]
    (out / "SHA256SUMS").write_text("".join(lines))
    if "b" in version:
        (out / "install.sh").write_text(installer.beta(version, assets))
    elif re.fullmatch(r"[0-9.]+", version):
        manifest = {
            "format": 1,
            "version": version,
            "supported_api_majors": builds[0]["apis"],
            "release_url": f"https://github.com/eigger/bluadio/releases/tag/v{version}",
            "assets": assets,
        }
        (out / "release.json").write_text(json.dumps(manifest))
        (out / "install.sh").write_text(installer.stable(trust, version))
    return version


if __name__ == "__main__":
    trust = json.loads(Path(__file__).with_name("trust.json").read_text())
    try:
        print(combine(Path(sys.argv[1]), Path(sys.argv[2]), trust))
    except (OSError, ValueError, LookupError, TypeError) as exc:
        sys.exit(f"Not combined: {exc}")
