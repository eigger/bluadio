"""Unit and HTTP/WSS tests for Bluetooth device registration (S-D1) and battery (S-D2)."""

import asyncio
import base64
import hashlib
import json
import sqlite3
import ssl
import subprocess
from collections.abc import Callable
from uuid import uuid4

import pytest
from aiohttp import ClientSession, Fingerprint, WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestServer

from bluadio.api import Control
from bluadio.battery import BatteryMonitor
from bluadio.bluez import BATTERY_SERVICE, SINK
from bluadio.ledger import Fault
from bluadio.runtime import Database, Runtime
from bluadio.scans import device_key

SECRET = bytes(range(32))
ADAPTER_ADDR = "02:00:00:00:00:01"
ADAPTER_ID = "bt-" + hashlib.sha256(ADAPTER_ADDR.encode()).hexdigest()[:24]
DEV_ADDR = "02:11:22:33:44:55"
DEV_KEY = device_key(SECRET, DEV_ADDR)
SPK_ADDR = "02:AA:BB:CC:DD:EE"
SPK_KEY = device_key(SECRET, SPK_ADDR)


def _make_ssl(tmp_path):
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
        capture_output=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    pin = Fingerprint(
        hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).digest()
    )
    return ctx, pin


class FakeDeviceRadio:
    """Combined Bluetooth + DeviceBackend fake for S-D1/S-D2 testing."""

    def __init__(self, adapter_id: str = ADAPTER_ID) -> None:
        self.adapter_id = adapter_id
        self.calls: list[tuple] = []
        self.observer: Callable[[dict], None] | None = None
        self.scan_obs: Callable[[dict], None] | None = None
        self.devices: dict[tuple[str, str], dict] = {}
        self.pair_made = True
        self.pair_gate: asyncio.Event | None = None
        self.pair_error: Exception | None = None
        self.inspect_error: Exception | None = None
        self.connect_error: Exception | None = None
        self.disconnect_gate: asyncio.Event | None = None
        self.disconnect_result = True
        self.on_before_disconnect: Callable[[], None] | None = None
        self.on_before_remove: Callable[[], None] | None = None
        self.remove_error: Exception | None = None
        self.connected_audio: dict[tuple[str, str], bool] = {}

    async def adapters(self) -> list[dict]:
        return [
            {
                "adapter_id": self.adapter_id,
                "name": "Fake Adapter",
                "transport": "usb",
                "available": True,
                "capacity": 1,
                "active_speaker_ids": [],
                "error_code": None,
            }
        ]

    async def power(self, adapter: str) -> None:
        self.calls.append(("power", adapter))

    async def bonded(self) -> list[tuple[str, str, str, bool]]:
        return [
            (aid, addr, d.get("name", ""), bool(d.get("connected")))
            for (aid, addr), d in self.devices.items()
            if d.get("paired") and SINK in [u.lower() for u in d.get("uuids", [])]
        ]

    async def bonded_devices(self) -> list[dict]:
        return [
            {
                "adapter_id": aid,
                "address": addr,
                "name": d.get("name", ""),
                "connected": bool(d.get("connected")),
                "uuids": list(d.get("uuids", [])),
                "battery_percentage": d.get("battery_percentage"),
                "battery_source": d.get("battery_source"),
                "battery_available": bool(d.get("battery_available")),
            }
            for (aid, addr), d in self.devices.items()
            if d.get("paired")
        ]

    def linked(self, adapter: str, address: str) -> bool | None:
        d = self.devices.get((adapter, address.upper()))
        if d is None:
            return False
        return bool(d.get("connected"))

    async def scan(
        self,
        adapter: str,
        observe: Callable[[dict], None],
        *,
        include_all: bool = False,
    ) -> None:
        self.calls.append(("scan", adapter, include_all))
        self.scan_obs = observe
        try:
            await asyncio.Event().wait()
        finally:
            self.scan_obs = None

    async def pair(self, adapter: str, address: str, valid: Callable[[], bool]) -> bool:
        self.calls.append(("pair_audio", adapter, address.upper()))
        return self.pair_made

    async def connect(
        self, adapter: str, address: str, valid: Callable[[], bool]
    ) -> None:
        self.calls.append(("connect_audio", adapter, address.upper()))
        d = self.devices.setdefault((adapter, address.upper()), {"paired": True})
        d["connected"] = True

    async def disconnect(self, adapter: str, address: str) -> bool:
        self.calls.append(("disconnect_audio", adapter, address.upper()))
        d = self.devices.get((adapter, address.upper()))
        if d:
            d["connected"] = False
        return True

    async def remove(self, adapter: str, address: str) -> None:
        self.calls.append(("remove_audio", adapter, address.upper()))
        self.devices.pop((adapter, address.upper()), None)

    async def inspect_device(self, adapter_id: str, address: str) -> dict | None:
        self.calls.append(("inspect_device", adapter_id, address.upper()))
        if self.inspect_error is not None:
            raise self.inspect_error
        d = self.devices.get((adapter_id, address.upper()))
        if d is None:
            return None
        return {
            "paired": bool(d.get("paired")),
            "connected": bool(d.get("connected")),
            "name": d.get("name", "Device"),
            "uuids": list(d.get("uuids", [])),
            "battery_percentage": d.get("battery_percentage"),
            "battery_source": d.get("battery_source"),
            "battery_available": bool(d.get("battery_available")),
            "signal_seq": int(d.get("signal_seq", 0)),
        }

    async def pair_device(
        self,
        adapter_id: str,
        address: str,
        valid: Callable[[], bool],
        *,
        can_remove: Callable[[], bool] | None = None,
        on_pin: Callable[[str, int | None], None] | None = None,
    ) -> bool:
        addr = address.upper()
        self.calls.append(("pair_device", adapter_id, addr))
        if self.pair_gate is not None:
            await self.pair_gate.wait()
        if self.pair_error is not None:
            raise self.pair_error
        d = self.devices.setdefault((adapter_id, addr), {})
        if d.get("paired"):
            return False
        d["paired"] = True
        return self.pair_made

    async def connect_device(
        self, adapter_id: str, address: str, valid: Callable[[], bool]
    ) -> None:
        addr = address.upper()
        self.calls.append(("connect_device", adapter_id, addr))
        if self.connect_error is not None:
            raise self.connect_error
        d = self.devices.setdefault((adapter_id, addr), {"paired": True})
        d["connected"] = True

    async def disconnect_device(
        self,
        adapter_id: str,
        address: str,
        *,
        can_disconnect_link: Callable[[], bool],
    ) -> bool:
        addr = address.upper()
        self.calls.append(("disconnect_device", adapter_id, addr))
        if self.on_before_disconnect is not None:
            self.on_before_disconnect()
        if self.disconnect_gate is not None:
            await self.disconnect_gate.wait()
        if not can_disconnect_link():
            self.calls.append(("disconnect_device_blocked", adapter_id, addr))
            return False
        if not self.disconnect_result:
            return False
        d = self.devices.get((adapter_id, addr))
        if d:
            d["connected"] = False
        return True

    async def remove_device(
        self,
        adapter_id: str,
        address: str,
        *,
        can_remove: Callable[[], bool],
    ) -> None:
        addr = address.upper()
        self.calls.append(("remove_device", adapter_id, addr))
        if self.on_before_remove is not None:
            self.on_before_remove()
        if not can_remove():
            raise Fault("shared_device", 409)
        if self.remove_error is not None:
            raise self.remove_error
        self.devices.pop((adapter_id, addr), None)

    def set_device_observer(self, callback: Callable[[dict], None] | None) -> None:
        self.observer = callback

    def device_snapshot(self, adapter_id: str, address: str) -> dict | None:
        d = self.devices.get((adapter_id, address.upper()))
        if d is None:
            return None
        return dict(d)

    async def register_avrcp_player(self, adapter_id: str) -> bool:
        self.calls.append(("register_avrcp_player", adapter_id))
        return True

    async def unregister_avrcp_player(self, adapter_id: str) -> None:
        self.calls.append(("unregister_avrcp_player", adapter_id))

    def avrcp_volume_snapshot(self, adapter_id: str, address: str) -> dict | None:
        return None

    async def close(self) -> None:
        pass


