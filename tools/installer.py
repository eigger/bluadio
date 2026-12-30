"""Fill install.sh with what it may trust. Signed releases use the same feed and
public keys as the packaged build. An unsigned beta accepts one exact file."""

import re
from pathlib import Path

SOURCE = Path(__file__).with_name("install.sh")
RELEASES = "https://github.com/eigger/bluadio/releases/download/"
KEY = r"-----BEGIN PUBLIC KEY-----\n[A-Za-z0-9+/=\n]+\n-----END PUBLIC KEY-----"
PIN = r"[0-9]+\.[0-9]+\.[0-9]+b[0-9]+ (arm64|x86_64) [0-9]+ [0-9]+ [0-9a-f]{64}"


def fill(**values: str) -> str:
    """Values land inside single quotes in a shell script, so accept nothing else."""
    if not re.fullmatch(r"https://[A-Za-z0-9._~:/-]+/", values["FEED"]):
        raise ValueError("Unsafe feed address")
    script = SOURCE.read_text()
    for name, value in values.items():
        blank = f"\n{name}=''\n"
        if script.count(blank) != 1:
            raise ValueError(f"{name} placeholder missing")
        script = script.replace(blank, f"\n{name}='{value}'\n")
    return script


def render(trust: dict) -> str:
    keys = [key.strip() for key in trust["keys"]]
    if not keys or not all(re.fullmatch(KEY, key) for key in keys):
        raise ValueError("Invalid public key")
    return fill(FEED=trust["feed"].rstrip("/") + "/", KEYS="\n".join(keys))


def stable(trust: dict, version: str) -> str:
    """The script of one release installs that release. Updates use the feed."""
    return render(trust | {"feed": f"{RELEASES}v{version}/"})


def beta(
    version: str, arch: str, size: int, unpacked: int, checksum: str, feed: str = ""
) -> str:
    pin = f"{version} {arch} {size} {unpacked} {checksum}"
    if not re.fullmatch(PIN, pin):
        raise ValueError("Only a beta may be installed without a signature")
    return fill(FEED=feed or f"{RELEASES}v{version}/", PIN=pin)
