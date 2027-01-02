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

import pytest
from aiohttp import ClientSession, Fingerprint, WSMsgType
from aiohttp.test_utils import TestServer

from bluadio.api import Control
from bluadio.ledger import Fault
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
        self.is_connected_calls = []
        self.connected_state = False
        self.is_discovering_calls = []
        self.discovering_state = False
        self.session_id = 1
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

    def scan_session(self):
        return self.session_id

    async def start_scan(self, adapter_id, mode, observe):
        self.scan_starts.append((adapter_id, mode))
        self.observers[adapter_id] = observe

    async def stop_scan(self, adapter_id):
        self.scan_stops.append(adapter_id)
        self.observers.pop(adapter_id, None)
        return True

    async def is_discovering(self, adapter_id):
        self.is_discovering_calls.append(adapter_id)
        return self.discovering_state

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
        await self.connect_gate.wait()
        if valid is not None and not valid():
            from bluadio.ledger import Fault

            raise Fault("stale_handle", 409)
        self.connect_calls.append((adapter_id, address.upper(), address_type, pair))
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

    async def is_connected(self, adapter_id, address):
        self.is_connected_calls.append((adapter_id, address.upper()))
        return self.connected_state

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

    async def unpair(self, adapter_id, address, valid=None):
        if valid is not None and not valid():
            raise Fault("stale_handle", 409)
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
        assert migrated.db.execute("PRAGMA user_version").fetchone()[0] == 8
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

            # Reject slots outside the configurable range.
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
                            "max_slots": 9,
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
            # P1-03: cancelled in-flight Connect stays quarantined until settle expires.
            assert service.ble.quarantined
            assert service.ble.slots
            assert ("bt-adapter1", approved_addr) in ble_backend.disconnect_calls
            now[0] += 40.0
            await service.ble.refresh_adapters()
            assert not service.ble.quarantined
            assert not service.ble.slots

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

        # P1-05: right after re-enroll without WS/config, scan stays paused.
        await service.ble.refresh_adapters()
        assert "bt-adapter1" not in service.ble.scanning

        # First WS connection confirms intent and starts scanning; disconnecting
        # without reconnecting past grace stops scanning and refresh does not restart.
        async with client.ws_connect(
            server.make_url("/v1/ble/events"), headers=headers, ssl=pin
        ) as ws:
            snap = await ws.receive_json()
            assert snap["type"] == "ble.snapshot"
            assert "bt-adapter1" in service.ble.scanning

        await asyncio.sleep(0.3)
        assert service.ble.grace_expired is True
        assert not service.ble.scanning
        await service.ble.refresh_adapters()
        assert not service.ble.scanning

        # Once HA connects to /v1/ble/events again, scanning resumes cleanly.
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

        # Slot stays quarantined while read-only state is True or unknown (None).
        ble_backend.connected_state = True
        await service.ble.refresh_adapters()
        assert service.ble.state()["adapters"][0]["slots_free"] == 0
        ble_backend.connected_state = None
        await service.ble.refresh_adapters()
        assert service.ble.state()["adapters"][0]["slots_free"] == 0

        # Once backend confirms disconnected via read-only status, refresh releases slot.
        ble_backend.connected_state = False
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


