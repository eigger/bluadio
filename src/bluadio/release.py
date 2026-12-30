"""Trust only releases signed by a key shipped inside this build."""

import asyncio
import errno
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar
from yarl import URL

from .host import environment
from .ledger import Fault, require
from .media import REDIRECTS

API = 1
STABLE = 2  # Follows development builds and betas of the same version
LIMIT = 512 * 2**20
TIMEOUT = ClientTimeout(total=900, connect=10, sock_connect=10, sock_read=30)


@dataclass(frozen=True)
class Trust:
    feed: str
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Offer:
    version: str
    apis: tuple[int, ...]
    url: str
    asset: dict | None


def trust() -> Trust | None:
    """Present only in builds prepared for release. Source checkouts have none."""
    path = Path(__file__).with_name("trust.json")
    if not path.is_file():
        return None
    data = json.loads(path.read_text())
    return Trust(data["feed"].rstrip("/") + "/", tuple(data["keys"]))


def order(version: str) -> tuple[int, ...]:
    match = re.fullmatch(
        r"(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})(?:(\.dev|b)(\d{1,9}))?",
        version,
    )
    require(match, "manifest_invalid")
    assert match
    major, minor, patch, kind, number = match.groups()
    stage = {".dev": 0, "b": 1, None: STABLE}[kind]
    return (int(major), int(minor), int(patch), stage, int(number or 0))


def verify(keys: tuple[str, ...], body: bytes, signature: bytes) -> None:
    with TemporaryDirectory() as folder:
        work = Path(folder)
        (work / "body").write_bytes(body)
        (work / "signature").write_bytes(signature)
        for key in keys:
            (work / "key").write_text(key)
            result = subprocess.run(
                [
                    "openssl",
                    "dgst",
                    "-sha256",
                    "-verify",
                    work / "key",
                    "-signature",
                    work / "signature",
                    work / "body",
                ],
                capture_output=True,
                timeout=20,
                env=environment(),
            )
            if result.returncode == 0:
                return
    raise Fault("signature_invalid")


def libc() -> tuple[int, ...]:
    name, _, value = (os.confstr("CS_GNU_LIBC_VERSION") or "").partition(" ")
    require(name == "glibc", "unsupported_platform")
    return tuple(int(x) for x in value.split("."))


def matches(asset: dict) -> bool:
    arch = {"aarch64": "arm64", "x86_64": "x86_64"}.get(platform.machine())
    return (
        asset["os"] == "linux"
        and asset["arch"] == arch
        and tuple(int(x) for x in asset["glibc"].split(".")) <= libc()
    )


def parse(body: bytes) -> Offer:
    """Runs only after the signature has been accepted."""
    try:
        data = json.loads(body)
        require(
            data["format"] == 1 and order(data["version"])[3] == STABLE,
            "manifest_invalid",
        )
        apis = tuple(data["supported_api_majors"])
        require(apis and all(type(x) is int for x in apis), "manifest_invalid")
        require(URL(data["release_url"]).scheme == "https", "manifest_invalid")
        asset = next((dict(a) for a in data["assets"] if matches(a)), None)
        if asset:
            require(
                re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", asset["name"])
                and re.fullmatch("[0-9a-f]{64}", asset["sha256"])
                and all(
                    type(asset[k]) is int and 0 < asset[k] <= LIMIT
                    for k in ("size", "unpacked")
                ),
                "manifest_invalid",
            )
        return Offer(data["version"], apis, data["release_url"], asset)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Fault("manifest_invalid") from None


async def get(
    http: ClientSession,
    feed: str,
    name: str,
    limit: int,
    write: Callable,
    *,
    on_progress: Callable[[int], None] | None = None,
) -> None:
    """Redirects may leave the feed only over HTTPS. Content is checked later."""
    url = URL(feed + name)
    origin = url.origin()
    for _ in range(5):
        async with http.get(url, allow_redirects=False) as response:
            if response.status in REDIRECTS:
                url = url.join(URL(response.headers.get("Location", "")))
                require(
                    url.scheme == "https" or url.origin() == origin, "download_failed"
                )
                continue
            require(response.status == 200, "download_failed")
            received = 0
            async for chunk in response.content.iter_chunked(2**18):
                received += len(chunk)
                require(received <= limit, "download_failed")
                await asyncio.to_thread(write, chunk)
                if on_progress:
                    on_progress(received)
            return
    raise Fault("download_failed")


def session() -> ClientSession:
    return ClientSession(
        timeout=TIMEOUT,
        cookie_jar=DummyCookieJar(),
        headers={"User-Agent": "bluadio", "Accept-Encoding": "identity"},
    )


async def latest(source: Trust) -> Offer:
    body, signature = bytearray(), bytearray()
    try:
        async with asyncio.timeout(30), session() as http:
            await get(http, source.feed, "release.json", 65536, body.extend)
            await get(http, source.feed, "release.json.sig", 1024, signature.extend)
    except (ClientError, OSError, ValueError):
        raise Fault("download_failed") from None
    await asyncio.to_thread(verify, source.keys, bytes(body), bytes(signature))
    return parse(bytes(body))


async def download(
    source: Trust,
    asset: dict,
    path: Path,
    *,
    on_progress: Callable[[int], None] | None = None,
) -> None:
    checksum = hashlib.sha256()
    size = 0
    try:
        with path.open("wb") as out:

            def write(chunk: bytes) -> None:
                nonlocal size
                size += len(chunk)
                checksum.update(chunk)
                out.write(chunk)

            async with session() as http:
                await get(
                    http,
                    source.feed,
                    asset["name"],
                    asset["size"],
                    write,
                    on_progress=on_progress,
                )
    except OSError as exc:
        # aiohttp connection errors are OSErrors too, but never ENOSPC.
        full = exc.errno in (errno.ENOSPC, errno.EDQUOT)
        raise Fault("insufficient_space" if full else "download_failed") from None
    except (ClientError, ValueError):
        raise Fault("download_failed") from None
    require(
        size == asset["size"] and checksum.hexdigest() == asset["sha256"],
        "checksum_mismatch",
    )


def unpack(archive: Path, asset: dict, target: Path) -> None:
    """Only the program is extracted. Archive paths are never used as paths."""
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                if member.name != "bluadio":
                    continue
                require(
                    member.isreg() and member.size == asset["unpacked"],
                    "manifest_invalid",
                )
                source = tar.extractfile(member)
                assert source
                with target.open("wb") as out:
                    shutil.copyfileobj(source, out)
                    out.flush()
                    os.fchmod(out.fileno(), 0o700)
                    os.fsync(out.fileno())
                return
    except (tarfile.TarError, EOFError):
        pass
    raise Fault("manifest_invalid")