class FakeBle:
    """Minimal BLE proxy stub for shared ownership tests."""

    def __init__(self) -> None:
        self.shared_pairs: set[tuple[str, str]] = set()
        self.enabled = False
        self.clients: dict = {}

    def _session_active(self) -> bool:
        return False

    async def on_session_change(self, *, authorized: bool) -> None:
        pass

    async def revoke(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def pause_for_maintenance(self) -> None:
        pass

    def is_shared(self, adapter: str, address: str) -> bool:
        return (adapter, address.upper()) in self.shared_pairs

    def audio_allowed(self, adapter: str) -> bool:
        return True

    def adapter_role(self, adapter: str) -> str:
        return "dual"

    async def refresh_adapters(self, adapters: dict) -> None:
        pass


async def _enroll(client, server, pin, service):
    body = {
        "code": service.issue(),
        "controller_id": str(uuid4()),
        "device_key_secret": base64.b64encode(SECRET).decode(),
        "media_origins": ["https://ha.example"],
    }
    async with client.post(server.make_url("/v1/enroll"), json=body, ssl=pin) as r:
        assert r.status == 200
        return await r.json(), body["controller_id"]


def _seed_v6_db(path):
    db = sqlite3.connect(path)
    with db:
        db.execute(
            "CREATE TABLE identity (id INTEGER PRIMARY KEY CHECK(id=1), "
            "bridge_id TEXT UNIQUE NOT NULL, fingerprint TEXT, "
            "enabled INTEGER NOT NULL DEFAULT 1, owner_hash TEXT)"
        )
        db.execute(
            "INSERT INTO identity(id, bridge_id, enabled) VALUES(1,?,0)",
            (str(uuid4()),),
        )
        db.execute(
            "CREATE TABLE session(id INTEGER PRIMARY KEY CHECK(id=1),"
            "controller TEXT NOT NULL,secret BLOB NOT NULL,token_hash TEXT NOT NULL,"
            "origins TEXT NOT NULL, updates INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE routes(sid TEXT PRIMARY KEY, device TEXT UNIQUE NOT NULL, "
            "body TEXT NOT NULL, address TEXT NOT NULL, owned INTEGER NOT NULL)"
        )
        db.execute(
            "CREATE TABLE removed(route TEXT PRIMARY KEY,sid TEXT NOT NULL,result TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE generations(device TEXT PRIMARY KEY, high INTEGER NOT NULL)"
        )
        db.execute(
            "CREATE TABLE operations(lid TEXT PRIMARY KEY, address TEXT NOT NULL, "
            "sequence INTEGER NOT NULL, rid TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE leases(id TEXT PRIMARY KEY, status TEXT NOT NULL,body TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE requests(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, "
            "result TEXT NOT NULL, job TEXT UNIQUE)"
        )
        db.execute(
            "CREATE TABLE radio_pending(lid TEXT PRIMARY KEY, boot TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE ble_config(id INTEGER PRIMARY KEY CHECK(id=1), "
            "enabled INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL DEFAULT '{}')"
        )
        db.execute(
            'INSERT INTO ble_config(id,enabled,body) VALUES(1,1,\'{"bt-a":{"role":"dual"}}\')'
        )
        db.execute(
            "CREATE TABLE ble_bonds(adapter TEXT NOT NULL, address TEXT NOT NULL, "
            "PRIMARY KEY(adapter, address))"
        )
        route = {
            "speaker_id": str(uuid4()),
            "device_key": SPK_KEY,
            "route_id": str(uuid4()),
            "adapter_id": ADAPTER_ID,
            "name": "Existing Speaker",
        }
        db.execute(
            "INSERT INTO routes VALUES(?,?,?,?,1)",
            (route["speaker_id"], SPK_KEY, json.dumps(route), SPK_ADDR),
        )
        db.execute("PRAGMA user_version=6")
    db.close()
    path.chmod(0o600)
    return route


def test_db_v6_to_v7_migration_preserves_existing_data(tmp_path):
    path = tmp_path / "v6.sqlite"
    route = _seed_v6_db(path)
    migrated = Database(path)
    try:
        assert migrated.db.execute("PRAGMA user_version").fetchone()[0] == 7
        assert migrated.ble_config() == (True, {"bt-a": {"role": "dual"}})
        row = migrated.db.execute(
            "SELECT sid FROM routes WHERE device=?", (SPK_KEY,)
        ).fetchone()
        assert row and row[0] == route["speaker_id"]
        tables = {
            r[0]
            for r in migrated.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"devices", "device_removed", "device_requests"} <= tables
    finally:
        migrated.db.close()


def test_battery_monitor_strict_epoch_and_zero_percent():
    mon = BatteryMonitor()
    mon.on_connected("d1", "epoch-1")
    first = mon.observe(
        "d1",
        connection_epoch="epoch-1",
        percentage=75,
        source="bluez_battery1",
        available=True,
        signal_seq=1,
    )
    assert first == {
        "percentage": 75,
        "source": "bluez_battery1",
        "available": True,
        "connection_epoch": "epoch-1",
    }
    # Duplicate value returns None
    assert (
        mon.observe(
            "d1",
            connection_epoch="epoch-1",
            percentage=75,
            source="bluez_battery1",
            available=True,
            signal_seq=2,
        )
        is None
    )
    # bool values rejected even though isinstance(True, int)
    assert (
        mon.observe(
            "d1",
            connection_epoch="epoch-1",
            percentage=True,
            source="bluez_battery1",
            available=True,
            signal_seq=3,
        )
        is None
    )
    # Disconnect invalidates reading
    assert mon.on_disconnected("d1") == {
        "percentage": None,
        "source": None,
        "available": False,
        "connection_epoch": None,
    }
    # Reconnect with 0% reading
    mon.on_connected("d1", "epoch-2")
    zero = mon.observe(
        "d1",
        connection_epoch="epoch-2",
        percentage=0,
        source="bluez_battery1",
        available=True,
        signal_seq=5,
    )
    assert zero and zero["percentage"] == 0 and zero["available"] is True
    # Late report from epoch-1 is discarded; 0% preserved
    assert (
        mon.observe(
            "d1",
            connection_epoch="epoch-1",
            percentage=99,
            source="bluez_battery1",
            available=True,
            signal_seq=10,
        )
        is None
    )
    assert mon.get("d1")["percentage"] == 0
    # Stale snapshot below last_seq is ignored
    assert (
        mon.observe(
            "d1",
            connection_epoch="epoch-2",
            percentage=50,
            source="bluez_battery1",
            available=True,
            signal_seq=4,
            from_snapshot=True,
        )
        is None
    )
    assert mon.get("d1")["percentage"] == 0


async def test_devices_capabilities_and_backward_compat(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db_plain = Database(tmp_path / "plain.sqlite")
    svc_plain = Control(Runtime(db_plain, lambda: 100.0))
    db_dev = Database(tmp_path / "dev.sqlite")
    radio = FakeDeviceRadio()
    svc_dev = Control(Runtime(db_dev, lambda: 100.0, radio, None, devices=radio))
    s_plain = TestServer(svc_plain.app())
    s_dev = TestServer(svc_dev.app())
    await s_plain.start_server(ssl=ctx)
    await s_dev.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            # Without devices backend: no capabilities, 404 on /v1/devices
            t1 = (await _enroll(client, s_plain, pin, svc_plain))[0]["token"]
            h1 = {"Authorization": f"Bearer {t1}"}
            st1 = await (
                await client.get(s_plain.make_url("/v1/state"), headers=h1, ssl=pin)
            ).json()
            assert "bluetooth_devices" not in st1["capabilities"]
            assert "battery" not in st1["capabilities"]
            assert (
                await client.get(s_plain.make_url("/v1/devices"), headers=h1, ssl=pin)
            ).status == 404

            # With devices backend: advertises bluetooth_devices and battery
            t2 = (await _enroll(client, s_dev, pin, svc_dev))[0]["token"]
            h2 = {"Authorization": f"Bearer {t2}"}
            st2 = await (
                await client.get(s_dev.make_url("/v1/state"), headers=h2, ssl=pin)
            ).json()
            assert "bluetooth_devices" in st2["capabilities"]
            assert "battery" in st2["capabilities"]
            assert (
                await client.get(s_dev.make_url("/v1/devices"), headers=h2, ssl=pin)
            ).status == 200
            # Unauthorized WSS rejected with 401
            with pytest.raises(WSServerHandshakeError) as exc:
                await client.ws_connect(s_dev.make_url("/v1/devices/events"), ssl=pin)
            assert exc.value.status == 401
    finally:
        await s_plain.close()
        await s_dev.close()
        db_plain.db.close()
        db_dev.db.close()


async def test_device_scan_register_lifecycle_and_privacy(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "dev.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": False,
        "connected": False,
        "name": "BT Sensor",
        "uuids": [BATTERY_SERVICE],
        "battery_percentage": 0,
        "battery_source": "bluez_battery1",
        "battery_available": True,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(Runtime(db, lambda: now[0], radio, None, devices=radio))
    assert svc.proxy is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # Open WSS event stream
            async with client.ws_connect(
                server.make_url("/v1/devices/events"), headers=headers, ssl=pin
            ) as ws:
                snap = await ws.receive_json(timeout=2)
                assert snap["type"] == "device.snapshot"
                assert snap["sequence"] == 1
                assert snap["data"]["devices"] == []
                stream_id = snap["stream_id"]

                # Start general device scan
                r = await client.post(
                    server.make_url("/v1/scans"),
                    json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                    headers=headers,
                    ssl=pin,
                )
                assert r.status == 202
                scan_id = (await r.json())["scan_id"]
                await asyncio.sleep(0.05)
                assert radio.scan_obs is not None
                radio.scan_obs(
                    {
                        "address": DEV_ADDR,
                        "name": "BT Sensor",
                        "sink": False,
                        "audio": False,
                        "uuids": [BATTERY_SERVICE],
                        "battery": True,
                        "rssi": -50,
                    }
                )
                res = await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
                assert len(res["candidates"]) == 1
                cand = res["candidates"][0]
                assert cand["capability"] == "bluetooth_device"
                assert "battery" in cand["detected_capabilities"]
                assert DEV_ADDR not in json.dumps(res)
                # Zero pre-approval Pair/Connect calls
                assert not any(
                    c[0]
                    in ("pair_device", "pair_audio", "connect_device", "connect_audio")
                    for c in radio.calls
                )

                # Register device
                reg_rid = str(uuid4())
                reg_body = {
                    "request_id": reg_rid,
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "enabled_features": ["battery"],
                    "reconnect_policy": "off",
                }
                r = await client.post(
                    server.make_url("/v1/devices"),
                    json=reg_body,
                    headers=headers,
                    ssl=pin,
                )
                assert r.status == 202
                job_id = (await r.json())["job_id"]

                # Retry identical request_id returns same job_id
                r_dup = await client.post(
                    server.make_url("/v1/devices"),
                    json=reg_body,
                    headers=headers,
                    ssl=pin,
                )
                assert r_dup.status == 202
                assert (await r_dup.json())["job_id"] == job_id

                # Conflicting request_id returns 409 request_conflict
                bad = dict(reg_body, reconnect_policy="auto")
                r_bad = await client.post(
                    server.make_url("/v1/devices"),
                    json=bad,
                    headers=headers,
                    ssl=pin,
                )
                assert r_bad.status == 409
                assert (await r_bad.json())["error_code"] == "request_conflict"

                await asyncio.sleep(0.05)
                job = await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{job_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
                assert job["status"] == "succeeded"
                did = job["device_id"]

                # GET /v1/requests/{rid} returns same succeeded result
                req_res = await (
                    await client.get(
                        server.make_url(f"/v1/requests/{reg_rid}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
                assert req_res["status"] == "succeeded"
                assert req_res["device_id"] == did

                # Duplicate device_key rejected with 409 already_registered
                r_exist = await client.post(
                    server.make_url("/v1/devices"),
                    json=dict(reg_body, request_id=str(uuid4())),
                    headers=headers,
                    ssl=pin,
                )
                assert r_exist.status == 409
                assert (await r_exist.json())["error_code"] == "already_registered"

                # Connect device
                r_conn = await client.post(
                    server.make_url(f"/v1/devices/{did}/connect"),
                    json={"request_id": str(uuid4()), "features": ["battery"]},
                    headers=headers,
                    ssl=pin,
                )
                assert r_conn.status == 200
                dev = await r_conn.json()
                assert dev["connected"] is True
                assert dev["connection_epoch"] is not None
                assert DEV_ADDR not in json.dumps(dev)
                ep1 = dev["connection_epoch"]

                ev_conn = await ws.receive_json(timeout=2)
                assert ev_conn["stream_id"] == stream_id
                assert ev_conn["sequence"] == 2
                assert ev_conn["type"] == "device.connected"

                # Live battery 0% preserved
                assert radio.observer is not None
                radio.observer(
                    {
                        "type": "battery_changed",
                        "adapter_id": ADAPTER_ID,
                        "address": DEV_ADDR,
                        "percentage": 0,
                        "source": "bluez_battery1",
                        "available": True,
                        "signal_seq": 5,
                    }
                )
                ev_bat = await ws.receive_json(timeout=2)
                assert ev_bat["type"] == "battery.changed"
                assert ev_bat["data"]["percentage"] == 0
                assert ev_bat["data"]["available"] is True

                # Delayed report from earlier epoch discarded; 0% preserved
                assert svc.devices is not None
                assert (
                    svc.devices.observe_battery_report(
                        did,
                        connection_epoch="old-epoch",
                        percentage=99,
                        source="bluez_battery1",
                        available=True,
                        signal_seq=99,
                    )
                    is None
                )
                assert svc.devices.get_device(did)["battery"]["percentage"] == 0

                # Config update & stale revision
                cfg_rid = str(uuid4())
                cfg_body = {
                    "request_id": cfg_rid,
                    "config_revision": 2,
                    "enabled_features": ["battery"],
                    "reconnect_policy": "auto",
                }
                r_cfg = await client.put(
                    server.make_url(f"/v1/devices/{did}/config"),
                    json=cfg_body,
                    headers=headers,
                    ssl=pin,
                )
                assert r_cfg.status == 200
                ev_cap = await ws.receive_json(timeout=2)
                assert ev_cap["type"] == "device.capabilities_changed"
                assert ev_cap["data"]["config_revision"] == 2

                # Same revision + same body is idempotent
                r_cfg_same = await client.put(
                    server.make_url(f"/v1/devices/{did}/config"),
                    json=dict(cfg_body, request_id=str(uuid4())),
                    headers=headers,
                    ssl=pin,
                )
                assert r_cfg_same.status == 200

                # Older revision rejected
                r_stale = await client.put(
                    server.make_url(f"/v1/devices/{did}/config"),
                    json=dict(cfg_body, request_id=str(uuid4()), config_revision=1),
                    headers=headers,
                    ssl=pin,
                )
                assert r_stale.status == 409
                assert (await r_stale.json())["error_code"] == "stale_revision"

                # Unsupported feature rejected
                r_unsup = await client.put(
                    server.make_url(f"/v1/devices/{did}/config"),
                    json=dict(
                        cfg_body,
                        request_id=str(uuid4()),
                        config_revision=3,
                        enabled_features=["unknown_feature"],
                    ),
                    headers=headers,
                    ssl=pin,
                )
                assert r_unsup.status == 409
                assert (await r_unsup.json())["error_code"] == "unsupported_feature"

                # Disconnect invalidates battery and connection_epoch
                r_disc = await client.post(
                    server.make_url(f"/v1/devices/{did}/disconnect"),
                    json={"request_id": str(uuid4())},
                    headers=headers,
                    ssl=pin,
                )
                assert r_disc.status == 200
                d_after = await r_disc.json()
                assert d_after["connected"] is False
                assert d_after["connection_epoch"] is None
                assert d_after["battery"]["available"] is False
                assert d_after["battery"]["percentage"] is None

                ev_disc = await ws.receive_json(timeout=2)
                assert ev_disc["type"] == "device.disconnected"
                assert ev_disc["data"]["connection_epoch"] == ep1
                ev_bat_off = await ws.receive_json(timeout=2)
                assert ev_bat_off["type"] == "battery.changed"
                assert ev_bat_off["data"]["available"] is False

                # Revoking session closes WSS with 1008
                await svc.revoke()
                msg = await ws.receive(timeout=2)
                assert msg.type == WSMsgType.CLOSE
                assert msg.data == 1008

            # After re-enroll, pending registration becomes unknown across restart
            db.db.execute(
                "INSERT INTO device_requests VALUES(?,?,?,?)",
                (
                    str(uuid4()),
                    "fp",
                    json.dumps(
                        {
                            "kind": "device_registration",
                            "status": "pending",
                            "error_code": None,
                        }
                    ),
                    str(uuid4()),
                ),
            )
            db.db.commit()
            svc2 = Control(Runtime(db, lambda: now[0], radio, None, devices=radio))
            assert svc2.devices is not None
            pending_rows = db.db.execute(
                "SELECT result FROM device_requests"
            ).fetchall()
            statuses = [json.loads(r[0])["status"] for r in pending_rows]
            assert "unknown" in statuses
    finally:
        await server.close()
        db.db.close()


async def test_shared_ownership_and_race_protections(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "shared.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, SPK_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Living Speaker",
        "uuids": [SINK, BATTERY_SERVICE],
        "battery_percentage": 60,
        "battery_source": "bluez_battery1",
        "battery_available": True,
        "signal_seq": 1,
    }
    spk_id = str(uuid4())
    route_id = str(uuid4())
    route = {
        "adapter_id": ADAPTER_ID,
        "device_key": SPK_KEY,
        "speaker_id": spk_id,
        "route_id": route_id,
        "bond_state": "paired",
        "name_revision": 1,
        "device_name": "Living Speaker",
        "display_name": None,
        "name": "Living Speaker",
        "connection": "connected",
        "keep_connected": False,
        "playback": "idle",
        "volume": 0.5,
        "muted": False,
        "error_code": None,
        "lease_id": None,
        "generation": None,
        "command_seq": None,
    }
    with db.db:
        db.db.execute(
            "INSERT INTO routes VALUES(?,?,?,?,1)",
            (spk_id, SPK_KEY, json.dumps(route), SPK_ADDR),
        )
    now = [100.0]
    svc = Control(
        Runtime(
            db,
            lambda: now[0],
            radio,
            None,
            quiet=lambda _a, _addr: True,
            devices=radio,
        )
    )
    fake_ble = FakeBle()
    svc.ble = fake_ble  # type: ignore[assignment]
    assert svc.proxy is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok, controller_id = await _enroll(client, server, pin, svc)
            tok = tok["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # Attach device to existing speaker_id (reuses existing bond, no new bond created)
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "device_key": SPK_KEY,
                    "adapter_id": ADAPTER_ID,
                    "speaker_id": spk_id,
                    "enabled_features": ["battery"],
                },
                headers=headers,
                ssl=pin,
            )
            assert r_reg.status == 202
            job_id = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            job = await (
                await client.get(
                    server.make_url(f"/v1/pairings/{job_id}"),
                    headers=headers,
                    ssl=pin,
                )
            ).json()
            assert job["status"] == "succeeded"
            did = job["device_id"]
            assert job["speaker_id"] == spk_id

            # Passive battery observation alone does NOT block idle speaker disconnect
            assert svc.devices is not None
            assert svc.devices.is_link_held(ADAPTER_ID, SPK_ADDR) is False
            assert svc.proxy.unwanted(ADAPTER_ID, SPK_ADDR) is True

            # Active explicit device connect DOES block idle speaker disconnect
            r_c = await client.post(
                server.make_url(f"/v1/devices/{did}/connect"),
                json={"request_id": str(uuid4()), "features": ["battery"]},
                headers=headers,
                ssl=pin,
            )
            assert r_c.status == 200
            assert svc.devices.is_link_held(ADAPTER_ID, SPK_ADDR) is True
            assert svc.proxy.unwanted(ADAPTER_ID, SPK_ADDR) is False

            # Requesting audio_output only on /connect directs caller to lease API
            r_lease_hint = await client.post(
                server.make_url(f"/v1/devices/{did}/connect"),
                json={"request_id": str(uuid4()), "features": ["audio_output"]},
                headers=headers,
                ssl=pin,
            )
            assert r_lease_hint.status == 409
            assert (await r_lease_hint.json())["error_code"] == "use_speaker_lease"

            # Active audio lease blocks device disconnect (device_in_use)
            lease_id = str(uuid4())
            r_lease = await client.post(
                server.make_url("/v1/leases"),
                json={
                    "request_id": str(uuid4()),
                    "lease_id": lease_id,
                    "speaker_id": spk_id,
                    "device_key": SPK_KEY,
                    "generation": 1,
                    "adapter_id": ADAPTER_ID,
                    "controller_id": controller_id,
                    "bridge_id": db.identity(),
                    "purpose": "playback",
                    "route_id": route_id,
                },
                headers=headers,
                ssl=pin,
            )
            assert r_lease.status == 201
            r_disc_blocked = await client.post(
                server.make_url(f"/v1/devices/{did}/disconnect"),
                json={"request_id": str(uuid4())},
                headers=headers,
                ssl=pin,
            )
            assert r_disc_blocked.status == 409
            assert (await r_disc_blocked.json())["error_code"] == "device_in_use"
            assert not any(c[0] == "disconnect_device" for c in radio.calls)

            # Release audio lease, then test race where BLE grabs link during disconnect wait
            await client.delete(
                server.make_url(f"/v1/leases/{lease_id}"),
                params={"device_key": SPK_KEY, "generation": "1"},
                headers=headers,
                ssl=pin,
            )
            await asyncio.sleep(0.05)

            def grab_ble():
                fake_ble.shared_pairs.add((ADAPTER_ID, SPK_ADDR))

            radio.on_before_disconnect = grab_ble
            r_disc_race = await client.post(
                server.make_url(f"/v1/devices/{did}/disconnect"),
                json={"request_id": str(uuid4())},
                headers=headers,
                ssl=pin,
            )
            assert r_disc_race.status == 409
            assert (await r_disc_race.json())["error_code"] == "device_in_use"
            assert (
                "disconnect_device_blocked",
                ADAPTER_ID,
                SPK_ADDR,
            ) in radio.calls
            fake_ble.shared_pairs.clear()
            radio.on_before_disconnect = None

            # DELETE /v1/devices/{id} without confirm_shared rejected when speaker route exists
            r_del_no = await client.delete(
                server.make_url(f"/v1/devices/{did}"),
                headers=headers,
                ssl=pin,
            )
            assert r_del_no.status == 409
            assert (await r_del_no.json())["error_code"] == "shared_device"

            # Speaker delete with unpair=true preserves shared bond while device exists
            r_spk_del = await client.delete(
                server.make_url(f"/v1/speakers/{spk_id}?unpair=true"),
                headers={**headers, "If-Match": f'"{route_id}"'},
                ssl=pin,
            )
            assert r_spk_del.status == 200
            assert (await r_spk_del.json())["unpair_status"] == "shared_preserved"
            assert not any(c[0] == "remove_audio" for c in radio.calls)

            # Now speaker route is gone and owned=False, so unpair_status is not_owned
            # (does not falsely claim shared_preserved or call remove_device).
            r_del_ok = await client.delete(
                server.make_url(f"/v1/devices/{did}?unpair=true"),
                headers=headers,
                ssl=pin,
            )
            assert r_del_ok.status == 200
            assert (await r_del_ok.json())["unpair_status"] == "not_owned"
            assert not any(c[0] == "remove_device" for c in radio.calls)
    finally:
        await server.close()
        db.db.close()


async def test_reconnect_defer_cancel_flapping_and_lookup_failure(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "rc.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": False,
        "name": "Keypad",
        "uuids": [BATTERY_SERVICE],
        "battery_percentage": None,
        "battery_source": None,
        "battery_available": False,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(Runtime(db, lambda: now[0], radio, None, devices=radio))
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # Scan and register device with auto reconnect
            r = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r.json())["scan_id"]
            await asyncio.sleep(0.05)
            assert radio.scan_obs is not None
            radio.scan_obs(
                {
                    "address": DEV_ADDR,
                    "name": "New Dev",
                    "sink": False,
                    "audio": False,
                    "uuids": [BATTERY_SERVICE],
                    "battery": False,
                    "rssi": -55,
                }
            )
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "enabled_features": ["battery"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            job_id = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{job_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]

            # 1. Adapter busy defers reconnect without calling connect_device
            svc.proxy.local.add(ADAPTER_ID)
            r_auto = await client.put(
                server.make_url(f"/v1/devices/{did}/config"),
                json={
                    "request_id": str(uuid4()),
                    "config_revision": 2,
                    "enabled_features": ["battery"],
                    "reconnect_policy": "auto",
                },
                headers=headers,
                ssl=pin,
            )
            assert r_auto.status == 200
            svc.devices.tick()
            await asyncio.sleep(0.05)
            assert svc.devices.get_device(did)["reconnect_state"] == "deferred_busy"
            assert not any(c[0] == "connect_device" for c in radio.calls)

            # Once adapter is free, reconnect proceeds
            svc.proxy.local.discard(ADAPTER_ID)
            svc.devices.tick()
            await asyncio.sleep(0.05)
            assert svc.devices.get_device(did)["connected"] is True
            assert svc.devices.get_device(did)["reconnect_state"] == "idle"

            # 2. BlueZ lookup failure keeps paired=True (never False)
            radio.inspect_error = Fault("adapter_unavailable", 409)
            await svc.devices.sync()
            assert svc.devices.get_device(did)["paired"] is True
            radio.inspect_error = None

            # 3. User disconnect cancels reconnect and prevents auto-reconnect
            await client.post(
                server.make_url(f"/v1/devices/{did}/disconnect"),
                json={"request_id": str(uuid4())},
                headers=headers,
                ssl=pin,
            )
            connect_calls_before = sum(
                1 for c in radio.calls if c[0] == "connect_device"
            )
            now[0] += 120.0
            svc.devices.tick()
            await asyncio.sleep(0.05)
            assert (
                sum(1 for c in radio.calls if c[0] == "connect_device")
                == connect_calls_before
            )

            # 4. Repeated short-window disconnects trigger flapping pause
            await client.post(
                server.make_url(f"/v1/devices/{did}/connect"),
                json={"request_id": str(uuid4())},
                headers=headers,
                ssl=pin,
            )
            assert radio.observer is not None
            for _ in range(3):
                radio.observer(
                    {
                        "type": "device_changed",
                        "adapter_id": ADAPTER_ID,
                        "address": DEV_ADDR,
                        "paired": True,
                        "connected": False,
                        "uuids": [BATTERY_SERVICE],
                        "signal_seq": 10,
                    }
                )
                radio.observer(
                    {
                        "type": "device_changed",
                        "adapter_id": ADAPTER_ID,
                        "address": DEV_ADDR,
                        "paired": True,
                        "connected": True,
                        "uuids": [BATTERY_SERVICE],
                        "signal_seq": 11,
                    }
                )
                now[0] += 5.0
            radio.observer(
                {
                    "type": "device_changed",
                    "adapter_id": ADAPTER_ID,
                    "address": DEV_ADDR,
                    "paired": True,
                    "connected": False,
                    "uuids": [BATTERY_SERVICE],
                    "signal_seq": 12,
                }
            )
            assert svc.devices.get_device(did)["reconnect_state"] == "paused_flapping"
            connect_calls_flapped = sum(
                1 for c in radio.calls if c[0] == "connect_device"
            )
            now[0] += 120.0
            svc.devices.tick()
            await asyncio.sleep(0.05)
            assert (
                sum(1 for c in radio.calls if c[0] == "connect_device")
                == connect_calls_flapped
            )
    finally:
        await server.close()
        db.db.close()


async def test_config_storage_error_fails_closed(tmp_path, monkeypatch):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "cfg_err.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": False,
        "name": "Dev",
        "uuids": [BATTERY_SERVICE],
        "battery_available": False,
        "signal_seq": 1,
    }
    svc = Control(Runtime(db, lambda: 100.0, radio, None, devices=radio))
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}
            r = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r.json())["scan_id"]
            await asyncio.sleep(0.05)
            assert radio.scan_obs is not None
            radio.scan_obs(
                {
                    "address": DEV_ADDR,
                    "name": "New Dev",
                    "sink": False,
                    "audio": False,
                    "uuids": [BATTERY_SERVICE],
                    "battery": False,
                    "rssi": -55,
                }
            )
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                },
                headers=headers,
                ssl=pin,
            )
            job_id = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{job_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]

            def fail_record(*_a, **_kw):
                raise sqlite3.OperationalError("disk full")

            monkeypatch.setattr(svc.devices, "_record_request", fail_record)
            r_err = await client.put(
                server.make_url(f"/v1/devices/{did}/config"),
                json={
                    "request_id": str(uuid4()),
                    "config_revision": 2,
                    "enabled_features": [],
                    "reconnect_policy": "auto",
                },
                headers=headers,
                ssl=pin,
            )
            assert r_err.status == 503
            payload = await r_err.json()
            assert payload["error_code"] == "storage_error"
            assert payload["retryable"] is True
            # In-memory state was NOT mutated
            dev = svc.devices.get_device(did)
            assert dev["config_revision"] == 1
            assert dev["reconnect_policy"] == "off"
            assert dev["enabled_features"] == ["battery"]
    finally:
        await server.close()
        db.db.close()


async def test_cancel_registration_removes_only_new_bond(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "cancel.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": False,
        "connected": False,
        "name": "New Dev",
        "uuids": [BATTERY_SERVICE],
        "battery_available": False,
        "signal_seq": 1,
    }
    radio.pair_gate = asyncio.Event()
    svc = Control(Runtime(db, lambda: 100.0, radio, None, devices=radio))
    assert svc.proxy is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}
            r = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r.json())["scan_id"]
            await asyncio.sleep(0.05)
            assert radio.scan_obs is not None
            radio.scan_obs(
                {
                    "address": DEV_ADDR,
                    "name": "New Dev",
                    "sink": False,
                    "audio": False,
                    "uuids": [BATTERY_SERVICE],
                    "battery": False,
                    "rssi": -55,
                }
            )
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                },
                headers=headers,
                ssl=pin,
            )
            job_id = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            # P1-2 (2nd review): POST /v1/leases rejected while registration is in flight
            r_inf_lease = await client.post(
                server.make_url("/v1/leases"),
                json={
                    "request_id": str(uuid4()),
                    "lease_id": str(uuid4()),
                    "speaker_id": str(uuid4()),
                    "device_key": SPK_KEY,
                    "generation": 1,
                    "adapter_id": ADAPTER_ID,
                    "controller_id": str(uuid4()),
                    "bridge_id": db.identity(),
                    "purpose": "pair",
                },
                headers=headers,
                ssl=pin,
            )
            assert r_inf_lease.status == 409
            assert (await r_inf_lease.json())["error_code"] == "busy"
            r_cancel = await client.delete(
                server.make_url(f"/v1/pairings/{job_id}"),
                headers=headers,
                ssl=pin,
            )
            assert r_cancel.status == 200
            assert (await r_cancel.json())["status"] == "cancelled"
            # pair_device did not finish creating bond, so no stray remove_device call
            assert not any(c[0] == "remove_device" for c in radio.calls)

            # Now simulate failure after bond created (made=True) -> bond cleaned up
            radio.pair_gate = None
            radio.pair_made = True
            radio.inspect_error = Fault("adapter_unavailable", 409)
            r_reg2 = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                },
                headers=headers,
                ssl=pin,
            )
            job_id2 = (await r_reg2.json())["job_id"]
            await asyncio.sleep(0.05)
            j2 = await (
                await client.get(
                    server.make_url(f"/v1/pairings/{job_id2}"),
                    headers=headers,
                    ssl=pin,
                )
            ).json()
            assert j2["status"] == "failed"
            assert ("remove_device", ADAPTER_ID, DEV_ADDR) in radio.calls
            radio.calls.clear()

            # Existing bond (made=False) MUST NOT be removed on failure
            radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
                "paired": True,
                "connected": False,
                "name": "Existing Dev",
                "uuids": [BATTERY_SERVICE],
                "battery_available": False,
                "signal_seq": 1,
            }
            r_reg3 = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                },
                headers=headers,
                ssl=pin,
            )
            job_id3 = (await r_reg3.json())["job_id"]
            await asyncio.sleep(0.05)
            j3 = await (
                await client.get(
                    server.make_url(f"/v1/pairings/{job_id3}"),
                    headers=headers,
                    ssl=pin,
                )
            ).json()
            assert j3["status"] == "failed"
            assert not any(c[0] == "remove_device" for c in radio.calls)
    finally:
        await server.close()
        db.db.close()