async def test_r09_grace_expiry_completes_async_stop_scan_and_disconnect(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    service.ble.disconnect_grace_s = 0.1
    try:
        r_cfg = await client.put(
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
        assert r_cfg.status == 200
        assert "bt-adapter1" in service.ble.scanning

        r_conn = await client.post(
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
        assert r_conn.status == 201

        stop_scan_done = []
        disconnect_done = []

        async def async_stop_scan(aid):
            await asyncio.sleep(0.03)
            stop_scan_done.append(aid)
            ble_backend.observers.pop(aid, None)

        async def async_disconnect(aid, addr):
            await asyncio.sleep(0.03)
            disconnect_done.append((aid, addr.upper()))
            return True

        ble_backend.stop_scan = async_stop_scan
        ble_backend.disconnect = async_disconnect

        async with client.ws_connect(
            server.make_url("/v1/ble/events"), headers=headers, ssl=pin
        ) as ws:
            snap = await ws.receive_json()
            assert snap["type"] == "ble.snapshot"

        await asyncio.sleep(0.35)
        assert service.ble.grace_expired is True
        assert stop_scan_done == ["bt-adapter1"]
        assert disconnect_done == [("bt-adapter1", approved)]
        assert not service.ble.scanning
        assert not service.ble.connections
        assert service.ble.state()["adapters"][0]["slots_free"] == 1
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r10_connect_rechecks_valid_before_device_connect(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    cfg_payload = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": True,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    }
    try:
        for scenario in ("revoked", "disabled", "connect_disabled", "generation"):
            r_cfg = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_payload,
            )
            assert r_cfg.status == 200

            paired_entered = asyncio.Event()
            release_paired = asyncio.Event()
            connect_invoked = []

            async def gated_is_paired(aid, addr):
                paired_entered.set()
                await release_paired.wait()
                return False

            async def checked_connect(
                aid,
                addr,
                addr_type,
                timeout_s,
                pair,
                on_disc,
                on_sc,
                valid=None,
            ):
                if valid is not None and not valid():
                    from bluadio.ledger import Fault

                    raise Fault("stale_handle", 409)
                connect_invoked.append((aid, addr))
                return {"mtu": 23, "paired": False, "services_resolved": True}

            ble_backend.is_paired = gated_is_paired
            ble_backend.connect = checked_connect

            req_task = asyncio.create_task(
                client.post(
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
            )
            await paired_entered.wait()

            if scenario == "revoked":
                r_upd = await client.put(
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
                                "approved_devices": [],
                            }
                        },
                    },
                )
                assert r_upd.status == 200
            elif scenario == "disabled":
                r_upd = await client.put(
                    server.make_url("/v1/ble/config"),
                    headers=headers,
                    ssl=pin,
                    json={"enabled": False, "adapters": {}},
                )
                assert r_upd.status == 200
            elif scenario == "connect_disabled":
                r_upd = await client.put(
                    server.make_url("/v1/ble/config"),
                    headers=headers,
                    ssl=pin,
                    json={
                        "enabled": True,
                        "adapters": {
                            "bt-adapter1": {
                                "role": "dual",
                                "scan_mode": "active",
                                "connect_enabled": False,
                                "max_slots": 1,
                                "approved_devices": [
                                    {"address": approved, "address_type": "public"}
                                ],
                            }
                        },
                    },
                )
                assert r_upd.status == 200
            elif scenario == "generation":
                service.ble.generation += 1

            release_paired.set()
            r_conn = await req_task
            assert r_conn.status == 409, f"scenario={scenario}"
            assert not connect_invoked, f"scenario={scenario}"
            assert not service.ble.connections, f"scenario={scenario}"
            assert not service.ble.slots, f"scenario={scenario}"
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r11_quarantine_uses_readonly_status_without_repeating_disconnect(
    tmp_path,
):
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

        disconnect_count = 0
        is_connected_calls = []
        connected_state = [None]

        async def flaky_disconnect(aid, addr):
            nonlocal disconnect_count
            disconnect_count += 1
            return False

        async def readonly_is_connected(aid, addr):
            is_connected_calls.append((aid, addr.upper()))
            return connected_state[0]

        ble_backend.disconnect = flaky_disconnect
        ble_backend.is_connected = readonly_is_connected

        r_del = await client.delete(
            server.make_url(f"/v1/ble/connections/{handle}?generation={gen}"),
            headers=headers,
            ssl=pin,
        )
        assert r_del.status == 200
        assert (await r_del.json())["disconnected"] is False
        assert disconnect_count == 1
        assert service.ble.state()["adapters"][0]["slots_free"] == 0

        # Unknown state (None): must NOT repeat Disconnect; slot stays quarantined.
        await service.ble.refresh_adapters()
        await service.ble.refresh_adapters()
        assert disconnect_count == 1
        assert len(is_connected_calls) == 2
        assert service.ble.state()["adapters"][0]["slots_free"] == 0

        # Still connected (True): must NOT repeat Disconnect; slot stays quarantined.
        connected_state[0] = True
        await service.ble.refresh_adapters()
        assert disconnect_count == 1
        assert len(is_connected_calls) == 3
        assert service.ble.state()["adapters"][0]["slots_free"] == 0

        # Confirmed disconnected (False): releases slot without repeating Disconnect.
        connected_state[0] = False
        await service.ble.refresh_adapters()
        assert disconnect_count == 1
        assert len(is_connected_calls) == 4
        assert service.ble.state()["adapters"][0]["slots_free"] == 1

        async def ok_disconnect(aid, addr):
            return True

        ble_backend.disconnect = ok_disconnect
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


async def test_r13_ws_reconnect_during_grace_cleanup_waits_for_cleanup(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    service.ble.disconnect_grace_s = 0.05
    try:
        r_cfg = await client.put(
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
        assert r_cfg.status == 200
        assert "bt-adapter1" in service.ble.scanning

        r_conn = await client.post(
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
        assert r_conn.status == 201

        order: list[str] = []
        stop_entered = asyncio.Event()
        release_stop = asyncio.Event()

        async def gated_stop_scan(aid):
            order.append("stop_scan_start")
            stop_entered.set()
            await release_stop.wait()
            order.append("stop_scan_done")
            ble_backend.observers.pop(aid, None)

        async def async_disconnect(aid, addr):
            await asyncio.sleep(0.02)
            order.append("disconnect_done")
            return True

        async def tracked_start_scan(aid, mode, observe):
            order.append("start_scan")
            ble_backend.observers[aid] = observe

        ble_backend.stop_scan = gated_stop_scan
        ble_backend.disconnect = async_disconnect
        ble_backend.start_scan = tracked_start_scan

        async with client.ws_connect(
            server.make_url("/v1/ble/events"), headers=headers, ssl=pin
        ) as ws:
            snap0 = await ws.receive_json()
            assert snap0["type"] == "ble.snapshot"

        # Wait until grace expired and cleanup_all is paused in stop_scan.
        await asyncio.wait_for(stop_entered.wait(), timeout=2.0)

        async def _reconnect():
            async with client.ws_connect(
                server.make_url("/v1/ble/events"), headers=headers, ssl=pin
            ) as ws2:
                return await ws2.receive_json()

        ws_task = asyncio.create_task(_reconnect())
        await asyncio.sleep(0.05)

        # Must NOT cancel cleanup or start scanning again before cleanup finishes.
        assert not ws_task.done()
        assert "start_scan" not in order

        release_stop.set()
        snap = await asyncio.wait_for(ws_task, timeout=2.0)
        assert snap["type"] == "ble.snapshot"
        assert snap["data"]["connections"] == []
        assert service.ble.grace_expired is False
        assert "bt-adapter1" in service.ble.scanning
        assert not service.ble.connections
        assert service.ble.state()["adapters"][0]["slots_free"] == 1
        assert order == [
            "stop_scan_start",
            "stop_scan_done",
            "disconnect_done",
            "start_scan",
        ]
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r14_late_connect_after_quarantined_disconnect_does_not_repeat_disconnect(
    tmp_path,
):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    cfg_payload = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": True,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    }
    try:
        for final_connected_state in (None, False):
            r_cfg = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_payload,
            )
            assert r_cfg.status == 200

            connect_entered = asyncio.Event()
            release_connect = asyncio.Event()
            disconnect_calls = 0
            is_connected_calls: list[tuple[str, str]] = []
            connected_state: list[bool | None] = [final_connected_state]

            async def delayed_connect(
                aid,
                addr,
                addr_type,
                timeout_s,
                pair,
                on_disc,
                on_sc,
                valid=None,
            ):
                connect_entered.set()
                await release_connect.wait()
                return {"mtu": 23, "paired": False, "services_resolved": True}

            async def uncertain_disconnect(aid, addr):
                nonlocal disconnect_calls
                disconnect_calls += 1
                return False

            async def readonly_is_connected(aid, addr):
                is_connected_calls.append((aid, addr.upper()))
                return connected_state[0]

            ble_backend.connect = delayed_connect
            ble_backend.disconnect = uncertain_disconnect
            ble_backend.is_connected = readonly_is_connected

            connect_task = asyncio.create_task(
                client.post(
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
            )
            await asyncio.wait_for(connect_entered.wait(), timeout=2.0)

            # Option OFF triggers Disconnect while Connect is still awaiting reply.
            r_off = await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={"enabled": False, "adapters": {}},
            )
            assert r_off.status == 200
            assert disconnect_calls == 1
            assert service.ble.quarantined
            assert service.ble.slots

            # Late Connect reply arrives now: must NOT repeat Disconnect.
            release_connect.set()
            r_conn = await asyncio.wait_for(connect_task, timeout=2.0)
            assert r_conn.status == 409
            assert (await r_conn.json())["error_code"] == "stale_handle"
            assert disconnect_calls == 1
            assert len(is_connected_calls) >= 1

            if final_connected_state is None:
                assert service.ble.quarantined
                assert service.ble.slots
                # Release before next loop iteration.
                connected_state[0] = False
                service.ble.enabled = True
                await service.ble.refresh_adapters()
                assert not service.ble.quarantined
                assert not service.ble.slots
            else:
                assert not service.ble.quarantined
                assert not service.ble.slots
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r16_cleanup_all_waits_for_closing_and_preserves_quarantined_slot(
    tmp_path,
):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": True,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    }
    try:
        r_cfg = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_cfg.status == 200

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
        assert len(ble_backend.connect_calls) == 1

        disc_entered = asyncio.Event()
        release_disc = asyncio.Event()
        connected_state: list[bool | None] = [None]

        async def gated_uncertain_disconnect(aid, addr):
            disc_entered.set()
            await release_disc.wait()
            return False

        async def readonly_is_connected(aid, addr):
            return connected_state[0]

        ble_backend.disconnect = gated_uncertain_disconnect
        ble_backend.is_connected = readonly_is_connected

        del_task = asyncio.create_task(
            client.delete(
                server.make_url(f"/v1/ble/connections/{handle}?generation={gen}"),
                headers=headers,
                ssl=pin,
            )
        )
        await asyncio.wait_for(disc_entered.wait(), timeout=2.0)

        # Option OFF runs cleanup_all while Disconnect is still awaiting reply.
        off_task = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={"enabled": False, "adapters": {}},
            )
        )
        await asyncio.sleep(0.05)

        assert not off_task.done()
        assert handle in service.ble.slots.get("bt-adapter1", set())

        release_disc.set()
        r_del = await asyncio.wait_for(del_task, timeout=2.0)
        r_off = await asyncio.wait_for(off_task, timeout=2.0)
        assert r_del.status == 200
        assert (await r_del.json())["disconnected"] is False
        assert r_off.status == 200

        # Uncertain outcome: handle must remain in BOTH quarantined AND slots.
        assert handle in service.ble.quarantined
        assert handle in service.ble.slots.get("bt-adapter1", set())

        # Re-enabling must NOT allow a new reservation while slot is quarantined.
        r_on = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_on.status == 200
        assert service.ble.state()["adapters"][0]["slots_free"] == 0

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
        assert len(ble_backend.connect_calls) == 1

        # Once read-only status confirms disconnected, slot is freed.
        connected_state[0] = False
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


async def test_r17_connect_response_includes_service_epoch(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        r_state = await client.get(
            server.make_url("/v1/state"), headers=headers, ssl=pin
        )
        assert r_state.status == 200
        state = await r_state.json()

        r_cfg = await client.put(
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
        assert r_cfg.status == 200

        r_conn = await client.post(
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
        assert r_conn.status == 201
        conn = await r_conn.json()
        assert conn["epoch"] == service.epoch
        assert conn["epoch"] == state["epoch"]
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r18_start_scan_in_flight_off_stops_and_clears_scanning(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        scan_entered = asyncio.Event()
        release_scan = asyncio.Event()
        stop_scan_calls: list[str] = []

        async def gated_start_scan(aid, mode, observe):
            scan_entered.set()
            await release_scan.wait()
            ble_backend.observers[aid] = observe

        async def tracked_stop_scan(aid):
            stop_scan_calls.append(aid)
            ble_backend.observers.pop(aid, None)

        ble_backend.start_scan = gated_start_scan
        ble_backend.stop_scan = tracked_stop_scan

        on_task = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        )
        await asyncio.wait_for(scan_entered.wait(), timeout=2.0)

        off_task = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={"enabled": False, "adapters": {}},
            )
        )
        await asyncio.sleep(0.05)
        assert not off_task.done()

        release_scan.set()
        r_on = await asyncio.wait_for(on_task, timeout=2.0)
        r_off = await asyncio.wait_for(off_task, timeout=2.0)
        assert r_on.status == 200
        assert r_off.status == 200

        assert service.ble.enabled is False
        assert service.ble.scanning == set()
        assert stop_scan_calls == ["bt-adapter1"]
        assert service.ble.grace_task is None

        for _ in range(3):
            await service.ble.refresh_adapters()
        assert service.ble.scanning == set()
        assert stop_scan_calls == ["bt-adapter1"]
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r18_start_scan_in_flight_off_then_on_preserves_new_session_scan(
    tmp_path,
):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        events: list[str] = []
        scan_count = 0
        scan1_entered = asyncio.Event()
        release_scan1 = asyncio.Event()

        async def sequenced_start_scan(aid, mode, observe):
            nonlocal scan_count
            scan_count += 1
            num = scan_count
            events.append(f"start_scan:{num}")
            if num == 1:
                scan1_entered.set()
                await release_scan1.wait()
            ble_backend.observers[aid] = observe

        async def tracked_stop_scan(aid):
            events.append("stop_scan")
            ble_backend.observers.pop(aid, None)

        ble_backend.start_scan = sequenced_start_scan
        ble_backend.stop_scan = tracked_stop_scan

        first_on = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        )
        await asyncio.wait_for(scan1_entered.wait(), timeout=2.0)

        off_task = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json={"enabled": False, "adapters": {}},
            )
        )
        await asyncio.sleep(0.03)

        second_on = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        )
        await asyncio.sleep(0.03)

        release_scan1.set()
        r_on1 = await asyncio.wait_for(first_on, timeout=2.0)
        r_off = await asyncio.wait_for(off_task, timeout=2.0)
        r_on2 = await asyncio.wait_for(second_on, timeout=2.0)
        assert r_on1.status == 200
        assert r_off.status == 200
        assert r_on2.status == 200

        assert events == ["start_scan:1", "stop_scan", "start_scan:2"]
        assert service.ble.enabled is True
        assert service.ble.scanning == {"bt-adapter1"}
        assert service.ble.scan_generations["bt-adapter1"] == service.ble.generation
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r18_start_scan_in_flight_adapter_removed_clears_scanning(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        scan_entered = asyncio.Event()
        release_scan = asyncio.Event()
        stop_scan_calls: list[str] = []

        async def gated_start_scan(aid, mode, observe):
            scan_entered.set()
            await release_scan.wait()
            ble_backend.observers[aid] = observe

        async def tracked_stop_scan(aid):
            stop_scan_calls.append(aid)
            ble_backend.observers.pop(aid, None)

        ble_backend.start_scan = gated_start_scan
        ble_backend.stop_scan = tracked_stop_scan

        on_task = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        )
        await asyncio.wait_for(scan_entered.wait(), timeout=2.0)

        ble_backend.adapter_list = []
        refresh_task = asyncio.create_task(service.ble.refresh_adapters())
        await asyncio.sleep(0.05)
        assert not refresh_task.done()

        release_scan.set()
        r_on = await asyncio.wait_for(on_task, timeout=2.0)
        await asyncio.wait_for(refresh_task, timeout=2.0)
        assert r_on.status == 200

        assert service.ble.scanning == set()
        assert stop_scan_calls == ["bt-adapter1"]
        assert "bt-adapter1" not in service.ble.adapter_info
        assert service.ble.adapter_errors.get("bt-adapter1") == "adapter_unavailable"
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r19_proxy_scan_start_timeout_off_and_recovery(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        start_calls: list[str] = []
        stop_calls: list[str] = []
        discovering = [False]
        fail_first_start = [True]

        async def flaky_start_scan(aid, mode, observe):
            start_calls.append(aid)
            discovering[0] = True
            if fail_first_start[0]:
                fail_first_start[0] = False
                raise TimeoutError
            ble_backend.observers[aid] = observe

        async def tracked_stop_scan(aid):
            stop_calls.append(aid)
            discovering[0] = False
            ble_backend.observers.pop(aid, None)
            return True

        async def readonly_is_discovering(aid):
            return discovering[0]

        ble_backend.start_scan = flaky_start_scan
        ble_backend.stop_scan = tracked_stop_scan
        ble_backend.is_discovering = readonly_is_discovering

        r_on = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_on.status == 200
        assert start_calls == ["bt-adapter1"]
        assert "bt-adapter1" not in service.ble.scanning
        assert "bt-adapter1" in service.ble.scan_uncertain
        assert service.ble.state()["adapters"][0]["error_code"] == "outcome_unknown"

        # Repeated refreshes must NOT repeat uncertain StartDiscovery or spam StopDiscovery.
        for _ in range(3):
            await service.ble.refresh_adapters()
        assert start_calls == ["bt-adapter1"]
        assert stop_calls == []
        assert "bt-adapter1" in service.ble.scan_uncertain

        # Option OFF must send StopDiscovery to clean up the owned uncertain scan.
        r_off = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": False, "adapters": {}},
        )
        assert r_off.status == 200
        assert stop_calls == ["bt-adapter1"]
        assert "bt-adapter1" not in service.ble.scan_uncertain
        assert service.ble.scanning == set()

        # Recovery: enabling again starts scanning cleanly.
        r_on2 = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_on2.status == 200
        assert len(start_calls) == 2
        assert "bt-adapter1" in service.ble.scanning
        assert service.ble.state()["adapters"][0]["error_code"] is None
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r19_proxy_scan_stop_timeout_blocks_restart_until_recovered(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        start_calls: list[str] = []
        stop_calls: list[str] = []
        discovering = [False]
        stop_ok = [False]

        async def tracked_start_scan(aid, mode, observe):
            start_calls.append(aid)
            discovering[0] = True
            ble_backend.observers[aid] = observe

        async def flaky_stop_scan(aid):
            stop_calls.append(aid)
            if stop_ok[0]:
                discovering[0] = False
                ble_backend.observers.pop(aid, None)
                return True
            return False

        async def readonly_is_discovering(aid):
            return discovering[0]

        ble_backend.start_scan = tracked_start_scan
        ble_backend.stop_scan = flaky_stop_scan
        ble_backend.is_discovering = readonly_is_discovering

        r_on = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_on.status == 200
        assert len(start_calls) == 1
        assert "bt-adapter1" in service.ble.scanning

        # StopDiscovery timeout marks scan_uncertain instead of dropping ownership.
        r_off = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": False, "adapters": {}},
        )
        assert r_off.status == 200
        assert len(stop_calls) == 1
        assert "bt-adapter1" not in service.ble.scanning
        assert "bt-adapter1" in service.ble.scan_uncertain

        # Re-enabling while still discovering must NOT repeat StartDiscovery or StopDiscovery.
        r_on2 = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_on2.status == 200
        assert len(start_calls) == 1
        assert len(stop_calls) == 1
        assert "bt-adapter1" in service.ble.scan_uncertain

        # Once read-only status confirms Discovering=False, refresh clears uncertainty and resumes.
        discovering[0] = False
        await service.ble.refresh_adapters()
        assert "bt-adapter1" not in service.ble.scan_uncertain
        assert len(start_calls) == 2
        assert "bt-adapter1" in service.ble.scanning
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r20_proxy_resyncs_scan_on_backend_session_change_and_respects_off(
    tmp_path,
):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        r_on = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_on.status == 200
        assert len(ble_backend.scan_starts) == 1
        assert service.ble.state()["adapters"][0]["scan_mode"] == "active"

        # Simulate backend session reset (BlueZ restart or D-Bus reconnect).
        ble_backend.session_id += 1
        ble_backend.observers.clear()
        assert service.ble.state()["adapters"][0]["scan_mode"] == "none"

        # Recovery starts scan exactly once without calling stop_scan on the new session.
        await service.ble.refresh_adapters()
        assert len(ble_backend.scan_starts) == 2
        assert len(ble_backend.scan_stops) == 0
        assert service.ble.state()["adapters"][0]["scan_mode"] == "active"

        for _ in range(3):
            await service.ble.refresh_adapters()
        assert len(ble_backend.scan_starts) == 2

        # OFF state must NOT start scan on subsequent backend session resets.
        r_off = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": False, "adapters": {}},
        )
        assert r_off.status == 200
        ble_backend.session_id += 1
        for _ in range(3):
            await service.ble.refresh_adapters()
        await service.ble._reconcile_scans()
        assert len(ble_backend.scan_starts) == 2
        assert service.ble.scanning == set()
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_item1_reenroll_closes_old_ble_ws_and_revoke_blocks_refresh(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    controller = service.session.controller
    secret_b64 = base64.b64encode(service.session.secret).decode()
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        r_on = await client.put(
            server.make_url("/v1/ble/config"), headers=headers, ssl=pin, json=cfg_on
        )
        assert r_on.status == 200
        assert len(ble_backend.scan_starts) == 1

        # Open BLE WS with original token, then re-enroll the SAME controller.
        async with client.ws_connect(
            server.make_url("/v1/ble/events"), headers=headers, ssl=pin
        ) as old_ws:
            snap = await old_ws.receive_json()
            assert snap["type"] == "ble.snapshot"
            assert len(service.ble.clients) == 1

            enroll_resp = await client.post(
                server.make_url("/v1/enroll"),
                ssl=pin,
                json={
                    "code": service.issue(),
                    "controller_id": controller,
                    "device_key_secret": secret_b64,
                    "media_origins": ["https://ha.example"],
                },
            )
            assert enroll_resp.status == 200
            new_token = (await enroll_resp.json())["token"]
            assert len(service.ble.clients) == 0

            # Emit an event after re-enrollment: old WS receives CLOSE (0 events).
            service.ble._emit_control(
                "ble.error",
                {"adapter_id": "bt-adapter1", "error_code": "adapter_unavailable"},
                "bt-adapter1",
            )
            msg = await old_ws.receive(timeout=2)
            assert msg.type == WSMsgType.CLOSE

        # After revoke(), refresh_adapters() MUST NOT restart BLE scan.
        starts_before_revoke = len(ble_backend.scan_starts)
        await service.ble.revoke()
        await service.ble.refresh_adapters()
        await service.ble._reconcile_scans()
        assert len(ble_backend.scan_starts) == starts_before_revoke
        assert service.ble.scanning == set()

        # Re-enroll with a new session and verify WS reconnect resumes scanning cleanly.
        assert new_token
        re_resp = await client.post(
            server.make_url("/v1/enroll"),
            ssl=pin,
            json={
                "code": service.issue(),
                "controller_id": controller,
                "device_key_secret": secret_b64,
                "media_origins": ["https://ha.example"],
            },
        )
        assert re_resp.status == 200
        new_headers = {"Authorization": "Bearer " + (await re_resp.json())["token"]}
        async with client.ws_connect(
            server.make_url("/v1/ble/events"), headers=new_headers, ssl=pin
        ) as new_ws:
            snap2 = await new_ws.receive_json()
            assert snap2["type"] == "ble.snapshot"
            assert "bt-adapter1" in service.ble.scanning
            assert len(ble_backend.scan_starts) == starts_before_revoke + 1
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_item1_restart_without_session_token_does_not_scan(tmp_path):
    db = Database(tmp_path / "restart.sqlite")
    db.save_ble_config(
        True,
        {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    )
    ble_backend = FakeBleBackend()
    service = Control(Runtime(db, lambda: 100.0, ble=ble_backend))
    try:
        assert service.ble is not None
        assert service.ble.enabled is True
        assert service.ble._session_active() is False
        await service.ble.refresh_adapters()
        await service.ble._reconcile_scans()
        assert ble_backend.scan_starts == []
        assert ble_backend.open_calls == 0
        assert service.ble.state()["adapters"] == []
    finally:
        await service.ble.stop()
        db.db.close()


async def test_item2_unresolved_services_and_request_cancel_and_unclaimed_ttl(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    service.ble.unclaimed_ttl_s = 0.08
    approved = "11:22:33:44:55:66"
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": True,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    }
    try:
        assert (
            await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        ).status == 200

        orig_connect = ble_backend.connect

        # 1) Backend returning services_resolved=False MUST fail with timeout and release slot.
        async def unresolved_connect(*args, **kwargs):
            res = await orig_connect(*args, **kwargs)
            return {**res, "services_resolved": False}

        ble_backend.connect = unresolved_connect
        r_bad = await client.post(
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
        assert r_bad.status == 409
        assert (await r_bad.json())["error_code"] == "timeout"
        assert not service.ble.connections
        assert not service.ble.slots

        # 2) Pre-arrival cancel blocks late POST /v1/ble/connections without touching BlueZ.
        ble_backend.connect = orig_connect
        pre_rid = str(uuid4())
        r_pre = await client.delete(
            server.make_url(f"/v1/ble/requests/{pre_rid}"),
            headers=headers,
            ssl=pin,
        )
        assert r_pre.status == 200
        assert (await r_pre.json())["status"] == "cancelled"
        before_calls = len(ble_backend.connect_calls)
        r_late = await client.post(
            server.make_url("/v1/ble/connections"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": pre_rid,
                "adapter_id": "bt-adapter1",
                "address": approved,
                "address_type": "public",
            },
        )
        assert r_late.status == 409
        assert (await r_late.json())["error_code"] == "cancelled"
        assert len(ble_backend.connect_calls) == before_calls

        # 3) Cancel after HTTP response loss closes established handle and frees slot.
        lost_rid = str(uuid4())
        r_ok = await client.post(
            server.make_url("/v1/ble/connections"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": lost_rid,
                "adapter_id": "bt-adapter1",
                "address": approved,
                "address_type": "public",
            },
        )
        assert r_ok.status == 201
        r_get = await client.get(
            server.make_url(f"/v1/ble/requests/{lost_rid}"),
            headers=headers,
            ssl=pin,
        )
        assert r_get.status == 200
        assert (await r_get.json())["status"] == "succeeded"

        r_cancel = await client.delete(
            server.make_url(f"/v1/ble/requests/{lost_rid}"),
            headers=headers,
            ssl=pin,
        )
        assert r_cancel.status == 200
        cancel_data = await r_cancel.json()
        assert cancel_data["disconnected"] is True
        assert not service.ble.connections
        assert not service.ble.slots

        # 4) Unclaimed connection expires automatically after unclaimed_ttl_s.
        ttl_rid = str(uuid4())
        r_ttl = await client.post(
            server.make_url("/v1/ble/connections"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": ttl_rid,
                "adapter_id": "bt-adapter1",
                "address": approved,
                "address_type": "public",
            },
        )
        assert r_ttl.status == 201
        await asyncio.sleep(0.2)
        assert not service.ble.connections
        assert not service.ble.slots
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_item2_inflight_cleared_on_timeout_and_unexpected_errors(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    service.ble.unclaimed_ttl_s = 10.0
    approved = "11:22:33:44:55:66"
    try:
        assert (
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
        ).status == 200

        conn_resp = await (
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
        handle = conn_resp["connection_handle"]
        gen = conn_resp["session_generation"]

        # TimeoutError in clear_cache wakes concurrent waiters and clears inflight.
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_clear_cache(aid, addr):
            entered.set()
            await release.wait()
            raise TimeoutError

        ble_backend.clear_cache = slow_clear_cache
        rid_cc = str(uuid4())
        t1 = asyncio.create_task(
            client.post(
                server.make_url(f"/v1/ble/connections/{handle}/clear-cache"),
                headers=headers,
                ssl=pin,
                json={"request_id": rid_cc, "generation": gen},
            )
        )
        await entered.wait()
        t2 = asyncio.create_task(
            client.post(
                server.make_url(f"/v1/ble/connections/{handle}/clear-cache"),
                headers=headers,
                ssl=pin,
                json={"request_id": rid_cc, "generation": gen},
            )
        )
        await asyncio.sleep(0.02)
        release.set()
        res1, res2 = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2)
        assert res1.status == 409
        assert res2.status == 409
        assert (await res1.json())["error_code"] == "timeout"
        assert (await res2.json())["error_code"] == "timeout"
        assert rid_cc not in service.ble.inflight

        # Unexpected RuntimeError in read and pair also clear inflight.
        async def boom_read(*args, **kwargs):
            raise RuntimeError("boom")

        async def boom_pair(*args, **kwargs):
            raise RuntimeError("boom")

        ble_backend.read = boom_read
        ble_backend.pair = boom_pair
        rid_read = str(uuid4())
        r_read = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/read"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": rid_read,
                "generation": gen,
                "characteristic_handle": 1,
            },
        )
        assert r_read.status == 409
        assert (await r_read.json())["error_code"] == "gatt_failed"
        assert rid_read not in service.ble.inflight

        rid_pair = str(uuid4())
        r_pair = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/pair"),
            headers=headers,
            ssl=pin,
            json={"request_id": rid_pair, "generation": gen, "action": "pair"},
        )
        assert r_pair.status == 409
        assert (await r_pair.json())["error_code"] == "outcome_unknown"
        assert rid_pair not in service.ble.inflight
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_item5_ws_zero_leaked_tasks_and_fifo_contiguous_seq(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    try:
        assert (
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
                            "connect_enabled": False,
                            "max_slots": 1,
                            "approved_devices": [],
                        }
                    },
                },
            )
        ).status == 200

        # Repeated idle WS open/close cycles must leave 0 pending Queue.get tasks.
        for _ in range(5):
            async with client.ws_connect(
                server.make_url("/v1/ble/events"), headers=headers, ssl=pin
            ) as ws:
                snap = await ws.receive_json()
                assert snap["type"] == "ble.snapshot"
        await asyncio.sleep(0.05)
        leaked = [
            t
            for t in asyncio.all_tasks()
            if not t.done()
            and ("Queue.get" in repr(t.get_coro()) or "_sender" in repr(t.get_coro()))
        ]
        assert leaked == []

        # Flood 400 ads interleaved with 10 notifications -> FIFO order, accurate drop count,
        # contiguous wire seq (0, 1, 2, ...), client never dropped.
        async with client.ws_connect(
            server.make_url("/v1/ble/events"), headers=headers, ssl=pin
        ) as ws:
            snap = await ws.receive_json()
            assert snap["seq"] == 0
            for i in range(400):
                service.ble._emit_ad(
                    "bt-adapter1",
                    {
                        "observed_at": 100.0,
                        "address": "22:33:44:55:66:77",
                        "address_type": "public",
                        "rssi": -60,
                        "name": "Flood",
                        "manufacturer_data": {"76": f"{i:04x}"},
                    },
                )
                if i % 40 == 0:
                    service.ble._emit_control(
                        "ble.notification",
                        {
                            "connection_handle": "h1",
                            "session_generation": 1,
                            "characteristic_handle": 18,
                            "uuid": "00002a19-0000-1000-8000-00805f9b34fb",
                            "value": f"{i // 40:02x}",
                        },
                        "bt-adapter1",
                    )

            received = []
            while True:
                try:
                    msg = await asyncio.wait_for(ws.receive_json(), timeout=0.15)
                except TimeoutError:
                    break
                received.append(msg)

            seqs = [m["seq"] for m in received]
            assert seqs == list(range(1, len(received) + 1))
            notifs = [
                m["data"]["value"] for m in received if m["type"] == "ble.notification"
            ]
            assert notifs == [f"{k:02x}" for k in range(10)]
            dropped_events = [m for m in received if m["type"] == "ble.dropped"]
            assert dropped_events
            assert (
                dropped_events[-1]["data"]["dropped_advertisements"]
                == service.ble.dropped["bt-adapter1"]
                == 400 - 256
            )
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_p1_01_write_blocked_immediately_during_apply_config_revocation(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": True,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    }
    try:
        assert (
            await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        ).status == 200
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
        handle, gen = conn["connection_handle"], conn["session_generation"]

        refresh_entered = asyncio.Event()
        release_refresh = asyncio.Event()
        orig_adapters = ble_backend.adapters

        async def slow_adapters():
            refresh_entered.set()
            await release_refresh.wait()
            return await orig_adapters()

        ble_backend.adapters = slow_adapters
        revoke_cfg = {
            "enabled": True,
            "adapters": {
                "bt-adapter1": {
                    "role": "dual",
                    "scan_mode": "active",
                    "connect_enabled": True,
                    "max_slots": 1,
                    "approved_devices": [],
                }
            },
        }
        cfg_task = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=revoke_cfg,
            )
        )
        # Wait until apply_config has revoked the handle (even while refresh is pending).
        await asyncio.sleep(0.05)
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
        assert r_write.status in (403, 409)
        assert ble_backend.writes == []
        release_refresh.set()
        assert (await cfg_task).status == 200
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_p1_02_unknown_initial_paired_never_records_bond_ownership(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        assert (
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
        ).status == 200

        async def unknown_paired(aid, addr):
            return None

        async def connect_existing_bond(
            aid, addr, atype, timeout_s, pair, on_disc, on_sc, valid=None
        ):
            # Already paired externally -> no Pair called, bond_created=False.
            return {
                "mtu": 23,
                "paired": True,
                "bond_created": False,
                "services_resolved": True,
            }

        ble_backend.is_paired = unknown_paired
        ble_backend.connect = connect_existing_bond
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
                    "pair": True,
                },
            )
        ).json()
        assert db.has_ble_bond("bt-adapter1", approved) is False
        r_unpair = await client.post(
            server.make_url(f"/v1/ble/connections/{conn['connection_handle']}/pair"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "generation": conn["session_generation"],
                "action": "unpair",
            },
        )
        assert r_unpair.status == 409
        assert (await r_unpair.json())["error_code"] == "bond_not_owned"
        assert ble_backend.unpair_calls == []
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_p1_03_uncertain_connect_keeps_slot_quarantined_across_early_false(
    tmp_path,
):
    now = [100.0]
    db = Database(tmp_path / "p103.sqlite")
    ble_backend = FakeBleBackend()
    service = Control(Runtime(db, lambda: now[0], ble=ble_backend))
    service.ble.connect_settle_s = 35.0
    server = TestServer(service.app())
    ctx, pin = _make_ssl(tmp_path)
    await server.start_server(ssl=ctx)
    approved = "11:22:33:44:55:66"
    try:
        async with ClientSession() as client:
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
            assert (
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
            ).status == 200

            async def timeout_connect(*args, **kwargs):
                raise TimeoutError

            ble_backend.connect = timeout_connect
            ble_backend.connected_state = False

            r_conn = await client.post(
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
            assert r_conn.status == 409
            assert (await r_conn.json())["error_code"] == "timeout"
            assert service.ble.quarantined
            assert service.ble.slots

            # Early Connected=False MUST NOT release slot before settle window.
            await service.ble.refresh_adapters()
            assert service.ble.quarantined
            assert service.ble.slots

            # Late Connected=True keeps slot quarantined without repeating Disconnect.
            ble_backend.connected_state = True
            disc_before = len(ble_backend.disconnect_calls)
            await service.ble.refresh_adapters()
            assert service.ble.quarantined
            assert service.ble.slots
            assert len(ble_backend.disconnect_calls) == disc_before

            # After BlueZ reports disconnected and settle passes, slot releases.
            ble_backend.connected_state = False
            now[0] += 40.0
            await service.ble.refresh_adapters()
            assert not service.ble.quarantined
            assert not service.ble.slots
    finally:
        await server.close()
        db.db.close()


async def test_p1_04_mutating_outcome_unknown_survives_read_eviction(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        assert (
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
        ).status == 200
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
        handle, gen = conn["connection_handle"], conn["session_generation"]

        ble_backend.write_timeout = True
        w_rid = str(uuid4())
        r1 = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/write"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": w_rid,
                "generation": gen,
                "characteristic_handle": 18,
                "value": "01",
                "response": True,
            },
        )
        assert r1.status == 409
        assert (await r1.json())["error_code"] == "outcome_unknown"
        assert len(ble_backend.writes) == 1

        # Perform >1024 reads to overflow the general read cache.
        for _ in range(1050):
            await service.ble.read(
                handle,
                {
                    "request_id": str(uuid4()),
                    "generation": gen,
                    "characteristic_handle": 18,
                },
            )

        # Replay of the original write MUST still return outcome_unknown with 0 new writes.
        ble_backend.write_timeout = False
        r2 = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/write"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": w_rid,
                "generation": gen,
                "characteristic_handle": 18,
                "value": "01",
                "response": True,
            },
        )
        assert r2.status == 409
        assert (await r2.json())["error_code"] == "outcome_unknown"
        assert len(ble_backend.writes) == 1
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_p1_05_reenroll_without_ws_or_config_does_not_restart_scan(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    controller = service.session.controller
    secret_b64 = base64.b64encode(service.session.secret).decode()
    try:
        assert (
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
                            "connect_enabled": False,
                            "max_slots": 1,
                            "approved_devices": [],
                        }
                    },
                },
            )
        ).status == 200
        assert len(ble_backend.scan_starts) == 1

        # Re-enroll without opening WS or sending PUT /v1/ble/config.
        r_en = await client.post(
            server.make_url("/v1/enroll"),
            ssl=pin,
            json={
                "code": service.issue(),
                "controller_id": controller,
                "device_key_secret": secret_b64,
                "media_origins": ["https://ha.example"],
            },
        )
        assert r_en.status == 200
        new_headers = {"Authorization": "Bearer " + (await r_en.json())["token"]}

        await service.ble.refresh_adapters()
        await service.ble._reconcile_scans()
        assert len(ble_backend.scan_starts) == 1
        assert service.ble.scanning == set()

        # Sending explicit disable keeps scans at 0.
        assert (
            await client.put(
                server.make_url("/v1/ble/config"),
                headers=new_headers,
                ssl=pin,
                json={"enabled": False, "adapters": {}},
            )
        ).status == 200
        await service.ble.refresh_adapters()
        assert len(ble_backend.scan_starts) == 1
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r23_connect_and_state_blocked_while_awaiting_resync(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db_path = tmp_path / "r23.sqlite"
    approved = "11:22:33:44:55:66"
    db = Database(db_path)
    ble_backend = FakeBleBackend()
    radio = FakeAudioRadio()
    service = Control(Runtime(db, lambda: 100.0, radio, radio, ble=ble_backend))
    server = TestServer(service.app())
    await server.start_server(ssl=ctx)
    client = ClientSession()
    controller = str(uuid4())
    secret_b64 = base64.b64encode(bytes(32)).decode()
    enrolled = await (
        await client.post(
            server.make_url("/v1/enroll"),
            ssl=pin,
            json={
                "code": service.issue(),
                "controller_id": controller,
                "device_key_secret": secret_b64,
                "media_origins": ["https://ha.example"],
            },
        )
    ).json()
    headers = {"Authorization": "Bearer " + enrolled["token"]}
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": True,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    }
    try:
        assert (
            await client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        ).status == 200
        # Re-enroll without PUT /v1/ble/config or /v1/ble/events.
        r_en = await client.post(
            server.make_url("/v1/enroll"),
            ssl=pin,
            json={
                "code": service.issue(),
                "controller_id": controller,
                "device_key_secret": secret_b64,
                "media_origins": ["https://ha.example"],
            },
        )
        assert r_en.status == 200
        new_headers = {"Authorization": "Bearer " + (await r_en.json())["token"]}

        st = service.ble.state()
        assert st["enabled"] is True
        ad = st["adapters"][0]
        assert ad["ble_enabled"] is False
        assert ad["connectable"] is False
        assert ad["slots_free"] == 0

        r_conn = await client.post(
            server.make_url("/v1/ble/connections"),
            headers=new_headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "adapter_id": "bt-adapter1",
                "address": approved,
                "address_type": "public",
            },
        )
        assert r_conn.status == 409
        assert (await r_conn.json())["error_code"] == "ble_disabled"
        assert len(ble_backend.connect_calls) == 0
    finally:
        await client.close()
        await server.close()
        db.db.close()

    # Restart simulation: persisted enabled=True + valid session still starts
    # awaiting_resync=True until HA confirms via WS or config PUT.
    db2 = Database(db_path)
    ble2 = FakeBleBackend()
    svc2 = Control(Runtime(db2, lambda: 100.0, ble=ble2))
    srv2 = TestServer(svc2.app())
    await srv2.start_server(ssl=ctx)
    cli2 = ClientSession()
    try:
        assert svc2.ble is not None
        assert svc2.ble.awaiting_resync is True
        await svc2.ble.refresh_adapters()
        assert ble2.scan_starts == []
        with pytest.raises(Fault) as err:
            await svc2.ble.connect(
                {
                    "request_id": str(uuid4()),
                    "adapter_id": "bt-adapter1",
                    "address": approved,
                    "address_type": "public",
                }
            )
        assert err.value.code == "ble_disabled"
        assert len(ble2.connect_calls) == 0
        # Opening WS confirms intent and resumes connectable state.
        async with cli2.ws_connect(
            srv2.make_url("/v1/ble/events"), headers=new_headers, ssl=pin
        ) as ws:
            snap = await ws.receive_json()
            assert snap["type"] == "ble.snapshot"
            assert svc2.ble.awaiting_resync is False
            assert svc2.ble.state()["adapters"][0]["connectable"] is True
            assert svc2.ble.state()["adapters"][0]["slots_free"] == 1
    finally:
        await cli2.close()
        await srv2.close()
        db2.db.close()


