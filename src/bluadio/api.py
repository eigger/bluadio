"""Single-process enrollment and state API. No hardware permissions."""

import asyncio
import base64
import hashlib
import secrets
from importlib.metadata import version
from uuid import UUID, uuid4

from aiohttp import web

from .runtime import Runtime


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Control:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.code_hash = ""
        self.deadline = 0.0
        self.attempts = 0
        self.token_hash = ""
        self.owner: tuple[str, bytes] | None = None
        self.clients: set[web.WebSocketResponse] = set()
        self.enabled = True
        self.seq = 0
        self.epoch = str(uuid4())

    def issue(self) -> str:
        code = secrets.token_urlsafe(12)
        self.code_hash = digest(code)
        self.deadline = self.runtime.clock() + 600
        self.attempts = 5
        return code

    async def close(self, app: web.Application) -> None:
        await asyncio.gather(*(ws.close(code=1008) for ws in tuple(self.clients)))

    async def enroll(self, r: web.Request) -> web.Response:
        if not r.secure:
            return error(403, "forbidden")
        try:
            body = await r.json()
            code = body["code"]
            controller = str(UUID(str(body["controller_id"])))
            secret = base64.b64decode(body["device_key_secret"], validate=True)
            if (
                not isinstance(code, str)
                or len(secret) != 32
                or body["media_origins"] != []
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return error(422, "invalid_argument")
        if self.attempts <= 0 or self.runtime.clock() >= self.deadline:
            return error(401, "unauthorized")
        self.attempts -= 1
        if not secrets.compare_digest(self.code_hash, digest(code)):
            return error(401, "unauthorized")
        if self.owner and self.owner != (controller, secret):
            return error(403, "forbidden")
        self.attempts = 0
        self.owner = (controller, secret)
        token = secrets.token_urlsafe(32)
        self.token_hash = digest("Bearer " + token)
        await self.close(r.app)
        return web.json_response(
            {
                "bridge_id": self.runtime.store.identity(),
                "api_major": 1,
                "token": token,
                "scopes": ["control"],
            },
            headers={"Cache-Control": "no-store"},
        )

    def state(self) -> dict:
        return {
            "bridge_id": self.runtime.store.identity(),
            "api_major": 1,
            "service_version": version("bluadio"),
            "deployment": "standalone",
            "capabilities": [],
            "epoch": self.epoch,
            "seq": self.seq,
            "adapters": [],
            "speakers": [],
            "discovery_enabled": self.enabled,
            "candidates": [],
            "leases": [],
            "maintenance": False,
        }

    def event(self, kind: str, data: dict) -> dict:
        return {"epoch": self.epoch, "seq": self.seq, "type": kind, "data": data}

    def authorized(self, r: web.Request) -> bool:
        return r.secure and secrets.compare_digest(
            self.token_hash, digest(r.headers.get("Authorization", ""))
        )

    async def handle(self, r: web.Request) -> web.StreamResponse:
        if not self.authorized(r):
            return error(401, "unauthorized")
        if r.path == "/v1/state":
            return web.json_response(self.state())
        if r.path == "/v1/session":
            self.token_hash = ""
            await self.close(r.app)
            return web.Response(status=204)
        ws = web.WebSocketResponse(heartbeat=30, timeout=2)
        await ws.prepare(r)
        if not self.authorized(r):
            await ws.close(code=1008)
            return ws
        self.clients.add(ws)
        try:
            await ws.send_json(self.event("snapshot", self.state()))
            async for _ in ws:
                await ws.close(code=1008)
        finally:
            self.clients.discard(ws)
        return ws

    def app(self) -> web.Application:
        app = web.Application(client_max_size=8192)
        app.router.add_post("/v1/enroll", self.enroll)
        app.router.add_get("/v1/state", self.handle, allow_head=False)
        app.router.add_get("/v1/events", self.handle, allow_head=False)
        app.router.add_delete("/v1/session", self.handle)
        app.on_shutdown.append(self.close)
        return app


def error(status: int, code: str) -> web.Response:
    return web.json_response({"error_code": code, "retryable": False}, status=status)