async def test_review_p1_shared_drain_and_ownership_races(tmp_path):
    from bluadio.local import Local

    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "p1_shared.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, SPK_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Multi Speaker",
        "uuids": [SINK, BATTERY_SERVICE],
        "battery_percentage": 55,
        "battery_source": "bluez_battery1",
        "battery_available": True,
        "signal_seq": 1,
    }
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": False,
        "name": "Other Dev",
        "uuids": [BATTERY_SERVICE],
        "battery_available": False,
        "signal_seq": 1,
    }
    spk_id = str(uuid4())
    route_id = str(uuid4())
    route = {
        "adapter_id": ADAPTER_ID,
        "device_key": SPK_KEY,
        "speaker_id": spk_id,
        "route_id": route_id,
        "bond_state": "paired",
        "name_revision": 1,
        "device_name": "Multi Speaker",
        "display_name": None,
        "name": "Multi Speaker",
        "connection": "connected",
        "keep_connected": False,
        "playback": "idle",
        "volume": 0.5,
        "muted": False,
        "error_code": None,
        "lease_id": None,
        "generation": None,
        "command_seq": None,
    }
    with db.db:
        db.db.execute(
            "INSERT INTO routes VALUES(?,?,?,?,1)",
            (spk_id, SPK_KEY, json.dumps(route), SPK_ADDR),
        )
    now = [100.0]
    svc = Control(Runtime(db, lambda: now[0], radio, None, devices=radio))
    fake_ble = FakeBle()
    svc.ble = fake_ble  # type: ignore[assignment]
    # Simulate multi-profile BlueZ.disconnect behavior when shared is True.
    radio.last_shared_profile_released = set()

    async def shared_disconnect(adapter: str, address: str) -> bool:
        radio.calls.append(("disconnect_audio", adapter, address.upper()))
        if svc._is_link_shared(adapter, address):
            radio.last_shared_profile_released.add((adapter, address.upper()))
            return False
        return True

    radio.disconnect = shared_disconnect  # type: ignore[method-assign]
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok_data, controller_id = await _enroll(client, server, pin, svc)
            headers = {"Authorization": f"Bearer {tok_data['token']}"}

            # Attach device and hold link explicitly.
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "device_key": SPK_KEY,
                    "adapter_id": ADAPTER_ID,
                    "speaker_id": spk_id,
                    "enabled_features": ["battery"],
                },
                headers=headers,
                ssl=pin,
            )
            jid = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{jid}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]
            r_conn = await client.post(
                server.make_url(f"/v1/devices/{did}/connect"),
                json={"request_id": str(uuid4()), "features": ["battery"]},
                headers=headers,
                ssl=pin,
            )
            assert r_conn.status == 200

            # P1-1: Audio lease acquires, records operation, and drains to released
            # even though radio.disconnect() returned False due to shared link.
            lid = str(uuid4())
            r_lease = await client.post(
                server.make_url("/v1/leases"),
                json={
                    "request_id": str(uuid4()),
                    "lease_id": lid,
                    "speaker_id": spk_id,
                    "device_key": SPK_KEY,
                    "generation": 1,
                    "adapter_id": ADAPTER_ID,
                    "controller_id": controller_id,
                    "bridge_id": db.identity(),
                    "purpose": "playback",
                    "route_id": route_id,
                },
                headers=headers,
                ssl=pin,
            )
            assert r_lease.status == 201
            with db.db:
                db.db.execute(
                    "INSERT INTO operations VALUES(?,?,1,?)",
                    (lid, SPK_ADDR, str(uuid4())),
                )
            # P1-2: POST /v1/devices rejected with 409 busy during active audio lease
            r_busy = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "speaker_id": str(uuid4()),
                },
                headers=headers,
                ssl=pin,
            )
            assert r_busy.status == 409
            assert (await r_busy.json())["error_code"] == "busy"

            r_rel = await client.delete(
                server.make_url(f"/v1/leases/{lid}"),
                params={"device_key": SPK_KEY, "generation": "1"},
                headers=headers,
                ssl=pin,
            )
            assert r_rel.status == 200
            rel_body = await r_rel.json()
            assert rel_body["status"] == "released"
            assert rel_body["termination_confirmed"] is True

            # P1-2: In-flight pair lease in operations (no routes row) blocks disconnect/delete
            pair_lid = str(uuid4())
            pair_spk = str(uuid4())
            with db.db:
                db.db.execute(
                    "INSERT INTO leases VALUES(?,?,?)",
                    (
                        pair_lid,
                        "active",
                        json.dumps(
                            {
                                "lease_id": pair_lid,
                                "adapter_id": ADAPTER_ID,
                                "speaker_id": pair_spk,
                                "device_key": DEV_KEY,
                                "generation": 1,
                                "purpose": "pair",
                            }
                        ),
                    ),
                )
                db.db.execute(
                    "INSERT INTO operations VALUES(?,?,0,?)",
                    (pair_lid, SPK_ADDR, str(uuid4())),
                )
            assert "audio_output" in (
                svc._external_bond_users(ADAPTER_ID, SPK_ADDR) or set()
            )
            assert "audio_output" in (
                svc._external_link_users(ADAPTER_ID, SPK_ADDR) or set()
            )
            with db.db:
                db.db.execute("DELETE FROM operations WHERE lid=?", (pair_lid,))
                db.db.execute("DELETE FROM leases WHERE id=?", (pair_lid,))

            # P1-2: Local terminal playback blocks disconnect
            svc.proxy.local.add(ADAPTER_ID)
            assert "local_audio" in (
                svc._external_link_users(ADAPTER_ID, SPK_ADDR) or set()
            )
            svc.proxy.local.discard(ADAPTER_ID)

            # P3: Local.remove() refuses bond registered in devices table
            local = Local(svc.proxy)
            local.known = (
                lambda: asyncio.sleep(  # type: ignore[method-assign]
                    0,
                    result=[
                        {
                            "adapter": ADAPTER_ID,
                            "address": SPK_ADDR,
                            "id": SPK_ADDR[-5:],
                            "name": "Multi Speaker",
                            "connected": True,
                            "home_assistant": None,
                        }
                    ],
                )
            )
            with pytest.raises(Fault) as exc_local:
                await local.remove(SPK_ADDR[-5:], lambda **_: None)
            assert exc_local.value.code == "registered"

            # P1-2: Proxy.delete(unpair=True) catches shared_device race gracefully
            await client.delete(
                server.make_url(f"/v1/devices/{did}?confirm_shared=true"),
                headers=headers,
                ssl=pin,
            )

            async def raise_shared(a: str, addr: str) -> None:
                raise Fault("shared_device", 409)

            radio.remove = raise_shared  # type: ignore[method-assign]
            res_del = await svc.proxy.delete(spk_id, route_id, True)
            assert res_del["unpair_status"] == "shared_preserved"
    finally:
        await server.close()
        db.db.close()