async def test_r24_cross_store_request_id_conflict_and_close_race(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        assert (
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
        ).status == 200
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
        handle, gen = conn["connection_handle"], conn["session_generation"]

        # Trigger outcome_unknown on write.
        ble_backend.write_timeout = True
        w_rid = str(uuid4())
        r_w = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/write"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": w_rid,
                "generation": gen,
                "characteristic_handle": 18,
                "value": "61",
                "response": True,
            },
        )
        assert r_w.status == 409
        assert (await r_w.json())["error_code"] == "outcome_unknown"
        q_before = await (
            await client.get(
                server.make_url(f"/v1/ble/requests/{w_rid}"),
                headers=headers,
                ssl=pin,
            )
        ).json()
        assert q_before["status"] == "unknown"
        assert q_before["op"] == "write"

        # Reusing the same request_id for a read MUST fail with request_conflict.
        r_read = await client.post(
            server.make_url(f"/v1/ble/connections/{handle}/read"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": w_rid,
                "generation": gen,
                "characteristic_handle": 18,
            },
        )
        assert r_read.status == 409
        assert (await r_read.json())["error_code"] == "request_conflict"

        # Original outcome_unknown write MUST remain unshadowed.
        q_after = await (
            await client.get(
                server.make_url(f"/v1/ble/requests/{w_rid}"),
                headers=headers,
                ssl=pin,
            )
        ).json()
        assert q_after["status"] == "unknown"
        assert q_after["op"] == "write"

        # Race: close handle while an in-flight write completes late.
        ble_backend.write_timeout = False
        ble_backend.write_gate = asyncio.Event()
        race_rid = str(uuid4())
        write_task = asyncio.create_task(
            service.ble.write(
                handle,
                {
                    "request_id": race_rid,
                    "generation": gen,
                    "characteristic_handle": 18,
                    "value": "62",
                    "response": True,
                },
            )
        )
        await asyncio.sleep(0.02)
        await service.ble._close_handle(handle)
        ble_backend.write_gate.set()
        res = await write_task
        assert res == {"written": True}
        del ble_backend.write_gate

        q_race = service.ble.get_request(race_rid)
        assert q_race["status"] == "succeeded"
        assert q_race["op"] == "write"

        # Reusing the closed handle's request_id for a read MUST fail with request_conflict.
        with pytest.raises(Fault) as err:
            service.ble._begin_idempotent(
                race_rid, {"op": "read", "handle": "other", "gen": gen}
            )
        assert err.value.code == "request_conflict"
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r26_config_save_failure_preserves_db_and_fails_closed(tmp_path):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": True,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }
        },
    }
    try:
        # Case A: enable & approve fails to persist -> DB and memory both stay OFF.
        db.db.execute("PRAGMA query_only=ON")
        r_fail = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_fail.status == 503
        body_fail = await r_fail.json()
        assert body_fail["error_code"] == "storage_error"
        assert body_fail["retryable"] is True
        assert body_fail.get("recovery")

        db.db.execute("PRAGMA query_only=OFF")
        await service.ble.refresh_adapters()
        await service.ble._reconcile_scans()
        assert db.ble_config() == (False, {})
        assert service.ble.enabled is False
        assert service.ble.config == {}
        assert service.ble.scanning == set()
        pub_ad = service.ble.public_config()["adapters"].get("bt-adapter1")
        if pub_ad is not None:
            assert pub_ad["role"] == "audio_only"
            assert pub_ad["connect_enabled"] is False
            assert pub_ad["approved_count"] == 0
        assert ble_backend.scan_starts == []

        # Enable normally and open a GATT connection.
        r_on = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_on,
        )
        assert r_on.status == 200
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
        handle, gen = conn["connection_handle"], conn["session_generation"]

        # Case B: approval revocation fails to persist -> fail closed (close handle).
        db.db.execute("PRAGMA query_only=ON")
        cfg_revoked = {
            "enabled": True,
            "adapters": {
                "bt-adapter1": {
                    "role": "dual",
                    "scan_mode": "active",
                    "connect_enabled": True,
                    "max_slots": 1,
                    "approved_devices": [],
                }
            },
        }
        r_rev = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json=cfg_revoked,
        )
        assert r_rev.status == 503
        assert (await r_rev.json())["error_code"] == "storage_error"
        assert not service.ble.connections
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
        assert r_write.status == 409

        # Disable fails to persist -> fail closed in memory (stop scan & block connect).
        r_off_fail = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": False, "adapters": {}},
        )
        assert r_off_fail.status == 503
        assert (await r_off_fail.json())["error_code"] == "storage_error"
        assert service.ble.enabled is False
        assert service.ble.scanning == set()
        r_blocked = await client.post(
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
        assert r_blocked.status == 409
        assert (await r_blocked.json())["error_code"] == "ble_disabled"

        # Once DB is writable again, retrying disable persists cleanly.
        db.db.execute("PRAGMA query_only=OFF")
        r_off_ok = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": False, "adapters": {}},
        )
        assert r_off_ok.status == 200
        assert db.ble_config()[0] is False
    finally:
        db.db.execute("PRAGMA query_only=OFF")
        await client.close()
        await server.close()
        db.db.close()


