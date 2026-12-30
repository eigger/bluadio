"""Fetch administrator-approved origins only. MPV never receives a URL."""

from collections.abc import Awaitable, Callable

from aiohttp import (
    ClientError,
    ClientResponse,
    ClientSession,
    ClientTimeout,
    DummyCookieJar,
)
from yarl import URL

from .ledger import Fault, require

REDIRECTS = (301, 302, 303, 307, 308)
TIMEOUT = ClientTimeout(total=None, connect=10, sock_connect=10, sock_read=15)


def allowed(value: str, origins: list[str]) -> URL:
    try:
        if any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
            raise ValueError
        url = URL(value)
        if (
            url.scheme not in ("http", "https")
            or not url.host
            or url.user is not None
            or url.password is not None
            or str(url.origin()) not in origins
        ):
            raise ValueError
    except ValueError:
        # The parser error may quote a signed URL.
        raise Fault("origin_denied") from None
    return url.with_fragment(None)


def check(response: ClientResponse) -> None:
    if response.status in (401, 403):
        raise Fault("media_unauthorized")
    require(response.status == 200, "playback_failed")
    kind = response.content_type.lower()
    playlist = any(x in kind for x in ("mpegurl", "scpls", "xspf", "dash"))
    require(
        not playlist
        and (
            kind.startswith(("audio/", "video/"))
            or kind
            in ("application/octet-stream", "application/ogg", "binary/octet-stream")
        ),
        "unsupported_media",
    )


async def fetch(
    value: str,
    origins: Callable[[], list[str]],
    write: Callable[[bytes], Awaitable[None]],
) -> None:
    """Every redirect hop is compared with the current policy before connecting."""
    url = allowed(value, origins())
    try:
        async with ClientSession(
            timeout=TIMEOUT,
            cookie_jar=DummyCookieJar(),
            headers={"User-Agent": "bluadio", "Accept-Encoding": "identity"},
        ) as http:
            for _ in range(5):
                async with http.get(url, allow_redirects=False) as response:
                    if response.status in REDIRECTS:
                        target = response.headers.get("Location", "")
                        url = allowed(str(url.join(URL(target))), origins())
                        continue
                    check(response)
                    async for chunk in response.content.iter_chunked(65536):
                        await write(chunk)
                    return
            raise Fault("playback_failed")
    except TimeoutError:
        raise Fault("timeout") from None
    except (ClientError, OSError, ValueError):
        raise Fault("playback_failed") from None