async def test_review_p1_session_revocation_and_idempotency(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "p1_sess.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": False,
        "name": "Sess Dev",
        "uuids": [BATTERY_SERVICE],
        "battery_available": False,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(Runtime(db, lambda: now[0], radio, None, devices=radio))
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok1 = (await _enroll(client, server, pin, svc))[0]["token"]
            h1 = {"Authorization": f"Bearer {tok1}"}

            # Register device
            r_scan = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=h1,
                ssl=pin,
            )
            scan_id = (await r_scan.json())["scan_id"]
            await asyncio.sleep(0.05)
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=h1,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                },
                headers=h1,
                ssl=pin,
            )
            jid = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{jid}"),
                        headers=h1,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]

            # P1-4: Concurrent identical request_id coalesces on connect
            started = asyncio.Event()
            release = asyncio.Event()
            orig_connect = radio.connect_device

            async def slow_connect(a, addr, valid):
                started.set()
                await release.wait()
                await orig_connect(a, addr, valid)

            radio.connect_device = slow_connect  # type: ignore[method-assign]
            dup_rid = str(uuid4())
            c1 = asyncio.create_task(
                client.post(
                    server.make_url(f"/v1/devices/{did}/connect"),
                    json={"request_id": dup_rid, "features": ["battery"]},
                    headers=h1,
                    ssl=pin,
                )
            )
            await started.wait()
            c2 = asyncio.create_task(
                client.post(
                    server.make_url(f"/v1/devices/{did}/connect"),
                    json={"request_id": dup_rid, "features": ["battery"]},
                    headers=h1,
                    ssl=pin,
                )
            )
            await asyncio.sleep(0.05)
            assert not c2.done()
            release.set()
            r1, r2 = await asyncio.gather(c1, c2)
            assert r1.status == 200 and r2.status == 200
            assert (await r1.json())["connected"] is True
            assert (await r2.json())["connected"] is True

            # P1-4: Unknown request_id returns 409 outcome_unknown
            unk_rid = str(uuid4())
            unk_body = {"request_id": unk_rid, "features": ["battery"]}
            from bluadio.ledger import signature

            with db.db:
                db.db.execute(
                    "INSERT INTO device_requests VALUES(?,?,?,NULL)",
                    (
                        unk_rid,
                        signature({"connect_device": did, "body": unk_body}),
                        json.dumps(
                            {
                                "kind": "device_connect",
                                "status": "unknown",
                                "error_code": None,
                            }
                        ),
                    ),
                )
            r_unk = await client.post(
                server.make_url(f"/v1/devices/{did}/connect"),
                json=unk_body,
                headers=h1,
                ssl=pin,
            )
            assert r_unk.status == 409
            assert (await r_unk.json())["error_code"] == "outcome_unknown"

            # P3: Cross-table request_id collision returns 409 request_conflict
            audio_rid = str(uuid4())
            with db.db:
                db.db.execute(
                    "INSERT INTO requests VALUES(?,?,?,NULL)",
                    (
                        audio_rid,
                        "audio-fp",
                        json.dumps(
                            {
                                "kind": "command",
                                "status": "succeeded",
                                "error_code": None,
                            }
                        ),
                    ),
                )
            r_cross = await client.post(
                server.make_url(f"/v1/devices/{did}/connect"),
                json={"request_id": audio_rid, "features": ["battery"]},
                headers=h1,
                ssl=pin,
            )
            assert r_cross.status == 409
            assert (await r_cross.json())["error_code"] == "request_conflict"

            # P1-3: Revoking session during in-flight connect returns 401 and clears explicit_hold
            started.clear()
            release.clear()
            await client.post(
                server.make_url(f"/v1/devices/{did}/disconnect"),
                json={"request_id": str(uuid4())},
                headers=h1,
                ssl=pin,
            )
            in_flight = asyncio.create_task(
                client.post(
                    server.make_url(f"/v1/devices/{did}/connect"),
                    json={"request_id": str(uuid4()), "features": ["battery"]},
                    headers=h1,
                    ssl=pin,
                )
            )
            from aiohttp import ClientError

            await started.wait()
            await svc.revoke()
            release.set()
            try:
                r_rev = await in_flight
                assert r_rev.status in (401, 409)
            except ClientError:
                pass
            assert svc.devices.is_link_held(ADAPTER_ID, DEV_ADDR) is False
    finally:
        await server.close()
        db.db.close()