async def test_r27_config_put_blocked_when_token_rotated_or_revoked_during_cleanup(
    tmp_path,
):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    controller = service.session.controller
    secret_b64 = base64.b64encode(service.session.secret).decode()
    cfg_on = {
        "enabled": True,
        "adapters": {
            "bt-adapter1": {
                "role": "dual",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": 1,
                "approved_devices": [],
            }
        },
    }
    try:
        # Sub-case A: Re-enroll while PUT waits on an active cleanup task.
        cleanup_entered = asyncio.Event()
        release_cleanup = asyncio.Event()

        async def gated_cleanup():
            try:
                cleanup_entered.set()
                await release_cleanup.wait()
            finally:
                if service.ble.cleanup_task is asyncio.current_task():
                    service.ble.cleanup_task = None

        service.ble.cleanup_task = asyncio.create_task(gated_cleanup())
        await cleanup_entered.wait()

        old_put_task = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=headers,
                ssl=pin,
                json=cfg_on,
            )
        )
        await asyncio.sleep(0.03)
        assert not old_put_task.done()

        # Rotate admin token via re-enrollment while PUT is waiting.
        enroll_task = asyncio.create_task(
            client.post(
                server.make_url("/v1/enroll"),
                ssl=pin,
                json={
                    "code": service.issue(),
                    "controller_id": controller,
                    "device_key_secret": secret_b64,
                    "media_origins": ["https://ha.example"],
                },
            )
        )
        for _ in range(40):
            r_check = await client.get(
                server.make_url("/v1/ble/config"), headers=headers, ssl=pin
            )
            if r_check.status == 401:
                break
            await asyncio.sleep(0.01)
        assert r_check.status == 401

        release_cleanup.set()
        r_en = await asyncio.wait_for(enroll_task, timeout=2.0)
        assert r_en.status == 200
        new_headers = {"Authorization": "Bearer " + (await r_en.json())["token"]}

        r_old_put = await asyncio.wait_for(old_put_task, timeout=2.0)
        assert r_old_put.status == 401
        assert (await r_old_put.json())["error_code"] == "unauthorized"
        assert db.ble_config()[0] is False
        assert service.ble.enabled is False
        assert ble_backend.scan_starts == []

        # Sub-case B: Revoke session (DELETE /v1/session) while PUT waits on cleanup.
        cleanup_entered_b = asyncio.Event()
        release_cleanup_b = asyncio.Event()

        async def gated_cleanup_b():
            try:
                cleanup_entered_b.set()
                await release_cleanup_b.wait()
            finally:
                if service.ble.cleanup_task is asyncio.current_task():
                    service.ble.cleanup_task = None

        service.ble.cleanup_task = asyncio.create_task(gated_cleanup_b())
        await cleanup_entered_b.wait()

        old_put_b = asyncio.create_task(
            client.put(
                server.make_url("/v1/ble/config"),
                headers=new_headers,
                ssl=pin,
                json=cfg_on,
            )
        )
        await asyncio.sleep(0.03)
        assert not old_put_b.done()

        del_task = asyncio.create_task(
            client.delete(server.make_url("/v1/session"), headers=new_headers, ssl=pin)
        )
        for _ in range(40):
            r_check_b = await client.get(
                server.make_url("/v1/ble/config"), headers=new_headers, ssl=pin
            )
            if r_check_b.status == 401:
                break
            await asyncio.sleep(0.01)
        assert r_check_b.status == 401

        release_cleanup_b.set()
        r_del = await asyncio.wait_for(del_task, timeout=2.0)
        assert r_del.status == 204

        r_old_put_b = await asyncio.wait_for(old_put_b, timeout=2.0)
        assert r_old_put_b.status == 401
        assert db.ble_config()[0] is False
        assert service.ble.enabled is False
        assert ble_backend.scan_starts == []
    finally:
        await client.close()
        await server.close()
        db.db.close()


