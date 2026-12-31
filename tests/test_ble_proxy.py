"""Tests for BleProxy API v1, bounded queues, slots, pairing, coexistence, and privacy."""

import asyncio
import base64
import hashlib
import json
import sqlite3
import ssl
import subprocess
from pathlib import Path
from uuid import uuid4

from aiohttp import ClientSession, Fingerprint, WSMsgType
from aiohttp.test_utils import TestServer

from bluadio.api import Control
from bluadio.runtime import Database, Runtime

V1 = json.loads(Path(__file__).with_name("fixtures").joinpath("v1.json").read_text())


class FakeBleBackend:
    def __init__(self):
        self.adapter_list = [
            {
                "adapter_id": "bt-adapter1",
                "name": "hci0",
                "transport": "onboard",
                "available": True,
                "le_supported": True,
                "supported_scan_modes": ["active"],
                "error_code": None,
            }
        ]
        self.open_calls = 0
        self.scan_starts = []
        self.scan_stops = []
        self.observers = {}
        self.connect_calls = []
        self.disconnect_calls = []
        self.writes = []
        self.reads = []
        self.notify_starts = []
        self.notify_stops = []
        self.notify_cbs = {}
        self.pair_calls = []
        self.unpair_calls = []
        self.paired_devices = set()
        self.dual_mode_devices = set()
        self.connect_gate = asyncio.Event()
        self.connect_gate.set()
        self.write_timeout = False
        self.mtu = 23
        self.on_disc = {}
        self.on_sc = {}

    async def adapters(self):
        self.open_calls += 1
        return list(self.adapter_list)

    def supported_scan_modes(self, adapter_id):
        return ["active"]

    async def start_scan(self, adapter_id, mode, observe):
        self.scan_starts.append((adapter_id, mode))
        self.observers[adapter_id] = observe

    async def stop_scan(self, adapter_id):
        self.scan_stops.append(adapter_id)
        self.observers.pop(adapter_id, None)

    async def is_dual_mode(self, adapter_id, address):
        return address.upper() in self.dual_mode_devices

    async def is_paired(self, adapter_id, address):
        return (adapter_id, address.upper()) in self.paired_devices

    async def connect(
        self,
        adapter_id,
        address,
        address_type,
        timeout_s,
        pair,
        on_disconnect,
        on_services_changed,
        valid=None,
    ):
        self.connect_calls.append((adapter_id, address.upper(), address_type, pair))
        await self.connect_gate.wait()
        self.on_disc[(adapter_id, address.upper())] = on_disconnect
        self.on_sc[(adapter_id, address.upper())] = on_services_changed
        if pair:
            self.paired_devices.add((adapter_id, address.upper()))
        return {
            "mtu": self.mtu,
            "paired": (adapter_id, address.upper()) in self.paired_devices,
            "services_resolved": True,
        }

    async def disconnect(self, adapter_id, address):
        self.disconnect_calls.append((adapter_id, address.upper()))
        return True

    async def services(self, adapter_id, address, refresh=False):
        return V1["ble_proxy"]["http"]["GET /v1/ble/connections/{handle}/services"][
            "response"
        ]["services"]

    async def read(
        self,
        adapter_id,
        address,
        *,
        characteristic_handle=None,
        descriptor_handle=None,
    ):
        self.reads.append((characteristic_handle, descriptor_handle))
        return b"\x64"

    async def write(
        self,
        adapter_id,
        address,
        value,
        response,
        *,
        characteristic_handle=None,
        descriptor_handle=None,
    ):
        self.writes.append(
            (bytes(value), response, characteristic_handle, descriptor_handle)
        )
        if hasattr(self, "write_gate"):
            await self.write_gate.wait()
        if self.write_timeout:
            raise TimeoutError

    async def start_notify(self, adapter_id, address, characteristic_handle, callback):
        self.notify_starts.append(characteristic_handle)
        self.notify_cbs[characteristic_handle] = callback

    async def stop_notify(self, adapter_id, address, characteristic_handle):
        self.notify_stops.append(characteristic_handle)
        self.notify_cbs.pop(characteristic_handle, None)

    async def pair(self, adapter_id, address, valid):
        self.pair_calls.append((adapter_id, address.upper()))
        if not valid():
            return False
        self.paired_devices.add((adapter_id, address.upper()))
        return True

    async def unpair(self, adapter_id, address):
        self.unpair_calls.append((adapter_id, address.upper()))
        self.paired_devices.discard((adapter_id, address.upper()))

    async def clear_cache(self, adapter_id, address):
        return await self.services(adapter_id, address, refresh=True)

    async def close(self):
        self.observers.clear()