async def test_review_p1_reconnect_battery_and_p2_checks(tmp_path):
    from bluadio.update import fit

    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "p1_misc.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": False,
        "name": "Misc Dev",
        "uuids": [SINK, BATTERY_SERVICE],
        "battery_available": False,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(Runtime(db, lambda: now[0], radio, None, devices=radio))
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # Register device with audio_output + battery and auto reconnect
            r_scan = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r_scan.json())["scan_id"]
            await asyncio.sleep(0.05)
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "enabled_features": ["audio_output", "battery"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            jid = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{jid}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]

            # P2-9: ["audio_output", "battery"] rejected with use_speaker_lease
            r_ao = await client.post(
                server.make_url(f"/v1/devices/{did}/connect"),
                json={
                    "request_id": str(uuid4()),
                    "features": ["audio_output", "battery"],
                },
                headers=headers,
                ssl=pin,
            )
            assert r_ao.status == 409
            assert (await r_ao.json())["error_code"] == "use_speaker_lease"

            # P1-6: BatteryMonitor rejects observation on never-connected device
            mon = BatteryMonitor()
            assert (
                mon.observe(
                    "unseen",
                    connection_epoch="old-epoch",
                    percentage=50,
                    source="bluez_battery1",
                    available=True,
                    signal_seq=1,
                )
                is None
            )
            assert (
                svc.devices.observe_battery_report(
                    did,
                    connection_epoch="old-epoch",
                    percentage=50,
                    source="bluez_battery1",
                    available=True,
                    signal_seq=1,
                )
                is None
            )

            # P2-13: Same-revision no-op config records request_id
            noop_rid = str(uuid4())
            r_noop = await client.put(
                server.make_url(f"/v1/devices/{did}/config"),
                json={
                    "request_id": noop_rid,
                    "config_revision": 1,
                    "enabled_features": ["audio_output", "battery"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            assert r_noop.status == 200
            r_req = await client.get(
                server.make_url(f"/v1/requests/{noop_rid}"),
                headers=headers,
                ssl=pin,
            )
            assert r_req.status == 200
            assert (await r_req.json())["status"] == "succeeded"

            # P1-5: Backoff timer preserved across brief deferred_busy
            rec = svc.devices._records[did]
            rec.reconnect_policy = "auto"
            rec.reconnect_state = "scheduled"
            rec.reconnect_failures = 2
            rec.next_attempt_at = now[0] + 20.0
            svc.proxy.local.add(ADAPTER_ID)
            svc.devices.tick()
            assert rec.reconnect_state == "deferred_busy"
            svc.proxy.local.discard(ADAPTER_ID)
            svc.devices.tick()
            assert rec.reconnect_state == "scheduled"
            assert rec.next_attempt_at == now[0] + 20.0
            assert not any(c[0] == "connect_device" for c in radio.calls)

            # P1-5: tick() with no session spawns 0 tasks
            saved_session = svc.session
            svc.session = None
            now[0] += 30.0
            svc.devices.tick()
            assert not svc.devices._reconnect_tasks
            rec.reconnect_policy = "off"
            svc.session = saved_session

            # P2-7: Contract fixture key parity
            from pathlib import Path

            fixture = json.loads(Path("tests/fixtures/v1.json").read_text())
            dev_payload = svc.devices.get_device(did)
            fx_dev = fixture["devices"]["http"]["GET /v1/devices/{device_id}"][
                "response"
            ]
            assert set(dev_payload.keys()) == set(fx_dev.keys())
            assert set(dev_payload["battery"].keys()) == set(fx_dev["battery"].keys())
            assert set(dev_payload["profiles"].keys()) == set(fx_dev["profiles"].keys())

            # P2-14: pair_device TimeoutError quarantines adapter until bluez_restarted
            radio.pair_error = TimeoutError("stuck")
            radio.devices[(ADAPTER_ID, SPK_ADDR)] = {
                "paired": False,
                "connected": False,
                "name": "Stuck",
                "uuids": [BATTERY_SERVICE],
                "battery_available": False,
                "signal_seq": 1,
            }
            r_sc2 = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            sc2 = (await r_sc2.json())["scan_id"]
            await asyncio.sleep(0.05)
            assert radio.scan_obs is not None
            radio.scan_obs(
                {
                    "address": SPK_ADDR,
                    "name": "Stuck",
                    "sink": False,
                    "audio": False,
                    "uuids": [BATTERY_SERVICE],
                    "rssi": -50,
                }
            )
            cands2 = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{sc2}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"]
            cand_stuck = next(c for c in cands2 if c["device_key"] == SPK_KEY)
            r_stuck = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": sc2,
                    "candidate_id": cand_stuck["candidate_id"],
                    "device_key": SPK_KEY,
                    "adapter_id": ADAPTER_ID,
                },
                headers=headers,
                ssl=pin,
            )
            j_stuck = (await r_stuck.json())["job_id"]
            await asyncio.sleep(0.05)
            res_stuck = await (
                await client.get(
                    server.make_url(f"/v1/pairings/{j_stuck}"),
                    headers=headers,
                    ssl=pin,
                )
            ).json()
            assert res_stuck["status"] == "failed"
            assert res_stuck["error_code"] == "outcome_unknown"
            assert ADAPTER_ID in svc.devices._quarantined_adapters
            # P1-2 (2nd review): POST /v1/leases rejected while adapter is quarantined
            r_quar_lease = await client.post(
                server.make_url("/v1/leases"),
                json={
                    "request_id": str(uuid4()),
                    "lease_id": str(uuid4()),
                    "speaker_id": str(uuid4()),
                    "device_key": SPK_KEY,
                    "generation": 1,
                    "adapter_id": ADAPTER_ID,
                    "controller_id": str(uuid4()),
                    "bridge_id": db.identity(),
                    "purpose": "pair",
                },
                headers=headers,
                ssl=pin,
            )
            assert r_quar_lease.status == 409
            assert (await r_quar_lease.json())["error_code"] == "busy"
            assert radio.observer is not None
            radio.observer({"type": "bluez_restarted", "signal_seq": 99})
            assert ADAPTER_ID not in svc.devices._quarantined_adapters

            # P2-10: Active scope="audio" scan upgraded when scope="devices" joins
            upgraded: list[tuple[str, bool]] = []
            radio.set_scan_include_all = lambda a, flag: upgraded.append((a, flag))  # type: ignore[attr-defined]
            s_audio = svc.proxy.scans.start({ADAPTER_ID}, scope="audio")
            s_dev = svc.proxy.scans.start({ADAPTER_ID}, scope="devices")
            assert (ADAPTER_ID, True) in upgraded
            svc.proxy.scans.cancel(s_dev)
            assert upgraded[-1] == (ADAPTER_ID, False)
            svc.proxy.scans.cancel(s_audio)

            # P3: update.fit() downgrading populated v7 DB to v6 template
            v6_path = tmp_path / "v6_template.sqlite"
            _seed_v6_db(v6_path)
            v7_path = tmp_path / "v7_live.sqlite"
            backup_conn = sqlite3.connect(v7_path)
            try:
                db.db.backup(backup_conn)
            finally:
                backup_conn.close()
            fit(v7_path, v6_path)
            fitted = sqlite3.connect(v7_path)
            try:
                assert fitted.execute("PRAGMA user_version").fetchone()[0] == 6
            finally:
                fitted.close()
    finally:
        await server.close()
        db.db.close()


async def test_disconnect_blocks_tick_reconnect_during_cancel_wait(tmp_path):
    """PR #47 P1: tick() must not spawn a second reconnect while disconnect() awaits cancellation."""
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "p1_disc_race.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": False,
        "name": "Race Dev",
        "uuids": [BATTERY_SERVICE],
        "battery_available": False,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(Runtime(db, lambda: now[0], radio, None, devices=radio))
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            r_sc = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r_sc.json())["scan_id"]
            await asyncio.sleep(0.05)
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "enabled_features": ["battery"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            jid = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{jid}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]

            # Hold the first reconnect attempt in connect_device and simulate
            # a slow cancellation cleanup inside _cancel_reconnect_and_wait.
            reconnect_started = asyncio.Event()
            cancel_settling = asyncio.Event()
            allow_cancel_finish = asyncio.Event()
            connect_calls = 0

            async def slow_connect(a, addr, valid):
                nonlocal connect_calls
                connect_calls += 1
                reconnect_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancel_settling.set()
                    await allow_cancel_finish.wait()
                    raise

            radio.connect_device = slow_connect  # type: ignore[method-assign]
            svc.devices._records[did].reconnect_policy = "auto"
            svc.devices.tick()
            await asyncio.wait_for(reconnect_started.wait(), 1)
            assert connect_calls == 1

            disc_task = asyncio.create_task(
                svc.devices.disconnect(did, {"request_id": str(uuid4())})
            )
            await asyncio.wait_for(cancel_settling.wait(), 1)
            # Invoke tick() repeatedly while disconnect() awaits cancellation.
            svc.devices.tick()
            svc.devices.tick()
            assert not svc.devices._reconnect_tasks
            allow_cancel_finish.set()
            res = await disc_task
            assert res["connected"] is False
            assert connect_calls == 1
            assert svc.devices._records[did].user_disconnected is True
    finally:
        await server.close()
        db.db.close()