async def test_r29_intersect_config_all_role_transitions_and_disabled_save_failure(
    tmp_path,
):
    from bluadio.ble import _intersect_role

    caps = {
        "disabled": (False, False),
        "audio_only": (True, False),
        "ble_only": (False, True),
        "dual": (True, True),
    }
    by_caps = {v: k for k, v in caps.items()}
    # Exhaustive 16-combination role intersection check.
    for prev_role, (pa, pb) in caps.items():
        for new_role, (na, nb) in caps.items():
            expected = by_caps[(pa and na, pb and nb)]
            assert _intersect_role(prev_role, new_role) == expected, (
                f"{prev_role} -> {new_role}"
            )

    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    approved = "11:22:33:44:55:66"
    try:
        # Check omitted adapter and newly narrowed absent adapter behavior.
        def _entry(role: str, *, connect: bool = True) -> dict:
            return {
                "role": role,
                "scan_mode": "active",
                "connect_enabled": connect,
                "max_slots": 1,
                "approved_devices": [{"address": approved, "address_type": "public"}],
            }

        for prev_role, expected_omitted in (
            ("disabled", "disabled"),
            ("audio_only", "audio_only"),
            ("ble_only", "disabled"),
            ("dual", "audio_only"),
        ):
            service.ble.config = {"bt-adapter1": _entry(prev_role)}
            narrowed = service.ble._intersect_config(service.ble.config, {})
            assert narrowed["bt-adapter1"]["role"] == expected_omitted
            assert narrowed["bt-adapter1"]["connect_enabled"] is False
            assert narrowed["bt-adapter1"]["approved_devices"] == []

        service.ble.config = {}
        assert (
            service.ble._intersect_config({}, {"bt-adapter1": _entry("disabled")})[
                "bt-adapter1"
            ]["role"]
            == "disabled"
        )
        assert (
            service.ble._intersect_config({}, {"bt-adapter1": _entry("ble_only")})[
                "bt-adapter1"
            ]["role"]
            == "disabled"
        )
        assert service.ble._intersect_config({}, {"bt-adapter1": _entry("dual")}) == {}

        # End-to-end: dual active + live connection -> role=disabled fails to persist.
        r_on = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": True, "adapters": {"bt-adapter1": _entry("dual")}},
        )
        assert r_on.status == 200
        assert "bt-adapter1" in service.ble.scanning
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
        handle, gen = conn["connection_handle"], conn["session_generation"]

        db.db.execute("PRAGMA query_only=ON")
        r_dis_fail = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": True, "adapters": {"bt-adapter1": _entry("disabled")}},
        )
        assert r_dis_fail.status == 503
        assert (await r_dis_fail.json())["error_code"] == "storage_error"
        assert service.ble.adapter_role("bt-adapter1") == "disabled"
        assert service.ble.audio_allowed("bt-adapter1") is False
        assert service.ble.scanning == set()
        assert not service.ble.connections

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
        assert r_write.status == 409
        assert (await r_write.json())["error_code"] == "stale_handle"

        r_conn_blocked = await client.post(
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
        assert r_conn_blocked.status == 409
        assert (await r_conn_blocked.json())["error_code"] == "ble_disabled"

        # Restore writes: refresh keeps scan stopped, retry persists disabled.
        db.db.execute("PRAGMA query_only=OFF")
        await service.ble.refresh_adapters()
        await service.ble._reconcile_scans()
        assert service.ble.scanning == set()

        r_retry = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": True, "adapters": {"bt-adapter1": _entry("disabled")}},
        )
        assert r_retry.status == 200
        assert db.ble_config()[1]["bt-adapter1"]["role"] == "disabled"
    finally:
        db.db.execute("PRAGMA query_only=OFF")
        await client.close()
        await server.close()
        db.db.close()