class FakeAudioRadio:
    def __init__(self):
        self.disconnected = []
        self.plays = []

    async def adapters(self):
        return [
            {
                "adapter_id": "bt-adapter1",
                "name": "hci0",
                "transport": "onboard",
                "available": True,
                "capacity": 1,
                "active_speaker_ids": [],
                "error_code": None,
            }
        ]

    async def power(self, a):
        pass

    async def bonded(self):
        return []

    def linked(self, a, addr):
        return True

    async def scan(self, a, obs):
        await asyncio.Event().wait()

    async def pair(self, a, addr, valid):
        return True

    async def connect(self, a, addr, valid):
        pass

    async def disconnect(self, a, addr):
        self.disconnected.append((a, addr))
        return True

    async def remove(self, a, addr):
        pass

    async def command(self, sid, a, addr, cmd, args, valid, report):
        if cmd == "play_url":
            self.plays.append(sid)
            return {"playback": "playing"}
        return {}

    def progress(self, sid):
        return {}

    async def stop(self, sid):
        pass

    async def close(self):
        pass


def _make_ssl(tmp_path: Path):
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-keyout",
            key,
            "-out",
            cert,
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
        ],
        check=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    pin = Fingerprint(
        hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).digest()
    )
    return ctx, pin


def test_db_migration_v5_to_v6_defaults_off(tmp_path):
    path = tmp_path / "legacy.sqlite"
    db = sqlite3.connect(path)
    with db:
        db.execute(
            "CREATE TABLE identity (id INTEGER PRIMARY KEY CHECK(id=1), bridge_id TEXT UNIQUE NOT NULL, fingerprint TEXT, enabled INTEGER NOT NULL DEFAULT 1, owner_hash TEXT)"
        )
        db.execute("INSERT INTO identity VALUES(1, ?, NULL, 1, NULL)", (str(uuid4()),))
        db.execute(
            "CREATE TABLE session(id INTEGER PRIMARY KEY CHECK(id=1),controller TEXT NOT NULL,secret BLOB NOT NULL,token_hash TEXT NOT NULL,origins TEXT NOT NULL,updates INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE routes(sid TEXT PRIMARY KEY, device TEXT UNIQUE NOT NULL, body TEXT NOT NULL, address TEXT NOT NULL, owned INTEGER NOT NULL)"
        )
        db.execute(
            "CREATE TABLE removed(route TEXT PRIMARY KEY,sid TEXT NOT NULL,result TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE generations(device TEXT PRIMARY KEY, high INTEGER NOT NULL)"
        )
        db.execute(
            "CREATE TABLE operations(lid TEXT PRIMARY KEY, address TEXT NOT NULL, sequence INTEGER NOT NULL, rid TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE leases(id TEXT PRIMARY KEY, status TEXT NOT NULL,body TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE requests(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL, job TEXT UNIQUE)"
        )
        db.execute(
            "CREATE TABLE radio_pending(lid TEXT PRIMARY KEY, boot TEXT NOT NULL)"
        )
        db.execute("PRAGMA user_version=5")
    db.close()
    path.chmod(0o600)
    migrated = Database(path)
    try:
        enabled, cfg = migrated.ble_config()
        assert enabled is False
        assert cfg == {}
        assert migrated.db.execute("PRAGMA user_version").fetchone()[0] == 6
    finally:
        migrated.db.close()