async def test_sync_discards_stale_snapshot_after_live_disconnect(tmp_path):
    """PR #47 P2: sync() must discard an in-flight connected=True snapshot after live disconnect."""
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "p2_sync_stale.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Sync Dev",
        "uuids": [BATTERY_SERVICE],
        "battery_percentage": 50,
        "battery_source": "bluez_battery1",
        "battery_available": True,
        "signal_seq": 1,
    }
    svc = Control(Runtime(db, lambda: 100.0, radio, None, devices=radio))
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            r_sc = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r_sc.json())["scan_id"]
            await asyncio.sleep(0.05)
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "enabled_features": ["battery"],
                },
                headers=headers,
                ssl=pin,
            )
            jid = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{jid}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]
            assert svc.devices.get_device(did)["connected"] is True

            inspect_started = asyncio.Event()
            release_inspect = asyncio.Event()
            orig_inspect = radio.inspect_device

            async def slow_inspect(aid, addr):
                snapshot = await orig_inspect(aid, addr)
                inspect_started.set()
                await release_inspect.wait()
                return snapshot

            radio.inspect_device = slow_inspect  # type: ignore[method-assign]
            sync_task = asyncio.create_task(svc.devices.sync())
            await asyncio.wait_for(inspect_started.wait(), 1)

            # Live disconnect arrives while inspect_device() is still awaiting.
            assert radio.observer is not None
            radio.observer(
                {
                    "type": "device_changed",
                    "adapter_id": ADAPTER_ID,
                    "address": DEV_ADDR,
                    "paired": True,
                    "connected": False,
                    "uuids": [BATTERY_SERVICE],
                    "signal_seq": 2,
                }
            )
            assert svc.devices.get_device(did)["connected"] is False
            assert svc.devices.get_device(did)["connection_epoch"] is None

            # Release stale connected=True snapshot; sync() must discard it.
            release_inspect.set()
            await sync_task
            after = svc.devices.get_device(did)
            assert after["connected"] is False
            assert after["connection_epoch"] is None
    finally:
        await server.close()
        db.db.close()