async def test_r31_disabled_role_save_failure_blocks_classic_scan_and_new_audio_lease_immediately(
    tmp_path,
):
    db, ble_backend, service, server, client, pin, headers = await _setup_ble_service(
        tmp_path
    )
    assert service.proxy is not None
    assert service.session is not None
    bridge_id = db.identity()
    controller_id = service.session.controller
    approved = "11:22:33:44:55:66"
    scan_calls: list[str] = []

    async def counting_scan(adapter_id, obs):
        scan_calls.append(adapter_id)
        await asyncio.Event().wait()

    service.proxy.radio.scan = counting_scan

    sid = str(uuid4())
    route_id = str(uuid4())
    dev_key = "cd" * 32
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
                        "connection": "disconnected",
                        "keep_connected": False,
                        "playback": "idle",
                        "volume": 0.5,
                        "muted": False,
                        "error_code": None,
                        "lease_id": None,
                        "generation": None,
                        "command_seq": None,
                    }
                ),
                "AA:BB:CC:DD:EE:31",
            ),
        )
    try:
        await service.proxy.refresh()
        assert service.state()["adapters"][0]["available"] is True

        # Enable dual mode first.
        r_on = await client.put(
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
        assert r_on.status == 200

        # Induce SQLite write failure and switch role to disabled.
        db.db.execute("PRAGMA query_only=ON")
        r_fail = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={
                "enabled": True,
                "adapters": {
                    "bt-adapter1": {
                        "role": "disabled",
                        "scan_mode": "active",
                        "connect_enabled": False,
                        "max_slots": 1,
                        "approved_devices": [],
                    }
                },
            },
        )
        assert r_fail.status == 503
        assert (await r_fail.json())["error_code"] == "storage_error"

        # Restore DB writes ONLY so Ledger.acquire tests availability (no proxy.refresh!).
        db.db.execute("PRAGMA query_only=OFF")
        assert service.ble.audio_allowed("bt-adapter1") is False
        adapter_state = service.state()["adapters"][0]
        assert adapter_state["available"] is False
        assert adapter_state["error_code"] == "disabled"

        # Repro A: Classic scan MUST be refused immediately with 0 radio.scan calls.
        r_scan = await client.post(
            server.make_url("/v1/scans"),
            headers=headers,
            ssl=pin,
            json={"adapter_id": "bt-adapter1"},
        )
        assert r_scan.status == 409
        assert (await r_scan.json())["error_code"] == "adapter_unavailable"
        assert scan_calls == []

        # Repro B: New audio playback lease MUST be refused immediately with 0 active leases.
        r_lease = await client.post(
            server.make_url("/v1/leases"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "lease_id": str(uuid4()),
                "speaker_id": sid,
                "device_key": dev_key,
                "generation": 1,
                "adapter_id": "bt-adapter1",
                "controller_id": controller_id,
                "bridge_id": bridge_id,
                "purpose": "playback",
                "route_id": route_id,
            },
        )
        assert r_lease.status == 409
        assert (await r_lease.json())["error_code"] == "adapter_unavailable"
        assert service.proxy.book.live() == []

        # Turning BLE proxy OFF restores audio availability for Classic scan and playback lease.
        r_off = await client.put(
            server.make_url("/v1/ble/config"),
            headers=headers,
            ssl=pin,
            json={"enabled": False, "adapters": {}},
        )
        assert r_off.status == 200
        assert service.state()["adapters"][0]["available"] is True

        r_scan_ok = await client.post(
            server.make_url("/v1/scans"),
            headers=headers,
            ssl=pin,
            json={"adapter_id": "bt-adapter1"},
        )
        assert r_scan_ok.status == 202
        scan_id = (await r_scan_ok.json())["scan_id"]
        await client.delete(
            server.make_url(f"/v1/scans/{scan_id}"), headers=headers, ssl=pin
        )

        r_lease_ok = await client.post(
            server.make_url("/v1/leases"),
            headers=headers,
            ssl=pin,
            json={
                "request_id": str(uuid4()),
                "lease_id": str(uuid4()),
                "speaker_id": sid,
                "device_key": dev_key,
                "generation": 2,
                "adapter_id": "bt-adapter1",
                "controller_id": controller_id,
                "bridge_id": bridge_id,
                "purpose": "playback",
                "route_id": route_id,
            },
        )
        assert r_lease_ok.status == 201
        assert len(service.proxy.book.live()) == 1
    finally:
        db.db.execute("PRAGMA query_only=OFF")
        await client.close()
        await server.close()
        db.db.close()