async def test_ble_proxy_full_lifecycle(tmp_path, capsys):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "ble.sqlite")
    ble_backend = FakeBleBackend()
    radio = FakeAudioRadio()
    now = [100.0]
    service = Control(Runtime(db, lambda: now[0], radio, radio, ble=ble_backend))
    service.ble.disconnect_grace_s = 0.2
    server = TestServer(service.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            # Unauthorized access is refused.
            assert (
                await client.get(server.make_url("/v1/ble/config"), ssl=pin)
            ).status == 401

            enroll_body = {
                "code": service.issue(),
                "controller_id": str(uuid4()),
                "device_key_secret": base64.b64encode(bytes(32)).decode(),
                "media_origins": ["https://ha.example"],
            }
            enrolled = await (
                await client.post(
                    server.make_url("/v1/enroll"), json=enroll_body, ssl=pin
                )
            ).json()
            token = enrolled["token"]
            headers = {"Authorization": "Bearer " + token}

            # Default OFF: capability announced, no BLE backend calls made.
            state = await (
                await client.get(server.make_url("/v1/state"), headers=headers, ssl=pin)
            ).json()
            assert "ble_proxy" in state["capabilities"]
            assert state["ble_proxy"]["enabled"] is False
            assert ble_backend.open_calls == 0

            # Passive scan mode rejected (backend supports only active).
            r = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={
                    "enabled": True,
                    "adapters": {
                        "bt-adapter1": {
                            "role": "dual",
                            "scan_mode": "passive",
                            "connect_enabled": True,
                            "max_slots": 1,
                            "approved_devices": [],
                        }
                    },
                },
            )
            assert r.status == 422
            assert (await r.json())["error_code"] == "unsupported_scan_mode"

            # Unverified extra slots > 1 rejected.
            r = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={
                    "enabled": True,
                    "adapters": {
                        "bt-adapter1": {
                            "role": "dual",
                            "scan_mode": "active",
                            "connect_enabled": True,
                            "max_slots": 2,
                            "approved_devices": [],
                        }
                    },
                },
            )
            assert r.status == 422

            # Enable dual mode with one approved device.
            approved_addr = "11:22:33:44:55:66"
            r = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={
                    "enabled": True,
                    "adapters": {
                        "bt-adapter1": {
                            "role": "dual",
                            "scan_mode": "active",
                            "connect_enabled": True,
                            "max_slots": 1,
                            "approved_devices": [
                                {"address": approved_addr, "address_type": "public"}
                            ],
                        }
                    },
                },
            )
            assert r.status == 200
            cfg_resp = await r.json()
            assert cfg_resp["enabled"] is True
            assert approved_addr not in json.dumps(cfg_resp)
            assert cfg_resp["adapters"]["bt-adapter1"]["approved_suffixes"] == ["55:66"]

            # Unapproved connect & address-changed connect both rejected (0 unauthorized connects).
            r = await client.post(
                server.make_url("/v1/ble/connections"),
                headers=headers,
                ssl=pin,
                json={
                    "request_id": str(uuid4()),
                    "adapter_id": "bt-adapter1",
                    "address": "99:88:77:66:55:44",
                    "address_type": "public",
                },
            )
            assert r.status == 403
            assert (await r.json())["error_code"] == "not_approved"
            assert not ble_backend.connect_calls

            # Dual-mode device refused.
            ble_backend.dual_mode_devices.add("AA:BB:CC:DD:EE:FF")
            r = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={
                    "enabled": True,
                    "adapters": {
                        "bt-adapter1": {
                            "role": "dual",
                            "scan_mode": "active",
                            "connect_enabled": True,
                            "max_slots": 1,
                            "approved_devices": [
                                {"address": approved_addr, "address_type": "public"},
                                {
                                    "address": "AA:BB:CC:DD:EE:FF",
                                    "address_type": "public",
                                },
                            ],
                        }
                    },
                },
            )
            assert r.status == 200
            r = await client.post(
                server.make_url("/v1/ble/connections"),
                headers=headers,
                ssl=pin,
                json={
                    "request_id": str(uuid4()),
                    "adapter_id": "bt-adapter1",
                    "address": "AA:BB:CC:DD:EE:FF",
                    "address_type": "public",
                },
            )
            assert r.status == 409
            assert (await r.json())["error_code"] == "dual_mode_unsupported"
            assert not ble_backend.connect_calls

            # Connect on separate WS and test bounded ad queue vs audio WS.
            async with (
                client.ws_connect(
                    server.make_url("/v1/events"), headers=headers, ssl=pin
                ) as audio_ws,
                client.ws_connect(
                    server.make_url("/v1/ble/events"), headers=headers, ssl=pin
                ) as ble_ws,
            ):
                await audio_ws.receive_json()
                snap = await ble_ws.receive_json()
                assert snap["type"] == "ble.snapshot"

                # Flood 400 ads without draining ble_ws -> drops counted, audio WS unaffected.
                obs = ble_backend.observers["bt-adapter1"]
                for i in range(400):
                    obs(
                        {
                            "observed_at": now[0],
                            "address": "22:33:44:55:66:77",
                            "address_type": "public",
                            "rssi": -60,
                            "name": "Flood",
                            "service_uuids": [],
                            "service_data": {},
                            "manufacturer_data": {76: f"{i:04x}"},
                            "raw": None,
                        }
                    )
                assert service.ble.dropped["bt-adapter1"] > 0
                service.emit("adapter.updated", {"adapter_id": "bt-adapter1"})
                audio_evt = await asyncio.wait_for(audio_ws.receive_json(), 2)
                assert audio_evt["type"] == "adapter.updated"

                # Concurrent connect attempts: atomic slot limit = 1.
                ble_backend.connect_gate.clear()
                c1 = asyncio.create_task(
                    client.post(
                        server.make_url("/v1/ble/connections"),
                        headers=headers,
                        ssl=pin,
                        json={
                            "request_id": str(uuid4()),
                            "adapter_id": "bt-adapter1",
                            "address": approved_addr,
                            "address_type": "public",
                        },
                    )
                )
                await asyncio.sleep(0.05)
                r2 = await client.post(
                    server.make_url("/v1/ble/connections"),
                    headers=headers,
                    ssl=pin,
                    json={
                        "request_id": str(uuid4()),
                        "adapter_id": "bt-adapter1",
                        "address": approved_addr,
                        "address_type": "public",
                    },
                )
                assert r2.status == 409
                assert (await r2.json())["error_code"] == "slots_exhausted"
                ble_backend.connect_gate.set()
                r1 = await c1
                assert r1.status == 201
                conn = await r1.json()
                handle = conn["connection_handle"]
                gen = conn["session_generation"]

                # Services, read, write idempotency & conflict, MTU limit, notify.
                r = await client.get(
                    server.make_url(
                        f"/v1/ble/connections/{handle}/services?generation={gen}"
                    ),
                    headers=headers,
                    ssl=pin,
                )
                assert r.status == 200

                w_req = str(uuid4())
                w_body = {
                    "request_id": w_req,
                    "generation": gen,
                    "characteristic_handle": 18,
                    "value": "0102",
                    "response": True,
                }
                assert (
                    await client.post(
                        server.make_url(f"/v1/ble/connections/{handle}/write"),
                        headers=headers,
                        ssl=pin,
                        json=w_body,
                    )
                ).status == 200
                # Replay same request_id returns cached result with 0 duplicate writes.
                assert (
                    await client.post(
                        server.make_url(f"/v1/ble/connections/{handle}/write"),
                        headers=headers,
                        ssl=pin,
                        json=w_body,
                    )
                ).status == 200
                assert len(ble_backend.writes) == 1
                # Same request_id with same-length different payload raises conflict.
                w_conflict = dict(w_body, value="0304")
                assert (
                    await client.post(
                        server.make_url(f"/v1/ble/connections/{handle}/write"),
                        headers=headers,
                        ssl=pin,
                        json=w_conflict,
                    )
                ).status == 409

                # Write-without-response exceeding MTU(23)-3=20 bytes rejected.
                assert (
                    await client.post(
                        server.make_url(f"/v1/ble/connections/{handle}/write"),
                        headers=headers,
                        ssl=pin,
                        json={
                            "request_id": str(uuid4()),
                            "generation": gen,
                            "characteristic_handle": 18,
                            "value": "aa" * 21,
                            "response": False,
                        },
                    )
                ).status == 422

                # Write timeout -> outcome_unknown, 0 retries.
                ble_backend.write_timeout = True
                t_req = str(uuid4())
                t_body = {
                    "request_id": t_req,
                    "generation": gen,
                    "characteristic_handle": 18,
                    "value": "ff",
                    "response": True,
                }
                rt = await client.post(
                    server.make_url(f"/v1/ble/connections/{handle}/write"),
                    headers=headers,
                    ssl=pin,
                    json=t_body,
                )
                assert rt.status == 409
                assert (await rt.json())["error_code"] == "outcome_unknown"
                before = len(ble_backend.writes)
                rt2 = await client.post(
                    server.make_url(f"/v1/ble/connections/{handle}/write"),
                    headers=headers,
                    ssl=pin,
                    json=t_body,
                )
                assert rt2.status == 409
                assert len(ble_backend.writes) == before

                # Pre-existing OS bond cannot be unpaired by BLE proxy.
                ble_backend.paired_devices.add(("bt-adapter1", approved_addr))
                ru = await client.post(
                    server.make_url(f"/v1/ble/connections/{handle}/pair"),
                    headers=headers,
                    ssl=pin,
                    json={
                        "request_id": str(uuid4()),
                        "generation": gen,
                        "action": "unpair",
                    },
                )
                assert ru.status == 409
                assert (await ru.json())["error_code"] == "bond_not_owned"
                assert ("bt-adapter1", approved_addr) in ble_backend.paired_devices

                # Privacy check: no raw MAC, raw ad, or token in state/config/logs.
                state_after = await (
                    await client.get(
                        server.make_url("/v1/state"), headers=headers, ssl=pin
                    )
                ).json()
                dumped = json.dumps(state_after) + capsys.readouterr().out
                assert approved_addr not in dumped
                assert "22:33:44:55:66:77" not in dumped
                assert token not in dumped

                # Stale generation rejected.
                assert (
                    await client.post(
                        server.make_url(f"/v1/ble/connections/{handle}/read"),
                        headers=headers,
                        ssl=pin,
                        json={
                            "request_id": str(uuid4()),
                            "generation": gen + 99,
                            "characteristic_handle": 18,
                        },
                    )
                ).status == 409

                # Disconnect releases slot.
                assert (
                    await client.delete(
                        server.make_url(
                            f"/v1/ble/connections/{handle}?generation={gen}"
                        ),
                        headers=headers,
                        ssl=pin,
                    )
                ).status == 200
                assert not service.ble.slots

            # Disconnect grace expires -> scans stopped and refresh does not restart.
            await asyncio.sleep(0.35)
            assert service.ble.grace_expired is True
            assert not service.ble.scanning
            await service.ble.refresh_adapters()
            assert not service.ble.scanning

            # Runtime disable preserves audio and cleans up BLE.
            r = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={"enabled": False, "adapters": {}},
            )
            assert r.status == 200
            assert not radio.disconnected

            # Token revocation closes BLE WS immediately.
            async with client.ws_connect(
                server.make_url("/v1/ble/events"), headers=headers, ssl=pin
            ) as ble_ws2:
                await ble_ws2.receive_json()
                revoke_task = asyncio.create_task(service.revoke())
                msg = await ble_ws2.receive(timeout=2)
                assert msg.type == WSMsgType.CLOSE
                await revoke_task
    finally:
        await server.close()
        db.db.close()


