"""Single-process enrollment and state API. No hardware permissions."""

import asyncio
import base64
import hashlib
import json
import secrets
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from importlib.metadata import version
from uuid import UUID, uuid4

from aiohttp import web
from yarl import URL

from .ble import BleProxy
from .bluez import SINK, BlueZ
from .device_info import host_info
from .devices import DeviceManager
from .ledger import Fault, require, uuid
from .maintenance import Maintenance
from .proxy import Proxy
from .runtime import Database, Runtime, Session
from .sendspin import SendspinManager
from .update import failure

# Enrolling already takes the fingerprint and a code from the device, and only newer
# releases signed by the project can be installed. Updates need no further grant.
SCOPES = ["control", "update"]


def origins(values: object) -> list[str]:
    if not isinstance(values, list) or len(values) > 32:
        raise ValueError
    result = []
    for value in values:
        if (
            not isinstance(value, str)
            or any(c.isspace() or ord(c) < 32 for c in value)
            or any(c in value for c in "?#@\\")
        ):
            raise ValueError
        url = URL(value)
        if (
            url.scheme not in ("http", "https")
            or not url.host
            or not url.port
            or url.raw_path != "/"
            or value.rstrip("/") != str(url.origin()).rstrip("/")
        ):
            raise ValueError
        result.append(str(url.origin()))
    return result


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Control:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.code_hash = ""
        self.deadline = 0.0
        self.attempts = 0
        self.session = runtime.store.session()
        self.clients: set[web.WebSocketResponse] = set()
        self.enabled = False
        self.seq = 0
        self.epoch = str(uuid4())
        self.queues: dict[web.WebSocketResponse, asyncio.Queue] = {}
        self.background: list[asyncio.Task] = []
        self.tap: Callable[[str, dict], None] | None = None
        self.proxy = (
            Proxy(runtime, self.emit)
            if runtime.bluetooth and isinstance(runtime.store, Database)
            else None
        )
        self.ble: BleProxy | None = None
        if runtime.ble and isinstance(runtime.store, Database):
            self.ble = BleProxy(
                runtime.store.identity(),
                runtime.store,
                runtime.ble,
                runtime.clock,
                is_route_device=self._is_route_device,
                is_maintenance=lambda: bool(self.proxy and self.proxy.maintenance),
                has_session=lambda: bool(self.session and self.session.token_hash),
                epoch=self.epoch,
            )
        self.devices: DeviceManager | None = None
        if runtime.devices and isinstance(runtime.store, Database):
            self.devices = DeviceManager(
                runtime.store.identity(),
                runtime.store,
                runtime.devices,
                runtime.clock,
                has_session=lambda: bool(self.session and self.session.token_hash),
                is_maintenance=lambda: bool(self.proxy and self.proxy.maintenance),
                is_adapter_busy=lambda a: bool(
                    self.proxy and a in self.proxy.audio_busy()
                ),
                is_adapter_available=lambda a: bool(
                    self.proxy and a in self.proxy.scans.radios()
                ),
                adapter_role=lambda a: self.ble.adapter_role(a) if self.ble else "dual",
                external_link_users=self._external_link_users,
                external_bond_users=self._external_bond_users,
                find_route_by_key=self._find_route_by_key,
                find_route_by_sid=self._find_route_by_sid,
                find_candidate=(
                    self.proxy.scans.candidate_device if self.proxy else None
                ),
                yield_scan=self._yield_scan,
                has_external_request=lambda rid: bool(
                    self.proxy and self.proxy.book.request(rid)
                ),
                hid=runtime.hid,
                adapter_address=(
                    runtime.devices.adapter_address
                    if isinstance(runtime.devices, BlueZ)
                    else None
                ),
                audio_input_backend=runtime.audio_input,
                profile_backend=runtime.profile_switch,
                is_speaker_playing=lambda sid: bool(
                    self.proxy
                    and any(
                        v.get("speaker_id") == sid
                        and v.get("status") in ("active", "draining")
                        for v in self.proxy.book.live()
                    )
                ),
                epoch=self.epoch,
            )
        if self.proxy:
            if self.ble or self.devices:
                self.proxy.ble_shared = self._is_link_shared
                self.proxy.bond_shared = self._is_bond_shared
                self.proxy.on_adapters = self._on_adapters
            if self.devices:
                self.proxy.device_busy = self.devices.busy_adapters
                self.proxy.set_device_volume = self.devices.set_device_volume
                self.proxy.device_volume_report = self.devices.device_volume_report
                self.proxy.mark_mpv_volume = self.devices.mark_mpv_volume
                if (
                    self.devices.profile_backend is not None
                    and self.devices.audio_input_backend is not None
                    and self.runtime.audio is not None
                    and callable(getattr(self.runtime.audio, "suspend_finite", None))
                    and callable(getattr(self.runtime.audio, "restore_finite", None))
                    and callable(getattr(self.runtime.audio, "finite_ready", None))
                ):
                    self.proxy.finite_device_valid = self.devices.finite_device_valid
                    self.proxy.finite_device_for_lease = (
                        self.devices.finite_device_for_lease
                    )
                    self.proxy.finite_revoke = self.devices.revoke_finite_capture
                    self.devices.finite_capture_valid = self.proxy.finite_valid
                    self.devices.finite_capture_admit = self.proxy.finite_capture_admit
                    self.devices.finite_capture_created = (
                        self.proxy.finite_capture_created
                    )
                    self.devices.finite_capture_finalized = (
                        self.proxy.finite_capture_finalized
                    )
            if self.ble:
                self.proxy.ble_audio_allowed = self.ble.audio_allowed
                self.proxy.ble_role = self.ble.adapter_role
                self.proxy.scans.audio_allowed = self.ble.audio_allowed
        if isinstance(runtime.bluetooth, BlueZ) and (self.ble or self.devices):
            runtime.bluetooth.shared = self._is_link_shared
            runtime.bluetooth.bond_shared = self._is_bond_shared

        self.sendspin: SendspinManager | None = None
        if (
            self.proxy
            and isinstance(runtime.store, Database)
            and runtime.sendspin_transport is not None
            and runtime.sendspin_audio is not None
        ):

            def _audio_input_busy(sid: str) -> bool:
                if not self.devices:
                    return False
                for rec in self.devices.list_devices().get("devices", []):
                    if rec.get("speaker_id") != sid:
                        continue
                    if rec.get("profile_transition") in (
                        "preparing",
                        "capturing",
                        "restoring",
                        "restore_failed",
                    ):
                        return True
                    audio_in = rec.get("audio_input")
                    if (
                        isinstance(audio_in, dict)
                        and audio_in.get("state") == "capturing"
                    ):
                        return True
                return False

            self.sendspin = SendspinManager(
                runtime.store,
                runtime.clock,
                transport=runtime.sendspin_transport,
                output_factory=runtime.sendspin_audio,
                proxy_provider=lambda: self.proxy,
                output_delay=runtime.output_delay,
                audio_provider=lambda: self.runtime.audio,
                has_session=lambda: bool(self.session and self.session.token_hash),
                has_subscribers=lambda: bool(
                    self.queues
                    and self.session
                    and self.session.token_hash
                    and self.sendspin
                    and self.sendspin.has_event_subscribers
                ),
                is_maintenance=lambda: bool(self.proxy and self.proxy.maintenance),
                audio_input_busy=_audio_input_busy,
                epoch=self.epoch,
            )
            self.proxy.sendspin = self.sendspin
            self.proxy.audio_input_busy = self.sendspin._audio_input_busy

        self.updates = None
        self.updates_error = "update_unavailable"
        if runtime.update and self.proxy:
            try:
                self.updates = Maintenance(runtime.update, self.proxy, self.emit)
            except (RuntimeError, OSError) as exc:
                # A damaged journal disables updates, never playback.
                print(exc, flush=True)
                self.updates_error = failure(exc)

    def issue(self) -> str:
        code = secrets.token_urlsafe(12)
        self.code_hash = digest(code)
        self.deadline = self.runtime.clock() + 600
        self.attempts = 5
        return code

    async def close(self, app: web.Application) -> None:
        await self.disconnect_clients()

    async def enroll(self, r: web.Request) -> web.Response:
        if not r.secure:
            return error(403, "forbidden")
        try:
            body = await r.json()
            code = body["code"]
            controller = str(UUID(str(body["controller_id"])))
            secret = base64.b64decode(body["device_key_secret"], validate=True)
            if not isinstance(code, str) or len(secret) != 32 or not code.isascii():
                raise ValueError
            allowed = origins(body["media_origins"])
        except (KeyError, TypeError, ValueError):
            return error(422, "invalid_argument")
        if self.attempts <= 0 or self.runtime.clock() >= self.deadline:
            return error(401, "unauthorized")
        self.attempts -= 1
        if not secrets.compare_digest(self.code_hash, digest(code)):
            return error(401, "unauthorized")
        if (
            not self.runtime.store.accepts(controller, secret)
            or self.session
            and (
                self.session.controller != controller
                or not secrets.compare_digest(self.session.secret, secret)
            )
        ):
            return error(403, "forbidden")
        self.attempts = 0
        token = secrets.token_urlsafe(32)
        self.persist(
            Session(controller, secret, digest("Bearer " + token), allowed, True)
        )
        if self.ble:
            await self.ble.on_session_change(authorized=True)
        if self.devices:
            await self.devices.on_session_change(authorized=True)
        if self.sendspin:
            await self.sendspin.on_session_change(authorized=True)
        await self.close(r.app)
        return web.json_response(
            {
                "bridge_id": self.runtime.store.identity(),
                "api_major": 1,
                "token": token,
                "scopes": SCOPES,
            },
            headers={"Cache-Control": "no-store"},
        )

    def persist(self, session: Session) -> None:
        self.runtime.store.save(session)
        self.session = session

    async def _yield_scan(self, adapter_id: str) -> None:
        if self.proxy:
            self.proxy.scans.pause(adapter_id)
            await self.proxy.yield_scan(adapter_id)

    async def _on_adapters(self, adapters: dict[str, dict]) -> None:
        if self.ble:
            with suppress(Exception):
                async with asyncio.timeout(5):
                    await self.ble.refresh_adapters(adapters)
        if self.devices:
            with suppress(Exception):
                async with asyncio.timeout(5):
                    await self.devices.sync(adapters)

    def _has_route_device(self, adapter_id: str, address: str) -> bool:
        if not self.proxy:
            return False
        rows = self.proxy.db.execute(
            "SELECT body, address FROM routes WHERE upper(address)=?",
            (address.upper(),),
        ).fetchall()
        return any(
            json.loads(body).get("adapter_id") == adapter_id for body, _addr in rows
        )

    def _is_route_device(self, adapter_id: str, address: str) -> bool:
        return self._has_route_device(adapter_id, address) or bool(
            self.devices and self.devices.is_bond_shared(adapter_id, address)
        )

    def _is_link_shared(self, adapter_id: str, address: str) -> bool:
        return bool(
            (self.ble and self.ble.is_shared(adapter_id, address))
            or (self.devices and self.devices.is_link_held(adapter_id, address))
        )

    def _is_bond_shared(self, adapter_id: str, address: str) -> bool:
        return bool(
            (self.ble and self.ble.is_shared(adapter_id, address))
            or (self.devices and self.devices.is_bond_shared(adapter_id, address))
        )

    def _external_link_users(self, adapter_id: str, address: str) -> set[str] | None:
        users: set[str] = set()
        target = address.upper()
        if self.proxy:
            for lease in self.proxy.book.live():
                if lease.get("adapter_id") != adapter_id:
                    continue
                sid = lease.get("speaker_id")
                if sid:
                    row = self.proxy.db.execute(
                        "SELECT address FROM routes WHERE sid=?", (sid,)
                    ).fetchone()
                    if row and str(row[0]).upper() == target:
                        users.add("audio_output")
                op_row = self.proxy.db.execute(
                    "SELECT address FROM operations WHERE lid=?", (lease["lease_id"],)
                ).fetchone()
                if op_row and str(op_row[0]).upper() == target:
                    users.add("audio_output")
            if adapter_id in self.proxy.local:
                users.add("local_audio")
            if (
                self.proxy.runtime.quiet
                and not adapter_id.startswith("pw-")
                and self.proxy.linked(adapter_id, target)
                and not self.proxy.runtime.quiet(adapter_id, target)
            ):
                users.add("external_audio")
        if self.ble and self.ble.is_shared(adapter_id, target):
            users.add("ble_proxy")
        return users

    def _external_bond_users(self, adapter_id: str, address: str) -> set[str] | None:
        users: set[str] = set()
        target = address.upper()
        if self._has_route_device(adapter_id, target):
            users.add("audio_output")
        if self.proxy:
            for lease in self.proxy.book.live():
                if lease.get("adapter_id") != adapter_id:
                    continue
                op_row = self.proxy.db.execute(
                    "SELECT address FROM operations WHERE lid=?", (lease["lease_id"],)
                ).fetchone()
                if op_row and str(op_row[0]).upper() == target:
                    users.add("audio_output")
        if (self.ble and self.ble.is_shared(adapter_id, target)) or (
            isinstance(self.runtime.store, Database)
            and self.runtime.store.has_ble_bond(adapter_id, target)
        ):
            users.add("ble_proxy")
        return users

    def _find_route_by_key(self, device_key: str) -> dict | None:
        if not self.proxy:
            return None
        row = self.proxy.db.execute(
            "SELECT body, address FROM routes WHERE device=?", (device_key,)
        ).fetchone()
        if not row:
            return None
        return {**json.loads(row[0]), "address": row[1]}

    def _find_route_by_sid(self, speaker_id: str) -> dict | None:
        if not self.proxy:
            return None
        row = self.proxy.db.execute(
            "SELECT body, address FROM routes WHERE sid=?", (speaker_id,)
        ).fetchone()
        if not row:
            return None
        return {**json.loads(row[0]), "address": row[1]}

    async def revoke(self) -> None:
        self.attempts = 0
        self.code_hash = ""
        await self.end_session()

    async def end_session(self) -> None:
        if self.session:
            self.persist(replace(self.session, token_hash=""))
        if self.ble:
            await self.ble.revoke()
        if self.devices:
            await self.devices.revoke()
        if self.sendspin:
            await self.sendspin.revoke()
        await self.disconnect_clients()

    async def disconnect_clients(self) -> None:
        clients = tuple(self.clients)
        self.clients.clear()
        self.queues.clear()
        await asyncio.gather(
            *(ws.close(code=1008) for ws in clients),
            *([self.proxy.stop()] if self.proxy else []),
        )

    def state(self) -> dict:
        capabilities = (
            ["self_update"] if self.updates and self.updates.updater.source else []
        )
        if self.ble:
            capabilities.append("ble_proxy")
        if self.devices:
            capabilities.extend(["bluetooth_devices", "battery", "avrcp", "hid_input"])
            if callable(getattr(self.devices.backend, "write_device_volume", None)):
                capabilities.append("device_volume")
            if self.devices.audio_input_backend is not None:
                capabilities.extend(["audio_input", "audio_input_cancel_missing"])
            if self.devices.profile_backend is not None:
                capabilities.append("output_recovery")
            if self.proxy and self.proxy.finite_device_valid:
                capabilities.append("finite_headset_resume")
        if self.sendspin:
            capabilities.extend(
                [
                    "sendspin",
                    "sendspin_discovery",
                    "sendspin_pairing",
                    "sendspin_artwork",
                ]
            )
            if self.sendspin.can_local_announce():
                capabilities.append("sendspin_local_announce")
        payload = {
            "bridge_id": self.runtime.store.identity(),
            "api_major": 1,
            "service_version": version("bluadio"),
            "deployment": "standalone",
            "scopes": SCOPES,
            "capabilities": capabilities,
            "epoch": self.epoch,
            "seq": self.seq,
            "adapters": [],
            "speakers": [],
            "discovery_enabled": False,
            "candidates": [],
            "leases": [],
            "maintenance": False,
            **(self.proxy.state() if self.proxy else {}),
        }
        if self.ble:
            payload["ble_proxy"] = self.ble.state()
        if host := host_info():
            payload["host"] = host
        return payload

    def event(self, kind: str, data: dict) -> dict:
        return {"epoch": self.epoch, "seq": self.seq, "type": kind, "data": data}

    def authorized(self, r: web.Request) -> bool:
        return (
            self.session is not None
            and r.secure
            and secrets.compare_digest(
                self.session.token_hash, digest(r.headers.get("Authorization", ""))
            )
        )

    async def handle(self, r: web.Request) -> web.StreamResponse:
        if not self.authorized(r):
            return error(401, "unauthorized")
        if r.path == "/v1/state":
            return web.json_response(self.state())
        if r.path == "/v1/session":
            await self.end_session()
            return web.Response(status=204)
        if r.method == "PUT":
            try:
                body = await r.json()
                if not self.authorized(r) or not self.session:
                    return error(401, "unauthorized")
                if r.path == "/v1/media-origins":
                    allowed = origins(body["media_origins"])
                    self.persist(replace(self.session, origins=allowed))
                    return web.json_response({"media_origins": allowed})
                enabled = body["enabled"]
                if type(enabled) is not bool:
                    raise ValueError
            except (TypeError, ValueError, KeyError):
                return error(422, "invalid_argument")
            self.runtime.store.discovery(False)
            self.enabled = False
            return web.json_response({"enabled": False})
        ws = web.WebSocketResponse(heartbeat=30, timeout=2)
        await ws.prepare(r)
        if not self.authorized(r):
            await ws.close(code=1008)
            return ws
        self.clients.add(ws)
        queue: asyncio.Queue = asyncio.Queue(128)
        self.queues[ws] = queue
        queue.put_nowait(self.event("snapshot", self.state()))
        if self.sendspin and len(self.queues) == 1:
            self.sendspin.controller_changed()
        sender = asyncio.create_task(self.send(ws, queue))
        try:
            async for _ in ws:
                await ws.close(code=1008)
        finally:
            self.clients.discard(ws)
            self.queues.pop(ws, None)
            if self.sendspin and not self.queues:
                self.sendspin.controller_changed()
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        return ws

    def emit(self, kind: str, data: dict) -> None:
        self.seq += 1
        msg = self.event(kind, data)
        if self.tap:
            self.tap(kind, data)
        for ws, q in tuple(self.queues.items()):
            if q.full():
                del self.queues[ws]
                asyncio.create_task(ws.close(code=1013))
            else:
                q.put_nowait(msg)

    async def send(self, ws: web.WebSocketResponse, queue: asyncio.Queue) -> None:
        try:
            while True:
                await ws.send_json(await queue.get())
        except (ConnectionError, RuntimeError):
            await ws.close()

    async def start(self, app: web.Application) -> None:
        if self.proxy:
            self.background = [
                asyncio.create_task(self.proxy.monitor()),
                asyncio.create_task(self.watch()),
            ]
            if self.updates:
                self.background.append(asyncio.create_task(self.updates.watch()))
            if self.ble:
                self.background.append(asyncio.create_task(self._watch_maintenance()))
                if (
                    self.ble.enabled
                    and self.ble._session_active()
                    and not self.ble.clients
                ):
                    self.ble._schedule_grace()

    async def _watch_maintenance(self) -> None:
        assert self.proxy and self.ble
        was = self.proxy.maintenance
        while True:
            cur = self.proxy.maintenance
            if cur and not was:
                await self.ble.pause_for_maintenance()
            elif was and not cur:
                await self.ble.refresh_adapters()
            was = cur
            await asyncio.sleep(0.2)

    async def watch(self) -> None:
        assert self.proxy
        while True:
            self.proxy.tick(
                self.enabled,
                bool(self.clients and self.session and self.session.token_hash),
            )
            if self.devices:
                self.devices.tick()
            if self.sendspin:
                self.sendspin.tick()
            await asyncio.sleep(0.2)

    async def shutdown(self, app: web.Application) -> None:
        for task in self.background:
            task.cancel()
        await asyncio.gather(*self.background, return_exceptions=True)
        if self.updates:
            await self.updates.close()
        if self.ble:
            await self.ble.stop()
        if self.devices:
            await self.devices.stop()
        if self.sendspin:
            await self.sendspin.stop()
        await self.close(app)
        if self.proxy:
            await self.proxy.radio.close()

    async def ble_http(self, r: web.Request) -> web.StreamResponse:
        if not self.authorized(r):
            return error(401, "unauthorized")
        if not self.ble:
            return error(404, "not_found")
        if r.path == "/v1/ble/events":
            return await self.ble.handle_ws(r, authorized=lambda: self.authorized(r))
        b: dict = {}
        try:
            if r.method in ("POST", "PUT"):
                data = await r.json()
                require(isinstance(data, dict))
                b = data
            if not self.authorized(r):
                return error(401, "unauthorized")
            if r.path == "/v1/ble/config":
                if r.method == "GET":
                    return web.json_response(self.ble.public_config())
                try:
                    result = await self.ble.apply_config(
                        b, authorized=lambda: self.authorized(r)
                    )
                except Fault:
                    if self.proxy:
                        self.proxy.sync_ble_roles()
                    raise
                if self.proxy:
                    self.proxy.sync_ble_roles()
                    await self.proxy.refresh()
                return web.json_response(result)
            if r.path == "/v1/ble/active-window":
                return web.json_response(await self.ble.active_window(b))
            if r.path == "/v1/ble/connections":
                if r.method == "GET":
                    return web.json_response(self.ble.list_connections())
                return web.json_response(await self.ble.connect(b), status=201)
            if r.path.startswith("/v1/ble/requests/"):
                req_id = r.match_info["request_id"]
                if r.method == "GET":
                    return web.json_response(self.ble.get_request(req_id))
                return web.json_response(await self.ble.cancel_request(req_id))
            handle = r.match_info["handle"]
            if r.method == "DELETE":
                gen = int(r.query["generation"])
                return web.json_response(await self.ble.disconnect(handle, gen))
            if r.path.endswith("/services"):
                gen = int(r.query["generation"])
                refresh = r.query.get("refresh", "false")
                require(refresh in ("true", "false"))
                return web.json_response(
                    await self.ble.services(handle, gen, refresh == "true")
                )
            if r.path.endswith("/read"):
                return web.json_response(await self.ble.read(handle, b))
            if r.path.endswith("/write"):
                return web.json_response(await self.ble.write(handle, b))
            if r.path.endswith("/notify"):
                return web.json_response(await self.ble.notify(handle, b))
            if r.path.endswith("/pair"):
                return web.json_response(await self.ble.pair(handle, b))
            if r.path.endswith("/clear-cache"):
                return web.json_response(await self.ble.clear_cache(handle, b))
            raise Fault("not_found", 404)
        except (ValueError, KeyError, TypeError, Fault) as exc:
            fault = exc if isinstance(exc, Fault) else Fault("invalid_argument", 422)
            payload: dict = {"error_code": fault.code, "retryable": fault.retryable}
            if fault.recovery:
                payload["recovery"] = fault.recovery
            if isinstance(b.get("request_id"), str) and len(b["request_id"]) == 36:
                payload["request_id"] = b["request_id"]
            return web.json_response(payload, status=fault.status)

    async def devices_http(self, r: web.Request) -> web.StreamResponse:
        if not self.authorized(r):
            return error(401, "unauthorized")
        if not self.devices:
            return error(404, "not_found")
        if r.path == "/v1/devices/events":
            return await self.devices.handle_ws(
                r, authorized=lambda: self.authorized(r)
            )
        if r.path.startswith("/v1/audio-input/sessions/") and r.path.endswith(
            "/stream"
        ):
            return await self.devices.handle_audio_input_stream(
                r,
                r.match_info["id"],
                authorized=lambda: self.authorized(r),
            )
        b: dict = {}
        try:
            if r.method in ("POST", "PUT"):
                data = await r.json()
                require(isinstance(data, dict))
                b = data
            if not self.authorized(r) or not self.session:
                return error(401, "unauthorized")
            method = r.method
            ident = r.match_info.get("id", "")
            if r.path == "/v1/audio-input/cancel-missing" and method == "POST":
                return web.json_response(self.devices.cancel_missing_audio_input(b))
            if r.path == "/v1/audio-input/sessions" and method == "POST":
                res = await self.devices.create_audio_input_session(b)
                if not self.authorized(r) or not self.session:
                    await self.devices.stop_audio_input_session(
                        res["session_id"], reason="unauthorized"
                    )
                    return error(401, "unauthorized")
                return web.json_response(
                    res, status=201, headers={"Cache-Control": "no-store"}
                )
            if r.path.startswith("/v1/audio-input/sessions/"):
                if r.path.endswith("/mute") and method == "POST":
                    res = await self.devices.mute_audio_input_session(ident, b)
                    if not self.authorized(r) or not self.session:
                        return error(401, "unauthorized")
                    return web.json_response(res)
                if method == "DELETE":
                    res = await self.devices.stop_audio_input_session(
                        ident, reason="stopped"
                    )
                    if not self.authorized(r) or not self.session:
                        return error(401, "unauthorized")
                    return web.json_response(res)
                raise Fault("not_found", 404)
            if r.path == "/v1/devices":
                if method == "GET":
                    return web.json_response(self.devices.list_devices())
                return web.json_response(self.devices.register(b), status=202)
            if r.path.endswith("/connect"):
                res = await self.devices.connect(ident, b)
                if not self.authorized(r) or not self.session:
                    return error(401, "unauthorized")
                return web.json_response(res)
            if r.path.endswith("/disconnect"):
                res = await self.devices.disconnect(ident, b)
                if not self.authorized(r) or not self.session:
                    return error(401, "unauthorized")
                return web.json_response(res)
            if r.path.endswith("/config"):
                return web.json_response(self.devices.update_config(ident, b))
            if r.path.endswith("/learn"):
                if method == "DELETE":
                    return web.json_response(self.devices.cancel_learn(ident))
                return web.json_response(self.devices.learn(ident, b))
            if r.path.endswith("/restore-output") and method == "POST":
                res = await self.devices.restore_output(ident, b)
                if not self.authorized(r) or not self.session:
                    return error(401, "unauthorized")
                return web.json_response(res)
            if method == "GET":
                return web.json_response(self.devices.get_device(ident))
            if method == "DELETE":
                unpair = r.query.get("unpair", "false")
                confirm = r.query.get("confirm_shared", "false")
                require(unpair in ("true", "false") and confirm in ("true", "false"))
                req_id = r.query.get("request_id")
                res = await self.devices.delete(
                    ident,
                    unpair=unpair == "true",
                    confirm_shared=confirm == "true",
                    request_id=req_id,
                )
                if not self.authorized(r) or not self.session:
                    return error(401, "unauthorized")
                return web.json_response(res)
            raise Fault("not_found", 404)
        except (ValueError, KeyError, TypeError, Fault) as exc:
            fault = exc if isinstance(exc, Fault) else Fault("invalid_argument", 422)
            payload: dict = {"error_code": fault.code, "retryable": fault.retryable}
            if fault.recovery:
                payload["recovery"] = fault.recovery
            req_id = b.get("request_id") or r.query.get("request_id")
            if isinstance(req_id, str) and len(req_id) == 36:
                payload["request_id"] = req_id
            return web.json_response(payload, status=fault.status)

    async def sendspin_http(self, r: web.Request) -> web.StreamResponse:
        if not self.authorized(r):
            return error(401, "unauthorized")
        if not self.sendspin:
            return error(404, "not_found")
        if r.path == "/v1/sendspin/events":
            return await self.sendspin.handle_ws(
                r, authorized=lambda: self.authorized(r)
            )
        b: dict = {}
        try:
            if r.method in ("POST", "PUT"):
                data = await r.json()
                require(isinstance(data, dict))
                b = data
            if not self.authorized(r) or not self.session:
                return error(401, "unauthorized")
            if r.path == "/v1/sendspin/config":
                if r.method == "GET":
                    return web.json_response(self.sendspin.public_config())
                return web.json_response(await self.sendspin.apply_config(b))
            if r.method == "GET" and r.path == "/v1/sendspin/discover":
                result = await self.sendspin.discover_servers()
                if not self.authorized(r):
                    return error(401, "unauthorized")
                return web.json_response(result, headers={"Cache-Control": "no-store"})
            if r.method == "POST" and r.path == "/v1/sendspin/probe":
                result = await self.sendspin.probe_server(b)
                if not self.authorized(r):
                    return error(401, "unauthorized")
                return web.json_response(result, headers={"Cache-Control": "no-store"})
            if r.path.endswith("/pairing"):
                result = await self.sendspin.pairing(r.match_info["id"], b)
                if not self.authorized(r):
                    return error(401, "unauthorized")
                return web.json_response(result, headers={"Cache-Control": "no-store"})
            if r.path == "/v1/sendspin/state":
                return web.json_response(self.sendspin.state())
            if (
                r.method == "GET"
                and r.path.startswith("/v1/sendspin/speakers/")
                and r.path.endswith("/artwork")
            ):
                sid = uuid(r.match_info["id"])
                artwork = self.sendspin.get_artwork(sid)
                if artwork is None:
                    return error(404, "not_found")
                data, ctype = artwork
                return web.Response(
                    body=data,
                    content_type=ctype,
                    headers={"Cache-Control": "no-store"},
                )
            if r.path.startswith("/v1/sendspin/requests/") and r.path.endswith(
                "/reject"
            ):
                return web.json_response(
                    await self.sendspin.reject_request(
                        r.match_info["request_id"], b.get("reason")
                    )
                )
            if r.path.startswith("/v1/sendspin/speakers/") and r.path.endswith(
                "/commands"
            ):
                return web.json_response(
                    await self.sendspin.command(r.match_info["id"], b)
                )
            raise Fault("not_found", 404)
        except (ValueError, KeyError, TypeError, Fault) as exc:
            fault = exc if isinstance(exc, Fault) else Fault("invalid_argument", 422)
            payload: dict = {"error_code": fault.code, "retryable": fault.retryable}
            if fault.recovery:
                payload["recovery"] = fault.recovery
            return web.json_response(payload, status=fault.status)

    async def service(self, r: web.Request) -> web.Response:
        if not self.authorized(r):
            return error(401, "unauthorized")
        p = self.proxy
        if not p:
            return error(409, "adapter_unavailable")
        b: dict = {}
        try:
            if r.method in ("POST", "PUT", "PATCH"):
                data = await r.json()
                require(isinstance(data, dict))
                b = data
            if not self.authorized(r) or not self.session:
                return error(401, "unauthorized")
            p.tick(self.enabled, bool(self.clients))
            resource = r.path.split("/")[2]
            method = r.method
            ident = r.match_info.get("id", "")
            match = r.headers.get("If-Match")
            if match:
                require(
                    len(match) == 38 and match[0] == match[-1] == '"',
                    "route_mismatch",
                    412,
                )
                match = match[1:-1]
            if resource == "requests":
                result = p.book.request(ident)
                if not result and self.devices:
                    result = self.devices.request(ident)
                if not result:
                    raise Fault("not_found", 404)
                return web.json_response(result)
            if resource == "update":
                if not self.updates or not self.updates.updater.source:
                    raise Fault("update_unavailable", 404)
                if method == "GET":
                    return web.json_response(self.updates.public())
                if r.path == "/v1/update/check":
                    require(not b)
                    report = await self.updates.refresh()
                    if not self.authorized(r):
                        return error(401, "unauthorized")
                    return web.json_response(report)
                return web.json_response(self.updates.request(b), status=202)
            if resource == "scans":
                if method == "POST":
                    scope = b.get("scope", "audio")
                    require(scope in ("audio", "devices"))
                    if scope == "devices" and not self.devices:
                        raise Fault("not_found", 404)
                    wanted = set(p.scans.adapters)
                    if "adapter_id" in b:
                        wanted &= {b["adapter_id"]}
                    deadline = self.runtime.clock() + 8
                    if (
                        not p.scans.radios() & wanted
                        and p.off() & wanted
                        and not p.maintenance
                    ):
                        await p.wake(p.off() & wanted)
                        if not self.authorized(r) or not self.session:
                            return error(401, "unauthorized")
                    available = (
                        p.scans.radios() if scope == "devices" else p.scans.available()
                    ) & wanted
                    require(available, "adapter_unavailable", 409)
                    if not available - p.busy():
                        for a in available & p.parting.keys():
                            await p.parted(a)
                        if not self.authorized(r) or not self.session:
                            return error(401, "unauthorized")
                        available = (
                            p.scans.radios()
                            if scope == "devices"
                            else p.scans.available()
                        ) & wanted
                    require(available - p.busy(), "busy", 409)
                    remaining = deadline - self.runtime.clock()
                    bonded: list[tuple[str, str, str, bool]] = []
                    bonded_dev: list[dict] = []
                    if remaining > 0 and p.scans.radios() & available:
                        try:
                            async with asyncio.timeout(min(3, remaining)):
                                if scope == "devices" and self.devices:
                                    bonded_dev = (
                                        await self.devices.backend.bonded_devices()
                                    )
                                else:
                                    bonded = await p.radio.bonded()
                        except Exception:
                            bonded = []
                            bonded_dev = []
                    if not self.authorized(r) or not self.session:
                        return error(401, "unauthorized")
                    available = (
                        p.scans.radios() if scope == "devices" else p.scans.available()
                    ) & wanted
                    require(available, "adapter_unavailable", 409)
                    targets = available - p.busy()
                    scan_id = p.scans.start(targets, scope=scope)
                    if scope == "devices":
                        for item in bonded_dev:
                            if item["adapter_id"] in targets:
                                uuids = list(item.get("uuids", []))
                                with suppress(Fault):
                                    p.scans.observe(
                                        item["adapter_id"],
                                        {
                                            "address": item["address"],
                                            "name": item.get("name", ""),
                                            "sink": SINK in [u.lower() for u in uuids],
                                            "hid": bool(item.get("hid")),
                                            "uuids": uuids,
                                            "battery": bool(
                                                item.get("battery_available")
                                            ),
                                            "paired": True,
                                        },
                                        only=scan_id,
                                    )
                    else:
                        for a, address, name, _ in bonded:
                            if a in targets:
                                with suppress(Fault):
                                    p.scans.observe(
                                        a,
                                        {
                                            "address": address,
                                            "name": name,
                                            "sink": True,
                                            "paired": True,
                                        },
                                        only=scan_id,
                                    )
                    return web.json_response({"scan_id": scan_id}, status=202)
                if method == "GET":
                    return web.json_response(p.scans.result(ident))
                p.scans.cancel(ident)
                return web.Response(status=204)
            if resource == "leases":
                if method == "POST" and r.path.endswith("/handoff"):
                    result = await p.handoff(ident, b, self.session.controller)
                    status = 200 if result.get("termination_confirmed") else 202
                    return web.json_response(result, status=status)
                if method == "POST":
                    await p.parted(b.get("adapter_id"))
                    if not self.authorized(r) or not self.session:
                        return error(401, "unauthorized")
                    return web.json_response(
                        p.acquire(b, self.session.controller), status=201
                    )
                if method == "GET":
                    return web.json_response(p.book.get(ident))
                if method == "PUT":
                    return web.json_response(p.book.renew(ident, b))
                disconnect = r.query.get("disconnect", "false")
                require(disconnect in ("true", "false"))
                lease = p.book.cancel(
                    ident, r.query["device_key"], int(r.query["generation"])
                )
                if disconnect == "true" and lease["status"] == "draining":
                    p.disconnecting.add(ident)
                p.release(lease)
                result = await p.wait_release(ident)
                return web.json_response(
                    result, status=202 if result["status"] == "draining" else 200
                )
            if resource == "pairings":
                if method == "POST":
                    return web.json_response(p.pair(b, match), status=202)
                try:
                    result = p.job(ident)
                except Fault as exc:
                    if exc.code == "not_found" and self.devices:
                        dev_job = self.devices.job(ident)
                        if dev_job is not None:
                            if method == "DELETE" and dev_job["status"] == "pending":
                                dev_job = await self.devices.cancel_job(ident)
                                if not self.authorized(r) or not self.session:
                                    return error(401, "unauthorized")
                            return web.json_response(
                                dev_job,
                                headers=(
                                    {"Cache-Control": "no-store"}
                                    if dev_job is not None and "pin" in dev_job
                                    else None
                                ),
                            )
                    raise
                if method == "DELETE" and result["status"] == "pending":
                    lid = result["lease_id"]
                    lease = p.book.get(lid)
                    if lease["status"] in ("active", "draining"):
                        p.disconnecting.add(lid)
                    p.release(lease)
                    await p.wait_release(lid)
                return web.json_response(p.job(ident))
            if method == "POST":
                return web.json_response(p.command(ident, b), status=202)
            if method == "PATCH":
                return web.json_response(await p.edit(ident, match, b))
            unpair = r.query.get("unpair", "false")
            require(unpair in ("true", "false"))
            return web.json_response(await p.delete(ident, match, unpair == "true"))
        except (ValueError, KeyError, TypeError, Fault) as exc:
            fault = exc if isinstance(exc, Fault) else Fault("invalid_argument", 422)
            payload: dict = {"error_code": fault.code, "retryable": fault.retryable}
            if fault.recovery:
                payload["recovery"] = fault.recovery
            if isinstance(b.get("request_id"), str) and len(b["request_id"]) == 36:
                payload["request_id"] = b["request_id"]
            return web.json_response(payload, status=fault.status)

    def app(self) -> web.Application:
        app = web.Application(client_max_size=65536)
        app.router.add_put("/v1/media-origins", self.handle)
        app.router.add_put("/v1/discovery", self.handle)
        app.router.add_post("/v1/enroll", self.enroll)
        app.router.add_get("/v1/state", self.handle, allow_head=False)
        app.router.add_get("/v1/events", self.handle, allow_head=False)
        app.router.add_delete("/v1/session", self.handle)
        for name in ("scans", "pairings", "leases"):
            app.router.add_post("/v1/" + name, self.service)
            app.router.add_get("/v1/" + name + "/{id}", self.service, allow_head=False)
            app.router.add_delete("/v1/" + name + "/{id}", self.service)
        app.router.add_put("/v1/leases/{id}", self.service)
        app.router.add_post("/v1/leases/{id}/handoff", self.service)
        app.router.add_get("/v1/requests/{id}", self.service, allow_head=False)
        app.router.add_post("/v1/speakers/{id}/commands", self.service)
        app.router.add_delete("/v1/speakers/{id}", self.service)
        app.router.add_patch("/v1/speakers/{id}", self.service)
        app.router.add_get("/v1/update", self.service, allow_head=False)
        app.router.add_post("/v1/update", self.service)
        app.router.add_post("/v1/update/check", self.service)
        app.router.add_get("/v1/ble/config", self.ble_http, allow_head=False)
        app.router.add_put("/v1/ble/config", self.ble_http)
        app.router.add_get("/v1/ble/events", self.ble_http, allow_head=False)
        app.router.add_get("/v1/ble/connections", self.ble_http, allow_head=False)
        app.router.add_post("/v1/ble/active-window", self.ble_http)
        app.router.add_post("/v1/ble/connections", self.ble_http)
        app.router.add_get(
            "/v1/ble/requests/{request_id}", self.ble_http, allow_head=False
        )
        app.router.add_delete("/v1/ble/requests/{request_id}", self.ble_http)
        app.router.add_delete("/v1/ble/connections/{handle}", self.ble_http)
        app.router.add_get(
            "/v1/ble/connections/{handle}/services", self.ble_http, allow_head=False
        )
        for op in ("read", "write", "notify", "pair", "clear-cache"):
            app.router.add_post(f"/v1/ble/connections/{{handle}}/{op}", self.ble_http)
        # Register /v1/devices/events before /v1/devices/{id}.
        app.router.add_get("/v1/devices", self.devices_http, allow_head=False)
        app.router.add_post("/v1/devices", self.devices_http)
        app.router.add_get("/v1/devices/events", self.devices_http, allow_head=False)
        app.router.add_get("/v1/devices/{id}", self.devices_http, allow_head=False)
        app.router.add_delete("/v1/devices/{id}", self.devices_http)
        app.router.add_post("/v1/devices/{id}/connect", self.devices_http)
        app.router.add_post("/v1/devices/{id}/disconnect", self.devices_http)
        app.router.add_put("/v1/devices/{id}/config", self.devices_http)
        app.router.add_post("/v1/devices/{id}/learn", self.devices_http)
        app.router.add_delete("/v1/devices/{id}/learn", self.devices_http)
        app.router.add_post("/v1/devices/{id}/restore-output", self.devices_http)
        app.router.add_post("/v1/audio-input/cancel-missing", self.devices_http)
        app.router.add_post("/v1/audio-input/sessions", self.devices_http)
        app.router.add_get(
            "/v1/audio-input/sessions/{id}/stream",
            self.devices_http,
            allow_head=False,
        )
        app.router.add_delete("/v1/audio-input/sessions/{id}", self.devices_http)
        app.router.add_post("/v1/audio-input/sessions/{id}/mute", self.devices_http)
        app.router.add_get("/v1/sendspin/config", self.sendspin_http, allow_head=False)
        app.router.add_put("/v1/sendspin/config", self.sendspin_http)
        app.router.add_get(
            "/v1/sendspin/discover", self.sendspin_http, allow_head=False
        )
        app.router.add_post("/v1/sendspin/probe", self.sendspin_http)
        app.router.add_get("/v1/sendspin/state", self.sendspin_http, allow_head=False)
        app.router.add_get("/v1/sendspin/events", self.sendspin_http, allow_head=False)
        app.router.add_post(
            "/v1/sendspin/requests/{request_id}/reject", self.sendspin_http
        )
        app.router.add_post("/v1/sendspin/speakers/{id}/pairing", self.sendspin_http)
        app.router.add_get(
            "/v1/sendspin/speakers/{id}/artwork",
            self.sendspin_http,
            allow_head=False,
        )
        app.router.add_post("/v1/sendspin/speakers/{id}/commands", self.sendspin_http)
        app.on_startup.append(self.start)
        app.on_shutdown.append(self.shutdown)
        return app


def error(status: int, code: str) -> web.Response:
    return web.json_response({"error_code": code, "retryable": False}, status=status)