async def test_open_gatt_slots_and_auto_windows(tmp_path):
    from bluadio.ble import BleProxy

    db = Database(tmp_path / "open.sqlite")
    backend = FakeBleBackend()
    backend.supported_scan_modes = lambda aid: ["active", "passive"]
    proxy = BleProxy("demo", db, backend, asyncio.get_running_loop().time)
    aid = "bt-adapter1"
    cfg = {
        "role": "dual",
        "allow_all": True,
        "connect_enabled": True,
        "max_slots": 2,
        "scan_mode": "auto",
    }
    body = {"enabled": True, "adapters": {aid: cfg}}

    def connect(last):
        return proxy.connect(
            {
                "adapter_id": aid,
                "address": f"11:22:33:44:55:{last:02X}",
                "address_type": "random",
                "request_id": str(uuid4()),
            }
        )

    try:
        await proxy.apply_config(body)
        assert backend.scan_starts[-1] == (aid, "passive")
        assert await proxy.active_window({"adapter_id": aid, "duration": 0.02}) == {
            "active": True
        }
        assert backend.scan_starts[-1] == (aid, "active")
        async with asyncio.timeout(1):
            while backend.scan_starts[-1][1] != "passive":
                await asyncio.sleep(0.01)
        await connect(1)
        with pytest.raises(Fault) as exc:
            await connect(1)
        assert exc.value.code == "busy"
        await connect(2)
        assert proxy.state()["adapters"][0]["slots_free"] == 0
        with pytest.raises(Fault) as exc:
            await connect(3)
        assert exc.value.code == "slots_exhausted"
        cfg.update(connect_enabled=False, allow_all=False, scan_mode="active")
        await proxy.apply_config(body)
        assert not proxy.slots
        assert backend.scan_starts[-1] == (aid, "active")
    finally:
        await proxy.stop()
        db.db.close()