async def test_ble_cancel_dongle_maintenance_and_playback_coexistence(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "coex.sqlite")
    ble_backend = FakeBleBackend()
    radio = FakeAudioRadio()
    now = [100.0]
    service = Control(Runtime(db, lambda: now[0], radio, radio, ble=ble_backend))
    approved_addr = "11:22:33:44:55:66"
    server = TestServer(service.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            controller = str(uuid4())
            enrolled = await (
                await client.post(
                    server.make_url("/v1/enroll"),
                    ssl=pin,
                    json={
                        "code": service.issue(),
                        "controller_id": controller,
                        "device_key_secret": base64.b64encode(bytes(32)).decode(),
                        "media_origins": ["https://ha.example"],
                    },
                )
            ).json()
            headers = {"Authorization": "Bearer " + enrolled["token"]}

            # Enable dual mode.
            r = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={
                    "enabled": True,
                    "adapters": {
                        "bt-adapter1": {
                            "role": "dual",
                            "scan_mode": "active",
                            "connect_enabled": True,
                            "max_slots": 1,
                            "approved_devices": [
                                {"address": approved_addr, "address_type": "public"}
                            ],
                        }
                    },
                },
            )
            assert r.status == 200
            assert "bt-adapter1" in service.ble.scanning

            # Cancel mid-connect releases slot cleanly.
            ble_backend.connect_gate.clear()
            conn_task = asyncio.create_task(
                service.ble.connect(
                    {
                        "request_id": str(uuid4()),
                        "adapter_id": "bt-adapter1",
                        "address": approved_addr,
                        "address_type": "public",
                    }
                )
            )
            await asyncio.sleep(0.05)
            conn_task.cancel()
            try:
                await conn_task
            except asyncio.CancelledError:
                pass
            ble_backend.connect_gate.set()
            assert not service.ble.slots
            assert ("bt-adapter1", approved_addr) in ble_backend.disconnect_calls

            # Active playback lease survives runtime BLE ON -> OFF without disconnecting speaker.
            sid = str(uuid4())
            route_id = str(uuid4())
            dev_key = "ab" * 32
            with db.db:
                db.db.execute(
                    "INSERT INTO routes VALUES(?,?,?,?,1)",
                    (
                        sid,
                        dev_key,
                        json.dumps(
                            {
                                "speaker_id": sid,
                                "device_key": dev_key,
                                "adapter_id": "bt-adapter1",
                                "route_id": route_id,
                                "bond_state": "paired",
                                "name_revision": 1,
                                "device_name": "Speaker",
                                "display_name": None,
                                "name": "Speaker",
                                "connection": "connected",
                                "keep_connected": False,
                                "playback": "playing",
                                "volume": 0.5,
                                "muted": False,
                                "error_code": None,
                                "lease_id": None,
                                "generation": None,
                                "command_seq": None,
                            }
                        ),
                        "AA:BB:CC:DD:EE:FF",
                    ),
                )
            await service.proxy.refresh()
            lease = service.proxy.acquire(
                {
                    "request_id": str(uuid4()),
                    "lease_id": str(uuid4()),
                    "speaker_id": sid,
                    "device_key": dev_key,
                    "generation": 1,
                    "adapter_id": "bt-adapter1",
                    "controller_id": controller,
                    "bridge_id": db.identity(),
                    "purpose": "playback",
                    "route_id": route_id,
                },
                controller,
            )
            assert lease["status"] == "active"
            # Runtime disable BLE: audio lease stays active and speaker stays connected.
            r = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={"enabled": False, "adapters": {}},
            )
            assert r.status == 200
            assert service.proxy.book.get(lease["lease_id"])["status"] == "active"
            assert not radio.disconnected

            # Re-enable, then test maintenance pause and dongle removal cleanup.
            await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={
                    "enabled": True,
                    "adapters": {
                        "bt-adapter1": {
                            "role": "dual",
                            "scan_mode": "active",
                            "connect_enabled": True,
                            "max_slots": 1,
                            "approved_devices": [
                                {"address": approved_addr, "address_type": "public"}
                            ],
                        }
                    },
                },
            )
            assert "bt-adapter1" in service.ble.scanning
            service.proxy.maintenance = True
            await service.ble.pause_for_maintenance()
            assert not service.ble.scanning
            assert not service.ble.connections
            assert not service.ble.slots

            service.proxy.maintenance = False
            await service.ble.refresh_adapters()
            assert "bt-adapter1" in service.ble.scanning
            # Dongle removed.
            ble_backend.adapter_list = []
            await service.ble.refresh_adapters()
            assert not service.ble.scanning
            assert (
                service.ble.adapter_errors.get("bt-adapter1") == "adapter_unavailable"
            )

            # Dual-mode idle disconnect protection when BLE shares the device.
            service.ble.connections["h-shared"] = {
                "handle": "h-shared",
                "generation": service.ble.generation,
                "adapter_id": "bt-adapter1",
                "address": "AA:BB:CC:DD:EE:FF",
                "address_type": "public",
                "connected": True,
                "connect_started": True,
                "mtu": 23,
                "paired": True,
                "services_resolved": True,
                "services_changed": False,
                "notifying": set(),
            }
            assert service.proxy.unwanted("bt-adapter1", "AA:BB:CC:DD:EE:FF") is False
            service.ble.connections.clear()
    finally:
        await server.close()
        db.db.close()


async def _setup_ble_service(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / f"{uuid4()}.sqlite")
    ble_backend = FakeBleBackend()
    radio = FakeAudioRadio()
    now = [100.0]
    service = Control(Runtime(db, lambda: now[0], radio, radio, ble=ble_backend))
    service.ble.disconnect_grace_s = 0.2
    server = TestServer(service.app())
    await server.start_server(ssl=ctx)
    client = ClientSession()
    controller = str(uuid4())
    enrolled = await (
        await client.post(
            server.make_url("/v1/enroll"),
            ssl=pin,
            json={
                "code": service.issue(),
                "controller_id": controller,
                "device_key_secret": base64.b64encode(bytes(32)).decode(),
                "media_origins": ["https://ha.example"],
            },
        )
    ).json()
    headers = {"Authorization": "Bearer " + enrolled["token"]}
    return db, ble_backend, service, server, client, pin, headers


async def test_r01_concurrent_identical_write_single_execution(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={
                "enabled": True,
                "adapters": {
                    "bt-adapter1": {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [
                            {"address": approved, "address_type": "public"}
                        ],
                    }
                },
            },
        )
        conn = await (
            await client.post(
                server.make_url("/v1/ble/connections"),
                headers=headers,
                ssl=pin,
                json={
                    "request_id": str(uuid4()),
                    "adapter_id": "bt-adapter1",
                    "address": approved,
                    "address_type": "public",
                },
            )
        ).json()
        handle = conn["connection_handle"]
        gen = conn["session_generation"]

        ble_backend.write_gate = asyncio.Event()
        rid = str(uuid4())
        body = {
            "request_id": rid,
            "generation": gen,
            "characteristic_handle": 18,
            "value": "0102",
            "response": True,
        }
        conflict = dict(body, value="0304")
        t1 = asyncio.create_task(
            client.post(
                server.make_url(f"/v1/ble/connections/{handle}/write"),
                headers=headers,
                ssl=pin,
                json=body,
            )
        )
        t2 = asyncio.create_task(
            client.post(
                server.make_url(f"/v1/ble/connections/{handle}/write"),
                headers=headers,
                ssl=pin,
                json=body,
            )
        )
        await asyncio.sleep(0.05)
        r_conflict = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/write"),
            headers=headers,
            ssl=pin,
            json=conflict,
        )
        ble_backend.write_gate.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1.status == 200 and r2.status == 200
        assert await r1.json() == {"written": True}
        assert await r2.json() == {"written": True}
        assert r_conflict.status == 409
        assert (await r_conflict.json())["error_code"] == "request_conflict"
        assert len(ble_backend.writes) == 1
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r02_external_connection_busy_does_not_disconnect(tmp_path):
    from bluadio.ledger import Fault

    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={
                "enabled": True,
                "adapters": {
                    "bt-adapter1": {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [
                            {"address": approved, "address_type": "public"}
                        ],
                    }
                },
            },
        )

        async def busy_connect(*args, **kwargs):
            raise Fault("busy", 409)

        ble_backend.connect = busy_connect
        r = await client.post(
            server.make_url("/v1/ble/connections"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "adapter_id": "bt-adapter1",
                "address": approved,
                "address_type": "public",
            },
        )
        assert r.status == 409
        assert (await r.json())["error_code"] == "busy"
        assert not service.ble.slots
        assert not ble_backend.disconnect_calls
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r05_startup_without_ha_expires_scan_grace(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db_path = tmp_path / "restart.sqlite"
    approved = "11:22:33:44:55:66"
    db1 = Database(db_path)
    db1.save_ble_config(
        True,
        {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    )
    db1.db.close()

    db = Database(db_path)
    ble_backend = FakeBleBackend()
    radio = FakeAudioRadio()
    service = Control(Runtime(db, lambda: 100.0, radio, radio, ble=ble_backend))
    service.ble.disconnect_grace_s = 0.15
    server = TestServer(service.app())
    await server.start_server(ssl=ctx)
    client = ClientSession()
    try:
        enrolled = await (
            await client.post(
                server.make_url("/v1/enroll"),
                ssl=pin,
                json={
                    "code": service.issue(),
                    "controller_id": str(uuid4()),
                    "device_key_secret": base64.b64encode(bytes(32)).decode(),
                    "media_origins": ["https://ha.example"],
                },
            )
        ).json()
        headers = {"Authorization": "Bearer " + enrolled["token"]}

        await service.ble.refresh_adapters()
        assert "bt-adapter1" in service.ble.scanning
        await asyncio.sleep(0.3)
        assert service.ble.grace_expired is True
        assert not service.ble.scanning
        await service.ble.refresh_adapters()
        assert not service.ble.scanning

        # Once HA connects to /v1/ble/events, scanning resumes cleanly.
        async with client.ws_connect(
            server.make_url("/v1/ble/events"), headers=headers, ssl=pin
        ) as ws:
            snap = await ws.receive_json()
            assert snap["type"] == "ble.snapshot"
            assert "bt-adapter1" in service.ble.scanning
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r06_uncertain_disconnect_quarantines_slot(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={
                "enabled": True,
                "adapters": {
                    "bt-adapter1": {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [
                            {"address": approved, "address_type": "public"}
                        ],
                    }
                },
            },
        )
        conn = await (
            await client.post(
                server.make_url("/v1/ble/connections"),
                headers=headers,
                ssl=pin,
                json={
                    "request_id": str(uuid4()),
                    "adapter_id": "bt-adapter1",
                    "address": approved,
                    "address_type": "public",
                },
            )
        ).json()
        handle = conn["connection_handle"]
        gen = conn["session_generation"]

        disc_ok = [False]

        async def flaky_disconnect(aid, addr):
            return disc_ok[0]

        ble_backend.disconnect = flaky_disconnect
        r_del = await client.delete(
            server.make_url(f"/v1/ble/connections/{handle}?generation={gen}"),
            headers=headers,
            ssl=pin,
        )
        assert r_del.status == 200
        assert (await r_del.json())["disconnected"] is False
        assert service.ble.state()["adapters"][0]["slots_free"] == 0

        # Slot remains quarantined; new connect refused.
        r_new = await client.post(
            server.make_url("/v1/ble/connections"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "adapter_id": "bt-adapter1",
                "address": approved,
                "address_type": "public",
            },
        )
        assert r_new.status == 409
        assert (await r_new.json())["error_code"] == "slots_exhausted"

        # Even cleanup_all must preserve quarantined slot.
        await service.ble.cleanup_all(close_sockets=False)
        assert service.ble.state()["adapters"][0]["slots_free"] == 0

        # Once backend confirms disconnect, refresh releases slot.
        disc_ok[0] = True
        await service.ble.refresh_adapters()
        assert service.ble.state()["adapters"][0]["slots_free"] == 1
        r_ok = await client.post(
            server.make_url("/v1/ble/connections"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "adapter_id": "bt-adapter1",
                "address": approved,
                "address_type": "public",
            },
        )
        assert r_ok.status == 201
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r07_services_changed_blocks_stale_gatt_ops(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={
                "enabled": True,
                "adapters": {
                    "bt-adapter1": {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [
                            {"address": approved, "address_type": "public"}
                        ],
                    }
                },
            },
        )
        conn = await (
            await client.post(
                server.make_url("/v1/ble/connections"),
                headers=headers,
                ssl=pin,
                json={
                    "request_id": str(uuid4()),
                    "adapter_id": "bt-adapter1",
                    "address": approved,
                    "address_type": "public",
                },
            )
        ).json()
        handle = conn["connection_handle"]
        gen = conn["session_generation"]

        ble_backend.on_sc[("bt-adapter1", approved)]()
        r_read = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/read"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "generation": gen,
                "characteristic_handle": 18,
            },
        )
        r_write = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/write"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "generation": gen,
                "characteristic_handle": 18,
                "value": "01",
                "response": True,
            },
        )
        r_notify = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/notify"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "generation": gen,
                "characteristic_handle": 18,
                "enabled": True,
            },
        )
        assert r_read.status == 409
        assert r_write.status == 409
        assert r_notify.status == 409
        assert not ble_backend.reads
        assert not ble_backend.writes
        assert not ble_backend.notify_starts

        # Refreshing services clears services_changed and allows operations again.
        r_svc = await client.get(
            server.make_url(f"/v1/ble/connections/{handle}/services?generation={gen}"),
            headers=headers,
            ssl=pin,
        )
        assert r_svc.status == 200
        r_read2 = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/read"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "generation": gen,
                "characteristic_handle": 18,
            },
        )
        assert r_read2.status == 200
    finally:
        await client.close()
        await server.close()
        db.db.close()
