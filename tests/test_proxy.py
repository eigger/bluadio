import asyncio
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiohttp import ClientSession
from aiohttp.test_utils import TestServer
from dbus_fast import Variant

from bluadio.api import Control
from bluadio.bluez import ADAPTER, DEVICE, BlueZ
from bluadio.ledger import Fault
from bluadio.proxy import QUIET, WINDOW, Proxy
from bluadio.runtime import Database, Runtime, Session
from bluadio.scans import device_key


def uid():
    return str(uuid4())


class Fake:
    def __init__(self):
        self.available = ["onboard", "usb"]
        self.started = []
        self.powered = []
        self.pairs = []
        self.connections = []
        self.disconnected = []
        self.removed = []
        self.bonds = []
        self.link = None
        self.confirm = True
        self.new = True
        self.plays = []
        self.gate = asyncio.Event()
        self.gate.set()

    async def adapters(self):
        return [
            {
                "adapter_id": a,
                "available": True,
                "transport": a,
                "capacity": 1,
                "name": a,
            }
            for a in self.available
        ]

    async def power(self, a):
        self.powered.append(a)

    async def bonded(self):
        return list(self.bonds)

    def linked(self, a, address):
        return self.link

    async def scan(self, a, observe):
        self.started.append(a)
        observe({"name": "Room", "address": "12:34:56:78:90:AB", "sink": True})
        await asyncio.Event().wait()

    async def pair(self, a, address, valid):
        assert valid()
        self.pairs.append((a, address))
        await self.gate.wait()
        return self.new

    async def connect(self, a, address, valid):
        assert valid()
        self.connections.append((a, address))
        await self.gate.wait()

    async def disconnect(self, a, address):
        self.disconnected.append((a, address))
        return self.confirm

    async def remove(self, a, address):
        self.removed.append((a, address))

    async def command(self, sid, a, address, cmd, args, valid, report):
        assert valid()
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


@pytest.fixture
async def lab(tmp_path):
    systems = []
    controller = uid()

    async def make():
        db = Database(tmp_path / uid())
        db.save(Session(controller, bytes(32), "test", ["https://ha.example"]))
        fake = Fake()
        now = [0]
        events = []
        rt = Runtime(db, lambda: now[0], fake, fake)
        p = Proxy(rt, lambda k, d: events.append((k, d)))
        await p.refresh()
        systems.append(p)
        return SimpleNamespace(
            p=p, radio=fake, clock=now, events=events, controller=controller, db=db
        )

    yield make
    for p in systems:
        await p.stop()
        p.db.close()


def lease(x, gen=1, **extra):
    return dict(
        {
            "request_id": uid(),
            "controller_id": x.controller,
            "device_key": device_key(bytes(32), "12:34:56:78:90:AB"),
            "speaker_id": uid(),
            "adapter_id": "onboard",
            "bridge_id": x.db.identity(),
            "purpose": "pair",
            "lease_id": uid(),
            "generation": gen,
        },
        **extra,
    )


async def candidate(x):
    scan = x.p.scans.start({"onboard"})
    await asyncio.sleep(0)
    return x.p.scans.result(scan)["candidates"][0]


async def submit(x, grant):
    c = await candidate(x)
    x.p.acquire(grant, x.controller)
    b = {k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")}
    b.update(
        request_id=uid(),
        scan_id=c["scan_id"],
        candidate_id=c["candidate_id"],
        name_revision=1,
        display_name=" 방 ",
    )
    result = x.p.pair(b, None)
    assert x.p.pair(b, None) == result
    return b, result["job_id"]


async def register(x, sid=None):
    grant = lease(x, speaker_id=sid or uid())
    b, j = await submit(x, grant)
    await x.p.work[grant["lease_id"]]
    assert x.p.job(j)["status"] == "succeeded"
    assert x.radio.connections[-1] == ("onboard", "12:34:56:78:90:AB")
    assert (await x.p.wait_release(grant["lease_id"]))["termination_confirmed"]
    return lease(
        x,
        2,
        speaker_id=grant["speaker_id"],
        purpose="playback",
        route_id=x.p.job(j)["route_id"],
    )


def command(grant, n=1, cmd="play_url"):
    return {
        "lease_id": grant["lease_id"],
        "generation": grant["generation"],
        "request_id": uid(),
        "command_seq": n,
        "command": cmd,
        "args": {"url": "https://ha.example/secret-url"} if cmd == "play_url" else {},
    }


async def test_discovery(lab, monkeypatch):
    x = await lab()
    p = x.p
    p.tick(True, False)
    assert not p.scans.tasks
    p.tick(True, True)
    x.clock[0] = 4
    p.tick(True, True)
    assert not p.scans.tasks and not x.radio.started
    c = await candidate(x)
    assert x.radio.started == ["onboard"]
    assert len(p.state()["candidates"]) == 1
    assert "12:34:56" not in json.dumps(p.state())
    p.tick(False, True)
    assert p.state()["candidates"] == [c]
    x.clock[0] += 600
    p.tick(False, False)
    assert not p.state()["candidates"]
    assert not x.radio.connections and not x.radio.pairs and not x.radio.plays

    api = Control(x.p.runtime)
    monkeypatch.setattr(api, "authorized", lambda r: True)
    async with TestServer(api.app()) as server, ClientSession() as client:
        assert (await (await client.get(server.make_url("/v1/state"))).json())[
            "discovery_enabled"
        ] is False
        reply = await client.put(
            server.make_url("/v1/discovery"), json={"enabled": True}
        )
        assert reply.status == 200 and await reply.json() == {"enabled": False}
        assert (await (await client.get(server.make_url("/v1/state"))).json())[
            "discovery_enabled"
        ] is False
        bad = await client.put(
            server.make_url("/v1/discovery"), json={"enabled": "yes"}
        )
        assert bad.status == 422


async def test_tombstone_busy_renew(lab):
    x = await lab()
    p = x.p
    grant = lease(x)
    p.book.cancel(grant["lease_id"], grant["device_key"], 1)
    with pytest.raises(Fault):
        p.acquire(grant, x.controller)
    current = lease(x, 2)
    p.acquire(current, x.controller)
    rejected = lease(x, 3, device_key="af" * 32)
    with pytest.raises(Fault, match="busy"):
        p.acquire(rejected, x.controller)
    x.clock[0] = 5
    assert p.book.renew(current["lease_id"], current)["ttl_s"] == 15
    x.clock[0] = 20
    with pytest.raises(Fault):
        p.book.renew(current["lease_id"], current)
    p.tick(False, False)
    with pytest.raises(Fault, match="busy"):
        p.acquire(rejected, x.controller)
    with pytest.raises(Fault, match="stale_generation"):
        p.acquire(lease(x, 2), x.controller)


async def test_route_retry_and_delete(lab):
    x = await lab()
    grant = await register(x)
    sid = grant["speaker_id"]
    assert x.p.speaker(sid)["name"] == "방"
    assert len(x.radio.pairs) == 1
    with pytest.raises(Fault, match="route_mismatch"):
        await x.p.edit(sid, uid(), {})
    assert (
        await x.p.edit(
            sid, grant["route_id"], {"name_revision": 2, "display_name": None}
        )
    )["name"] == "Room"
    result = await x.p.delete(sid, grant["route_id"], True)
    assert result == await x.p.delete(sid, grant["route_id"], True)
    assert len(x.radio.removed) == 1
    with pytest.raises(Fault):
        x.p.acquire(grant, x.controller)


async def test_existing_bond(lab):
    x = await lab()
    x.radio.new = False
    grant = await register(x)
    await x.p.delete(grant["speaker_id"], grant["route_id"], True)
    assert not x.radio.removed


async def test_wrong_candidate_expiry(lab):
    x = await lab()
    c = await candidate(x)
    grant = lease(x, adapter_id="usb")
    x.p.acquire(grant, x.controller)
    with pytest.raises(Fault, match="candidate_expired"):
        x.p.pair(
            dict(
                grant,
                scan_id=c["scan_id"],
                candidate_id=c["candidate_id"],
                request_id=uid(),
            ),
            None,
        )
    assert not x.radio.pairs


async def test_replay_and_restart(lab):
    x = await lab()
    grant = await register(x)
    p = x.p
    p.acquire(grant, x.controller)
    sid = grant["speaker_id"]
    b = command(grant)
    receipt = p.command(sid, b)
    await p.work[grant["lease_id"]]
    assert receipt == p.command(sid, b)
    with pytest.raises(Fault, match="request_conflict"):
        p.command(sid, dict(b, command="stop"))
    with pytest.raises(Fault, match="stale_command"):
        p.command(sid, command(grant))
    assert x.radio.plays == [sid]
    assert "secret-url" not in "".join(x.db.db.iterdump())
    restarted = Proxy(p.runtime, lambda *a: None)
    assert restarted.book.get(grant["lease_id"])["status"] == "draining"
    assert restarted.command(sid, b) == receipt
    await restarted.stop()
    assert x.radio.plays == [sid]


async def test_cancel_connect(lab):
    x = await lab()
    grant = await register(x)
    x.radio.connections.clear()
    p = x.p
    p.acquire(grant, x.controller)
    sid = grant["speaker_id"]
    x.radio.gate.clear()
    p.command(sid, command(grant))
    await asyncio.sleep(0)
    assert len(x.radio.connections) == 1
    x.radio.confirm = False
    p.command(sid, command(grant, 3, "stop"))
    assert (await p.wait_release(grant["lease_id"]))["status"] == "draining"
    with pytest.raises(Fault):
        p.command(sid, command(grant, 2))
    with pytest.raises(Fault, match="busy"):
        p.acquire(lease(x, 3, speaker_id=sid), x.controller)
    x.radio.confirm = True
    p.tick(False, False)
    assert (await p.wait_release(grant["lease_id"]))["termination_confirmed"]
    assert not x.radio.plays


async def test_three_proxies(lab):
    nodes = [await lab() for _ in range(3)]
    sid = uid()
    leases = [await register(x, sid) for x in nodes]
    assert len({grant["device_key"] for grant in leases}) == 1
    owner = nodes[0]
    active = leases[0]
    owner.p.acquire(active, owner.controller)
    for x in nodes[1:]:
        with pytest.raises(Fault):
            x.p.acquire(active, x.controller)
        with pytest.raises(Fault):
            x.p.command(sid, command(active))
    owner.p.command(sid, command(active))
    await owner.p.work[active["lease_id"]]
    assert [len(x.radio.plays) for x in nodes] == [1, 0, 0]


async def test_immediate_stop_before_scheduler(lab):
    x = await lab()
    grant = await register(x)
    x.radio.connections.clear()
    p = x.p
    p.acquire(grant, x.controller)
    x.radio.confirm = False
    sid = grant["speaker_id"]
    play = command(grant)
    stop = command(grant, 2, "stop")
    p.command(sid, play)
    p.command(sid, stop)
    lid = grant["lease_id"]
    assert (await p.wait_release(lid))["status"] == "draining"
    assert p.book.request(play["request_id"])["status"] == "cancelled"
    assert p.book.request(stop["request_id"])["status"] == "pending"
    x.radio.confirm = True
    p.tick(False, False)
    assert (await p.wait_release(lid))["termination_confirmed"]
    assert p.book.request(stop["request_id"])["status"] == "succeeded"
    assert not x.radio.connections and not x.radio.plays


async def test_lost_radio_reply(lab):
    x = await lab()
    grant = await register(x)
    p = x.p
    p.acquire(grant, x.controller)

    async def lost(*args):
        raise TimeoutError

    x.radio.connect = lost
    lid = grant["lease_id"]
    p.command(grant["speaker_id"], command(grant))
    await p.work[lid]
    assert not (await p.wait_release(lid))["termination_confirmed"]
    other = Proxy(p.runtime, lambda *a: None)
    await other.stop()
    assert other.book.get(lid)["status"] == "draining"
    assert not x.radio.plays


async def test_disconnect_while_pairing(lab):
    x = await lab()
    x.radio.gate.clear()
    grant = lease(x)
    body, job = await submit(x, grant)
    async with asyncio.timeout(1):
        while not x.radio.pairs:
            await asyncio.sleep(0)
    x.radio.available.remove("onboard")
    await x.p.refresh()
    x.p.tick(True, True)
    await x.p.wait_release(grant["lease_id"])
    assert x.p.job(job)["status"] == "cancelled"
    assert not x.p.state()["speakers"]


async def test_unknown_after_crash(lab):
    x = await lab()
    grant = await register(x)
    p = x.p
    rid = uid()
    with p.db:
        p.book.record(rid, "dummy", "command", grant["lease_id"])
    restarted = Proxy(p.runtime, lambda *a: None)
    assert restarted.book.request(rid)["status"] == "unknown"


async def test_second_cancel_during_bluez_completion(lab):
    from unittest.mock import AsyncMock

    from bluadio.bluez import SINK, BlueZ

    x = await lab()
    grant = await register(x)
    p = x.p
    p.acquire(grant, x.controller)
    radio = BlueZ()
    radio.device = AsyncMock(
        return_value=("/d", {"Paired": True, "Connected": False, "UUIDs": [SINK]})
    )
    started = asyncio.Event()
    finished = asyncio.Event()

    async def delayed(*args):
        started.set()
        await finished.wait()

    radio.call = delayed
    x.radio.connect = radio.connect
    lid = grant["lease_id"]
    p.command(grant["speaker_id"], command(grant))
    await asyncio.wait_for(started.wait(), 1)
    worker = p.work[lid]
    p.release(grant)
    await asyncio.sleep(0)
    worker.cancel()
    assert (await p.wait_release(lid))["status"] == "draining"
    finished.set()
    await asyncio.sleep(0)
    assert not x.radio.plays
    assert p.db.execute("SELECT 1 FROM radio_pending WHERE lid=?", (lid,)).fetchone()


async def test_slow_connect_with_renewals(lab):
    x = await lab()
    grant = await register(x)
    p = x.p
    p.acquire(grant, x.controller)
    x.radio.gate.clear()
    play = command(grant)
    lid = grant["lease_id"]
    p.command(grant["speaker_id"], play)
    await asyncio.sleep(0)
    for now in (5, 10, 15, 19):
        x.clock[0] = now
        p.tick(False, False)
        assert p.book.renew(lid, grant)["status"] == "active"
    x.clock[0] = 20
    p.tick(False, False)
    assert (await p.wait_release(lid))["termination_confirmed"]
    assert p.book.request(play["request_id"])["error_code"] == "timeout"
    assert p.speaker(grant["speaker_id"])["error_code"] == "timeout"
    failure = p.speaker(grant["speaker_id"])["last_error"]
    assert failure["code"] == "timeout"
    assert failure["at"] > 0
    assert not x.radio.plays


async def test_old_route_cannot_remove_replacement(lab):
    x = await lab()
    old = await register(x)
    sid = old["speaker_id"]
    removed = await x.p.delete(sid, old["route_id"], False)
    replacement = lease(x, 3, speaker_id=sid)
    _, jid = await submit(x, replacement)
    await x.p.work[replacement["lease_id"]]
    await x.p.wait_release(replacement["lease_id"])
    new = x.p.job(jid)["route_id"]
    assert new != old["route_id"]
    assert await x.p.delete(sid, old["route_id"], True) == removed
    assert x.p.speaker(sid)["route_id"] == new
    assert not x.radio.removed


async def test_two_adapters_and_distinct_devices(lab):
    x = await lab()
    first = await register(x)
    other = "12:34:56:78:90:AC"
    scan = x.p.scans.start({"usb"})
    x.p.scans.observe("usb", {"address": other, "sink": True, "name": "Room"})
    c = x.p.scans.result(scan)["candidates"][0]
    second = lease(x, adapter_id="usb", device_key=c["device_key"])
    x.p.acquire(second, x.controller)
    result = x.p.pair(
        dict(
            second,
            scan_id=scan,
            candidate_id=c["candidate_id"],
            request_id=uid(),
            name_revision=1,
        ),
        None,
    )
    await x.p.work[second["lease_id"]]
    await x.p.wait_release(second["lease_id"])
    playback = lease(
        x,
        2,
        adapter_id="usb",
        device_key=c["device_key"],
        purpose="playback",
        speaker_id=second["speaker_id"],
        route_id=x.p.job(result["job_id"])["route_id"],
    )
    for grant in [first, playback]:
        x.p.acquire(grant, x.controller)
        x.p.command(grant["speaker_id"], command(grant))
        await x.p.work[grant["lease_id"]]
    assert len(x.radio.plays) == 2
    x.radio.available.remove("usb")
    await x.p.refresh()
    x.p.tick(True, True)
    await x.p.wait_release(playback["lease_id"])
    assert x.p.speaker(first["speaker_id"])["playback"] == "playing"
    assert x.p.speaker(playback["speaker_id"])["playback"] == "idle"


def switch(x, on):
    """Replace the adapters with one whose power follows the returned dict."""
    state = {"on": on, "works": True}

    async def adapters():
        return [
            {
                "adapter_id": "onboard",
                "available": state["on"],
                "transport": "onboard",
                "error_code": None if state["on"] else "powered_off",
            }
        ]

    async def power(a):
        x.radio.powered.append(a)
        state["on"] = state["works"]

    x.radio.adapters, x.radio.power = adapters, power
    return state


async def test_adapter_is_turned_on_once_and_then_left_to_the_user(lab):
    x = await lab()
    state = switch(x, False)
    await x.p.refresh()
    await x.p.rouse()
    assert x.radio.powered == ["onboard"] and x.p.scans.available() == {"onboard"}
    await x.p.rouse()
    state["on"] = False
    for _ in range(3):
        await x.p.refresh()
        await x.p.rouse()
    assert x.radio.powered == ["onboard"] and x.p.off() == {"onboard"}


async def test_adapter_that_stays_off_is_not_tried_forever(lab):
    x = await lab()
    switch(x, False)["works"] = False
    await x.p.refresh()
    x.p.maintenance = True
    await x.p.rouse()
    assert x.radio.powered == []
    x.p.maintenance = False
    for _ in range(9):
        await x.p.rouse()
    assert len(x.radio.powered) == 6


async def test_requested_scan_turns_the_adapter_on(lab, monkeypatch):
    x = await lab()
    state = switch(x, True)
    api = Control(x.p.runtime)
    monkeypatch.setattr(api, "authorized", lambda r: True)  # No TLS here.
    async with TestServer(api.app()) as server, ClientSession() as client:

        async def scan(**body):
            reply = await client.post(server.make_url("/v1/scans"), json=body)
            return reply.status, (await reply.json()).get("error_code")

        await api.proxy.refresh()
        state["on"] = False
        await api.proxy.refresh()
        assert await scan(adapter_id="missing") == (409, "adapter_unavailable")
        assert x.radio.powered == []
        assert await scan() == (202, None)
        assert x.radio.powered == ["onboard"] and x.radio.started == ["onboard"]
        state.update(on=False, works=False)
        await api.proxy.refresh()
        assert await scan() == (409, "adapter_unavailable")
        state["on"] = True
        await api.proxy.refresh()
        api.proxy.maintenance = True
        assert await scan() == (409, "busy")
        state["on"] = False
        await api.proxy.refresh()
        assert await scan() == (409, "adapter_unavailable")
        assert len(x.radio.powered) == 2


async def test_adapter_turned_off_right_after_it_came_on_stays_off(lab):
    x = await lab()
    state = switch(x, False)
    await x.p.refresh()
    await x.p.rouse()
    state["on"] = False
    for _ in range(3):
        await x.p.refresh()
        await x.p.rouse()
    assert x.radio.powered == ["onboard"]


async def test_adapter_kept_off_beside_a_usable_one_is_left_alone(lab):
    x = await lab()
    off = {"available": False, "transport": "onboard", "error_code": "powered_off"}
    x.p.scans.adapters["onboard"] = {"adapter_id": "onboard"} | off
    await x.p.rouse()
    assert x.radio.powered == [] and x.p.scans.available() == {"usb"}
    x.p.scans.adapters["usb"] |= off
    await x.p.rouse()
    assert x.radio.powered == []


async def test_adapter_of_unconfirmed_type_is_not_turned_on_again(lab):
    x = await lab()
    adapter = {"adapter_id": "usb", "available": False, "transport": "usb"}
    x.p.scans.adapters = {"usb": adapter | {"error_code": "classic_unconfirmed"}}
    await x.p.rouse()
    x.p.scans.adapters = {"usb": adapter | {"error_code": "powered_off"}}
    await x.p.rouse()
    assert x.radio.powered == []


async def test_waking_an_adapter_ends_when_bluez_hangs(lab, monkeypatch):
    x = await lab()
    switch(x, False)
    await x.p.refresh()
    real = asyncio.timeout
    limits = []

    def timeout(delay):
        limits.append(delay)
        return real(0.01)

    async def hang(*args):
        await asyncio.Event().wait()

    x.radio.power = hang
    monkeypatch.setattr("bluadio.proxy.asyncio.timeout", timeout)
    async with real(2):
        await x.p.wake({"onboard"})
    assert limits == [8] and x.p.off() == {"onboard"}


async def test_pair_requires_connect_and_cleans_new_bond(lab):
    x = await lab()

    async def refuse(*args):
        raise Fault("disconnected")

    x.radio.connect = refuse
    grant = lease(x)
    _, j = await submit(x, grant)
    await x.p.work[grant["lease_id"]]
    assert x.p.job(j)["status"] == "failed"
    assert x.p.job(j)["error_code"] == "disconnected"
    assert not x.p.state()["speakers"]
    assert x.radio.removed == [("onboard", "12:34:56:78:90:AB")]


async def test_pair_connect_failure_keeps_existing_bond(lab):
    x = await lab()
    x.radio.new = False

    async def refuse(*args):
        raise Fault("disconnected")

    x.radio.connect = refuse
    grant = lease(x)
    _, j = await submit(x, grant)
    await x.p.work[grant["lease_id"]]
    assert x.p.job(j)["status"] == "failed"
    assert x.p.job(j)["error_code"] == "disconnected"
    assert not x.p.state()["speakers"]
    assert not x.radio.removed


async def test_pair_connect_timeout_quarantines_without_remove(lab):
    x = await lab()

    async def hang(*args):
        raise TimeoutError

    x.radio.connect = hang
    grant = lease(x)
    _, j = await submit(x, grant)
    await x.p.work[grant["lease_id"]]
    assert x.p.job(j)["status"] == "failed"
    assert x.p.job(j)["error_code"] == "timeout"
    assert not x.p.state()["speakers"]
    assert not x.radio.removed
    assert x.p.db.execute(
        "SELECT 1 FROM radio_pending WHERE lid=?", (grant["lease_id"],)
    ).fetchone()
    assert not (await x.p.wait_release(grant["lease_id"]))["termination_confirmed"]


async def test_manual_scan_includes_bonded_speakers_only(lab, monkeypatch):
    x = await lab()
    bonded_addr = "AA:BB:CC:DD:EE:01"
    x.radio.bonds = [
        ("onboard", bonded_addr, "Paired Speaker", True),
        ("usb", "AA:BB:CC:DD:EE:02", "Other Adapter", False),
    ]
    api = Control(x.p.runtime)
    monkeypatch.setattr(api, "authorized", lambda r: True)  # No TLS here.
    async with (
        TestServer(api.app()) as server,
        ClientSession() as client,
        client.ws_connect(server.make_url("/v1/events")) as ws,
    ):
        await ws.receive_json()
        await api.proxy.refresh()
        other_id = api.proxy.scans.start({"onboard"})
        reply = await client.post(
            server.make_url("/v1/scans"), json={"adapter_id": "onboard"}
        )
        assert reply.status == 202
        scan_id = (await reply.json())["scan_id"]
        result = await (
            await client.get(server.make_url(f"/v1/scans/{scan_id}"))
        ).json()
        paired = [c for c in result["candidates"] if c["address_suffix"] == "EE:01"]
        assert len(paired) == 1
        assert paired[0]["paired"] is True
        assert paired[0]["capability"] == "a2dp_sink"
        assert paired[0]["name"] == "Paired Speaker"
        assert not any(c["address_suffix"] == "EE:02" for c in result["candidates"])
        # Other concurrent scans never receive bonded-only entries.
        other_result = api.proxy.scans.result(other_id)
        assert not any(c.get("paired") for c in other_result["candidates"])
        # Subsequent RSSI observation keeps paired=True only on the owning scan.
        api.proxy.scans.observe(
            "onboard",
            {
                "address": bonded_addr,
                "name": "Paired Speaker",
                "sink": True,
                "rssi": -50,
            },
        )
        updated = api.proxy.scans.result(scan_id)["candidates"]
        (entry,) = [c for c in updated if c["address_suffix"] == "EE:01"]
        assert entry["paired"] is True and entry["rssi"] == -50
        other_after = api.proxy.scans.result(other_id)["candidates"]
        assert not any(c.get("paired") for c in other_after)
        # Deleting the scan expires its bonded candidate (keeping the other's RSSI find).
        assert (
            await client.delete(server.make_url(f"/v1/scans/{scan_id}"))
        ).status == 204
        assert not any(
            c["scan_id"] == scan_id or c.get("paired")
            for c in api.proxy.state()["candidates"]
        )


async def test_manual_scan_bonded_errors_and_busy_guards(lab, monkeypatch):
    x = await lab()
    bonded_calls = 0

    async def broken_bonded():
        nonlocal bonded_calls
        bonded_calls += 1
        raise RuntimeError("dbus hiccup")

    x.radio.bonded = broken_bonded
    api = Control(x.p.runtime)
    monkeypatch.setattr(api, "authorized", lambda r: True)
    async with TestServer(api.app()) as server, ClientSession() as client:
        await api.proxy.refresh()
        # Unexpected bonded() failure still returns 202 and starts the scan.
        reply = await client.post(
            server.make_url("/v1/scans"), json={"adapter_id": "onboard"}
        )
        assert reply.status == 202 and bonded_calls == 1
        # Busy / maintenance skips bonded() completely.
        api.proxy.maintenance = True
        reply = await client.post(
            server.make_url("/v1/scans"), json={"adapter_id": "onboard"}
        )
        assert reply.status == 409 and bonded_calls == 1


async def test_pair_connect_cleanup_quarantines_and_preserves_bond_missing(lab):
    x = await lab()

    async def refuse(*args):
        raise Fault("disconnected")

    async def remove_gone(*args):
        raise Fault("bond_missing")

    x.radio.connect = refuse
    x.radio.remove = remove_gone
    grant = lease(x)
    _, j = await submit(x, grant)
    await x.p.work[grant["lease_id"]]
    # Already-gone bond preserves the original connect failure code.
    assert x.p.job(j)["error_code"] == "disconnected"
    assert (await x.p.wait_release(grant["lease_id"]))["termination_confirmed"]

    async def remove_timeout(*args):
        raise TimeoutError

    x.radio.remove = remove_timeout
    grant2 = lease(x, 2)
    _, j2 = await submit(x, grant2)
    await x.p.work[grant2["lease_id"]]
    assert x.p.job(j2)["error_code"] == "bond_cleanup_failed"
    assert x.p.db.execute(
        "SELECT 1 FROM radio_pending WHERE lid=?", (grant2["lease_id"],)
    ).fetchone()


async def test_pair_invalid_after_connect_removes_new_bond(lab):
    x = await lab()

    async def expire_during_connect(a, address, valid):
        x.clock[0] = 20

    x.radio.connect = expire_during_connect
    grant = lease(x)
    _, j = await submit(x, grant)
    await x.p.work[grant["lease_id"]]
    assert x.p.job(j)["status"] == "failed"
    assert x.p.job(j)["error_code"] == "lease_expired"
    assert not x.p.state()["speakers"]
    assert x.radio.removed == [("onboard", "12:34:56:78:90:AB")]


async def test_service_restart_drains_interrupted_playback_lease(lab):
    """A playback lease left active on disk drains on restart even after a transient error."""
    x = await lab()
    grant = await register(x)
    p = x.p
    p.acquire(grant, x.controller)
    play = command(grant)
    p.command(grant["speaker_id"], play)
    await asyncio.sleep(0)
    assert p.speaker(grant["speaker_id"])["playback"] == "playing"

    # Simulate a hard process restart on the same SQLite database without calling stop().
    events = []
    restarted = Proxy(
        Runtime(x.db, lambda: x.clock[0], x.radio, x.radio),
        lambda k, d: events.append((k, d)),
    )
    try:
        # Ledger marks the leftover active lease as draining on startup.
        assert restarted.book.get(grant["lease_id"])["status"] == "draining"
        # First disconnect attempt fails before BlueZ is ready.
        calls = 0

        async def flaky_disconnect(a, address):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("BlueZ starting")
            return True

        x.radio.disconnect = flaky_disconnect
        await restarted.refresh()
        restarted.tick(False, False)
        assert not (await restarted.wait_release(grant["lease_id"]))[
            "termination_confirmed"
        ]
        # Next tick retries drain and confirms release.
        restarted.tick(False, False)
        released = await restarted.wait_release(grant["lease_id"])
        assert released["status"] == "released"
        assert released["termination_confirmed"] is True
        assert restarted.state()["leases"] == []
        # A new lease with a higher generation succeeds immediately.
        replacement = lease(
            x,
            grant["generation"] + 1,
            speaker_id=grant["speaker_id"],
            purpose="playback",
            route_id=grant["route_id"],
        )
        assert restarted.acquire(replacement, x.controller)["status"] == "active"
    finally:
        await restarted.stop()


async def test_keep_connected_survives_pair_playback_and_stop(lab, monkeypatch):
    x = await lab()
    api = Control(x.p.runtime)
    monkeypatch.setattr(api, "authorized", lambda r: True)
    async with TestServer(api.app()) as server, ClientSession() as client:
        await api.proxy.refresh()
        p = api.proxy
        c = await candidate(SimpleNamespace(p=p))
        pair_lease = lease(x)
        p.acquire(pair_lease, x.controller)
        sid = pair_lease["speaker_id"]
        b = {
            k: pair_lease[k]
            for k in ("lease_id", "generation", "device_key", "speaker_id")
        }
        b.update(
            request_id=uid(),
            scan_id=c["scan_id"],
            candidate_id=c["candidate_id"],
            name_revision=1,
            display_name=" 방 ",
            keep_connected=True,
        )
        job = p.pair(b, None)["job_id"]
        await p.work[pair_lease["lease_id"]]
        assert p.job(job)["status"] == "succeeded"
        route_id = p.job(job)["route_id"]
        assert (await p.wait_release(pair_lease["lease_id"]))["termination_confirmed"]
        # Stays connected after pairing.
        assert not x.radio.disconnected
        assert p.speaker(sid)["connection"] == "connected"
        assert p.speaker(sid)["keep_connected"] is True

        # Play and finish naturally: MPV stops, lease releases, Bluetooth stays connected.
        stopped = []

        async def track_stop(target_sid):
            stopped.append(target_sid)

        x.radio.stop = track_stop
        x.radio.connections.clear()
        play1 = lease(x, 2, speaker_id=sid, purpose="playback", route_id=route_id)
        p.acquire(play1, x.controller)
        cmd1 = command(play1)
        p.command(sid, cmd1)
        await p.work[play1["lease_id"]]
        assert len(x.radio.connections) == 1
        await p.finish_playback(play1, cmd1["request_id"], {"error_code": None})
        assert (await p.wait_release(play1["lease_id"]))["termination_confirmed"]
        assert stopped == [sid]
        assert not x.radio.disconnected
        assert p.speaker(sid)["connection"] == "connected"

        # New playback lease re-verifies connection (AlreadyConnected/reconnect).
        play2 = lease(x, 3, speaker_id=sid, purpose="playback", route_id=route_id)
        p.acquire(play2, x.controller)
        p.command(sid, command(play2))
        await p.work[play2["lease_id"]]
        assert len(x.radio.connections) == 2

        # DELETE /v1/leases/{id} without disconnect=true keeps Bluetooth connected.
        reply = await client.delete(
            server.make_url(f"/v1/leases/{play2['lease_id']}"),
            params={"device_key": play2["device_key"], "generation": "3"},
        )
        assert reply.status == 200
        assert (await reply.json())["termination_confirmed"] is True
        assert not x.radio.disconnected
        assert p.speaker(sid)["connection"] == "connected"

        # DELETE /v1/leases/{id}?disconnect=true forces Bluetooth disconnect.
        play3 = lease(x, 4, speaker_id=sid, purpose="playback", route_id=route_id)
        p.acquire(play3, x.controller)
        p.command(sid, command(play3))
        await p.work[play3["lease_id"]]
        reply = await client.delete(
            server.make_url(f"/v1/leases/{play3['lease_id']}"),
            params={
                "device_key": play3["device_key"],
                "generation": "4",
                "disconnect": "true",
            },
        )
        assert reply.status == 200
        assert (await reply.json())["termination_confirmed"] is True
        assert x.radio.disconnected == [("onboard", "12:34:56:78:90:AB")]
        assert p.speaker(sid)["connection"] == "disconnected"


async def test_disabling_keep_connected_disconnects_idle_speaker(lab):
    x = await lab()
    grant = lease(x)
    c = await candidate(x)
    x.p.acquire(grant, x.controller)
    sid = grant["speaker_id"]
    b = {k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")}
    b.update(
        request_id=uid(),
        scan_id=c["scan_id"],
        candidate_id=c["candidate_id"],
        name_revision=1,
        display_name="방",
        keep_connected=True,
    )
    job = x.p.pair(b, None)["job_id"]
    await x.p.work[grant["lease_id"]]
    await x.p.wait_release(grant["lease_id"])
    route_id = x.p.job(job)["route_id"]
    assert x.p.speaker(sid)["connection"] == "connected"
    assert not x.radio.disconnected

    updated = await x.p.edit(
        sid,
        route_id,
        {"name_revision": 2, "display_name": "방", "keep_connected": False},
    )
    assert updated["keep_connected"] is False
    assert updated["connection"] == "disconnected"
    assert x.radio.disconnected == [("onboard", "12:34:56:78:90:AB")]


async def kept(x):
    """Register a speaker that stays connected. Returns its speaker and route IDs."""
    grant = lease(x)
    c = await candidate(x)
    x.p.acquire(grant, x.controller)
    b = {k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")}
    b.update(
        request_id=uid(),
        scan_id=c["scan_id"],
        candidate_id=c["candidate_id"],
        name_revision=1,
        display_name="방",
        keep_connected=True,
    )
    x.radio.link = True
    job = x.p.pair(b, None)["job_id"]
    await x.p.work[grant["lease_id"]]
    await x.p.wait_release(grant["lease_id"])
    await x.p.refresh()
    x.events.clear()
    return grant["speaker_id"], x.p.job(job)["route_id"]


def heard(x):
    return [d["connection"] for k, d in x.events if k == "speaker.updated"]


async def test_idle_connection_follows_bluetooth(lab):
    x = await lab()
    sid, route = await kept(x)
    connections = len(x.radio.connections)
    # Switched off, then on again: one event each, and no command to the speaker.
    for link, state in ((False, "disconnected"), (True, "connected")):
        x.events.clear()
        x.radio.link = link
        await x.p.refresh()
        await x.p.refresh()
        assert heard(x) == [state]
        assert x.p.speaker(sid)["connection"] == state
    assert len(x.radio.connections) == connections and not x.radio.disconnected

    # Once playback connected it, the service's own record decides.
    play = lease(x, 2, speaker_id=sid, purpose="playback", route_id=route)
    x.p.acquire(play, x.controller)
    x.p.command(sid, command(play))
    await x.p.work[play["lease_id"]]
    x.radio.link = False
    x.events.clear()
    await x.p.refresh()
    assert x.p.speaker(sid)["connection"] == "connected" and not heard(x)


async def test_lease_start_keeps_the_reported_connection(lab):
    """After a service restart the speaker may still be connected."""
    x = await lab()
    sid, route = await kept(x)
    x.p.speakers.clear()
    play = lease(x, 2, speaker_id=sid, purpose="playback", route_id=route)
    x.p.acquire(play, x.controller)
    assert x.p.speaker(sid)["connection"] == "connected"
    before = len(x.radio.connections)
    x.p.command(sid, command(play))
    await x.p.work[play["lease_id"]]
    assert len(x.radio.connections) == before + 1  # It still connects itself.


async def test_drop_during_a_lease_is_announced_afterwards(lab):
    x = await lab()
    sid, route = await kept(x)
    play = lease(x, 2, speaker_id=sid, purpose="playback", route_id=route)
    x.p.acquire(play, x.controller)
    x.radio.link = False
    await x.p.refresh()
    x.p.release(x.p.book.get(play["lease_id"]))
    await x.p.wait_release(play["lease_id"])
    await x.p.refresh()
    assert heard(x)[-1] == x.p.speaker(sid)["connection"] == "disconnected"
    # An edit during a short drop is the last event. The return must follow it.
    await x.p.edit(sid, route, {"name_revision": 2, "display_name": "거실"})
    x.radio.link = True
    x.events.clear()
    await x.p.refresh()
    assert heard(x) == ["connected"]


async def test_lasting_bluetooth_outage_ends_the_connection(lab, monkeypatch, capsys):
    x = await lab()
    sid, _ = await kept(x)

    async def down():
        raise OSError

    monkeypatch.setattr(x.radio, "adapters", down)
    await x.p.refresh()
    await x.p.refresh()
    assert x.p.speaker(sid)["connection"] == "connected" and not heard(x)
    await x.p.refresh()
    assert heard(x) == ["disconnected"]

    def broken():
        raise RuntimeError

    monkeypatch.setattr(x.p, "notice_links", broken)
    await x.p.refresh()  # monitor() must survive it.
    assert "Connection report failed: RuntimeError" in capsys.readouterr().out


async def test_unplugged_adapter_disconnects_its_idle_speaker(lab):
    """The real BlueZ cache together with the refresh."""
    x = await lab()
    sid, _ = await kept(x)
    radio = BlueZ()
    host, address = "02:00:00:00:00:01", "12:34:56:78:90:AB"
    aid = "bt-" + hashlib.sha256(host.encode()).hexdigest()[:24]
    with x.p.db:
        body = json.loads(x.p.db.execute("SELECT body FROM routes").fetchone()[0])
        body["adapter_id"] = aid
        x.p.db.execute("UPDATE routes SET body=?", (json.dumps(body),))
    device = {"Address": address, "Adapter": "/a", "Connected": True}
    present = {
        "/a": {ADAPTER: {"Address": Variant("s", host)}},
        "/d": {
            DEVICE: {
                k: Variant("b" if v is True else "s", v) for k, v in device.items()
            }
        },
    }
    radio.open = AsyncMock()
    radio.objects = AsyncMock(return_value=present)
    x.p.radio = radio
    await x.p.refresh()
    assert x.p.speaker(sid)["connection"] == "connected" and not heard(x)
    radio.objects.return_value = {}
    await x.p.refresh()
    await x.p.refresh()
    assert heard(x) == ["disconnected"]


async def test_single_connection_adapter_fallback_disconnects_idle_peer(lab):
    x = await lab()
    # Register speaker A with keep_connected=True (stays idle & connected on onboard).
    addr_a = "12:34:56:78:90:AB"
    addr_b = "12:34:56:78:90:AC"
    scan = x.p.scans.start({"onboard"})
    x.p.scans.observe("onboard", {"address": addr_a, "sink": True, "name": "A"})
    x.p.scans.observe("onboard", {"address": addr_b, "sink": True, "name": "B"})
    found = {c["address_suffix"]: c for c in x.p.scans.result(scan)["candidates"]}

    async def pair_one(gen, cand, keep):
        grant = lease(x, gen, device_key=cand["device_key"], speaker_id=uid())
        x.p.acquire(grant, x.controller)
        b = {
            k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")
        }
        b.update(
            request_id=uid(),
            scan_id=scan,
            candidate_id=cand["candidate_id"],
            name_revision=1,
            keep_connected=keep,
        )
        jid = x.p.pair(b, None)["job_id"]
        await x.p.work[grant["lease_id"]]
        await x.p.wait_release(grant["lease_id"])
        return grant["speaker_id"], x.p.job(jid)["route_id"], cand["device_key"]

    sid_a, _, _ = await pair_one(1, found["90:AB"], True)
    sid_b, route_b, key_b = await pair_one(1, found["90:AC"], False)
    # Force A to appear idle & connected on onboard, and make first connect to B fail.
    x.p.speakers[sid_a] = {"connection": "connected"}
    x.radio.disconnected.clear()
    attempts = 0

    async def connect_after_free(a, address, valid):
        nonlocal attempts
        if address == addr_b:
            attempts += 1
            if attempts == 1:
                raise Fault("disconnected")
        x.radio.connections.append((a, address))

    x.radio.connect = connect_after_free
    play_b = lease(
        x,
        2,
        device_key=key_b,
        speaker_id=sid_b,
        purpose="playback",
        route_id=route_b,
    )
    x.p.acquire(play_b, x.controller)
    x.p.command(sid_b, command(play_b))
    await x.p.work[play_b["lease_id"]]
    assert attempts == 2
    assert x.radio.disconnected == [("onboard", addr_a)]
    assert x.p.speaker(sid_a)["connection"] == "disconnected"
    assert x.p.speaker(sid_b)["playback"] == "playing"


async def test_keep_connected_still_disconnects_on_cancelled_connect(lab):
    x = await lab()
    grant = lease(x)
    c = await candidate(x)
    x.p.acquire(grant, x.controller)
    sid = grant["speaker_id"]
    b = {k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")}
    b.update(
        request_id=uid(),
        scan_id=c["scan_id"],
        candidate_id=c["candidate_id"],
        name_revision=1,
        keep_connected=True,
    )
    jid = x.p.pair(b, None)["job_id"]
    await x.p.work[grant["lease_id"]]
    await x.p.wait_release(grant["lease_id"])
    route_id = x.p.job(jid)["route_id"]
    x.radio.gate.clear()
    play = lease(x, 2, speaker_id=sid, purpose="playback", route_id=route_id)
    x.p.acquire(play, x.controller)
    x.p.command(sid, command(play))
    await asyncio.sleep(0)
    x.p.command(sid, command(play, 2, "stop"))
    assert (await x.p.wait_release(play["lease_id"]))["termination_confirmed"]
    assert x.radio.disconnected == [("onboard", "12:34:56:78:90:AB")]


async def test_keep_connected_failed_reconnect_clears_connected_and_disconnects(lab):
    x = await lab()
    grant = lease(x)
    c = await candidate(x)
    x.p.acquire(grant, x.controller)
    sid = grant["speaker_id"]
    b = {k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")}
    b.update(
        request_id=uid(),
        scan_id=c["scan_id"],
        candidate_id=c["candidate_id"],
        name_revision=1,
        keep_connected=True,
    )
    jid = x.p.pair(b, None)["job_id"]
    await x.p.work[grant["lease_id"]]
    await x.p.wait_release(grant["lease_id"])
    route_id = x.p.job(jid)["route_id"]
    assert x.p.speaker(sid)["connection"] == "connected"

    async def fail_connect(a, address, valid):
        raise Fault("disconnected")

    x.radio.connect = fail_connect
    play = lease(x, 2, speaker_id=sid, purpose="playback", route_id=route_id)
    x.p.acquire(play, x.controller)
    x.p.command(sid, command(play))
    await x.p.work[play["lease_id"]]
    assert (await x.p.wait_release(play["lease_id"]))["termination_confirmed"]
    assert x.radio.disconnected == [("onboard", "12:34:56:78:90:AB")]
    assert x.p.speaker(sid)["connection"] == "disconnected"
    assert x.p.speaker(sid)["error_code"] == "disconnected"


async def test_keep_connected_disconnect_query_validation_and_no_leak(lab, monkeypatch):
    x = await lab()
    api = Control(x.p.runtime)
    monkeypatch.setattr(api, "authorized", lambda r: True)
    p = api.proxy
    await p.refresh()
    async with TestServer(api.app()) as server, ClientSession() as client:
        grant = lease(x)
        scan = p.scans.start({"onboard"})
        await asyncio.sleep(0)
        c = p.scans.result(scan)["candidates"][0]
        p.acquire(grant, x.controller)
        sid = grant["speaker_id"]
        b = {
            k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")
        }
        b.update(
            request_id=uid(),
            scan_id=c["scan_id"],
            candidate_id=c["candidate_id"],
            name_revision=1,
            keep_connected=True,
        )
        jid = p.pair(b, None)["job_id"]
        await p.work[grant["lease_id"]]
        await p.wait_release(grant["lease_id"])
        route_id = p.job(jid)["route_id"]

        play = lease(x, 2, speaker_id=sid, purpose="playback", route_id=route_id)
        p.acquire(play, x.controller)
        p.command(sid, command(play))
        await p.work[play["lease_id"]]
        bad = await client.delete(
            server.make_url(f"/v1/leases/{play['lease_id']}"),
            params={
                "device_key": play["device_key"],
                "generation": "2",
                "disconnect": "maybe",
            },
        )
        assert bad.status == 422
        assert p.book.get(play["lease_id"])["status"] == "active"
        assert play["lease_id"] not in p.disconnecting

        ok = await client.delete(
            server.make_url(f"/v1/leases/{play['lease_id']}"),
            params={
                "device_key": play["device_key"],
                "generation": "2",
                "disconnect": "true",
            },
        )
        assert ok.status == 200
        assert play["lease_id"] not in p.disconnecting

        # Tombstone (no prior acquire) does not leak into disconnecting.
        ghost = lease(x, 3, speaker_id=sid, purpose="playback", route_id=route_id)
        reply = await client.delete(
            server.make_url(f"/v1/leases/{ghost['lease_id']}"),
            params={
                "device_key": ghost["device_key"],
                "generation": "3",
                "disconnect": "true",
            },
        )
        assert reply.status == 200
        assert ghost["lease_id"] not in p.disconnecting


async def test_edit_disconnect_skipped_when_adapter_busy(lab):
    x = await lab()
    grant = lease(x)
    c = await candidate(x)
    x.p.acquire(grant, x.controller)
    sid = grant["speaker_id"]
    b = {k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")}
    b.update(
        request_id=uid(),
        scan_id=c["scan_id"],
        candidate_id=c["candidate_id"],
        name_revision=1,
        keep_connected=True,
    )
    jid = x.p.pair(b, None)["job_id"]
    await x.p.work[grant["lease_id"]]
    await x.p.wait_release(grant["lease_id"])
    route_id = x.p.job(jid)["route_id"]

    # Another speaker owns the adapter while editing keep_connected -> False.
    other = lease(x, 1, device_key="af" * 32, speaker_id=uid(), purpose="pair")
    x.p.acquire(other, x.controller)
    updated = await x.p.edit(
        sid,
        route_id,
        {"name_revision": 2, "display_name": "방", "keep_connected": False},
    )
    assert updated["keep_connected"] is False
    assert not x.radio.disconnected
    assert updated["connection"] == "connected"


async def test_peer_fallback_succeeds_even_if_peer_deleted_mid_disconnect(lab):
    x = await lab()
    addr_a = "12:34:56:78:90:AB"
    addr_b = "12:34:56:78:90:AC"
    scan = x.p.scans.start({"onboard"})
    x.p.scans.observe("onboard", {"address": addr_a, "sink": True, "name": "A"})
    x.p.scans.observe("onboard", {"address": addr_b, "sink": True, "name": "B"})
    found = {c["address_suffix"]: c for c in x.p.scans.result(scan)["candidates"]}

    async def pair_one(gen, cand, keep):
        grant = lease(x, gen, device_key=cand["device_key"], speaker_id=uid())
        x.p.acquire(grant, x.controller)
        b = {
            k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")
        }
        b.update(
            request_id=uid(),
            scan_id=scan,
            candidate_id=cand["candidate_id"],
            name_revision=1,
            keep_connected=keep,
        )
        jid = x.p.pair(b, None)["job_id"]
        await x.p.work[grant["lease_id"]]
        await x.p.wait_release(grant["lease_id"])
        return grant["speaker_id"], x.p.job(jid)["route_id"], cand["device_key"]

    sid_a, _, _ = await pair_one(1, found["90:AB"], True)
    sid_b, route_b, key_b = await pair_one(1, found["90:AC"], False)
    x.p.speakers[sid_a] = {"connection": "connected"}
    x.radio.disconnected.clear()
    attempts = 0

    async def delete_peer_on_disconnect(a, address):
        x.radio.disconnected.append((a, address))
        if address == addr_a:
            with x.p.db:
                x.p.db.execute("DELETE FROM routes WHERE sid=?", (sid_a,))
        return True

    async def connect_after_free(a, address, valid):
        nonlocal attempts
        if address == addr_b:
            attempts += 1
            if attempts == 1:
                raise Fault("disconnected")
        x.radio.connections.append((a, address))

    x.radio.disconnect = delete_peer_on_disconnect
    x.radio.connect = connect_after_free
    play_b = lease(
        x,
        2,
        device_key=key_b,
        speaker_id=sid_b,
        purpose="playback",
        route_id=route_b,
    )
    x.p.acquire(play_b, x.controller)
    x.p.command(sid_b, command(play_b))
    await x.p.work[play_b["lease_id"]]
    assert attempts == 2
    assert x.radio.disconnected == [("onboard", addr_a)]
    assert x.p.speaker(sid_b)["playback"] == "playing"


async def test_local_registration_and_replug(lab):
    from dataclasses import replace

    x = await lab()
    y = await lab()
    a = "pw-" + "a" * 64
    output = {
        "adapter_id": a,
        "name": "Office",
        "output_type": "HDMI",
        "available": True,
    }

    def discover(p):
        p.scans.adapters[a] = output
        scan = p.scans.start({a})
        return p.scans.result(scan)["candidates"][0]

    p = x.p
    c = discover(p)
    assert c["capability"] == "local_output"
    assert c["device_key"] != discover(y.p)["device_key"]
    grant = lease(x, adapter_id=a, device_key=c["device_key"])
    sid = grant["speaker_id"]
    p.acquire(grant, x.controller)
    b = {k: grant[k] for k in ("lease_id", "generation", "device_key", "speaker_id")}
    b.update(
        request_id=uid(),
        scan_id=c["scan_id"],
        candidate_id=c["candidate_id"],
        name_revision=1,
    )
    job = p.pair(b, None)
    await p.work[grant["lease_id"]]
    await p.wait_release(grant["lease_id"])
    route = p.job(job["job_id"])["route_id"]
    play = lease(
        x,
        2,
        adapter_id=a,
        device_key=c["device_key"],
        speaker_id=sid,
        route_id=route,
        purpose="playback",
    )
    p.acquire(play, x.controller)
    p.command(sid, command(play))
    await p.work[play["lease_id"]]
    assert x.radio.plays == [sid]
    del p.scans.adapters[a]
    p.tick(False, False)
    await p.wait_release(play["lease_id"])
    p.runtime = replace(
        p.runtime,
        output_options=lambda adapter, address: (
            ["48000"] if adapter == address == a else []
        ),
    )
    assert p.speaker(sid)["output_options"] == []
    assert p.speaker(sid)["connection"] == "disconnected"
    assert discover(p)["device_key"] == c["device_key"]
    assert p.speaker(sid)["connection"] == "connected"
    assert p.speaker(sid)["output_options"] == ["48000"]
    assert not (
        x.radio.started or x.radio.pairs or x.radio.connections or x.radio.disconnected
    )


async def test_output_snapshot_failure_and_removal(lab):
    from dataclasses import replace

    x = await lab()
    output = {"adapter_id": "pw-example", "available": True, "output_type": "AUX"}
    probe = AsyncMock(side_effect=[[output], TimeoutError(), []])
    x.p.runtime = replace(x.p.runtime, outputs=probe)
    await x.p.refresh()
    await x.p.refresh()
    assert "pw-example" in x.p.scans.available()
    await x.p.refresh()
    assert "pw-example" not in x.p.scans.available()


async def test_delay_updates_without_connection_change(lab):
    from dataclasses import replace

    x = await lab()
    sid, _ = await kept(x)
    report = {"reporting": "available", "current_ms": 0}
    x.p.runtime = replace(x.p.runtime, output_delay=lambda a, d: report.copy())
    await x.p.refresh()
    assert x.p.speaker(sid)["a2dp_delay"] == report
    await x.p.refresh()
    assert heard(x) == ["connected"]
    report["current_ms"] = 130.5
    await x.p.refresh()
    assert heard(x) == ["connected", "connected"]
    x.radio.link = False
    await x.p.refresh()
    assert "a2dp_delay" not in x.p.speaker(sid)


SPEAKER = ("onboard", "12:34:56:78:90:AB")


@pytest.fixture
async def visitor(lab):
    """An idle speaker with keep_connected off that connects by itself."""
    x = await lab()
    x.sid, x.route = await kept(x)
    await x.p.edit(
        x.sid,
        x.route,
        {"name_revision": 2, "display_name": None, "keep_connected": False},
    )
    x.quiet = True
    x.p.runtime = replace(x.p.runtime, quiet=lambda a, address: x.quiet)
    x.radio.disconnected.clear()

    async def later(seconds=QUIET):
        x.clock[0] += seconds
        await x.p.refresh()
        await x.p.end_unwanted()
        return len(x.radio.disconnected)

    x.later = later
    assert await later(0) == 0
    return x


async def test_ends_a_silent_link_nobody_asked_for(visitor):
    x = visitor
    assert await x.later(QUIET - 1) == 0  # An app may be about to play.
    assert await x.later(1) == 1
    assert x.radio.disconnected == [SPEAKER]
    assert not x.p.removing
    x.radio.link = False
    await x.p.refresh()
    assert x.p.speaker(x.sid)["connection"] == "disconnected"
    assert await x.later() == 1


async def test_sound_restarts_the_wait(visitor):
    x = visitor
    x.quiet = False
    assert await x.later() == 0
    x.quiet = True
    assert await x.later(0) == 0  # Paused just now.
    assert await x.later(QUIET - 1) == 0
    assert await x.later(1) == 1


@pytest.mark.parametrize(
    "reason",
    [
        "keep",
        "unsupported",
        "bluez",
        "pipewire",
        "maintenance",
        "terminal",
        "adapter",
        "search",
    ],
)
async def test_leaves_the_link_alone(visitor, monkeypatch, reason):
    x = visitor
    if reason == "keep":
        await x.p.edit(
            x.sid,
            x.route,
            {"name_revision": 3, "display_name": None, "keep_connected": True},
        )
    elif reason == "unsupported":
        x.p.runtime = replace(x.p.runtime, quiet=None)
    elif reason in ("bluez", "pipewire"):

        async def down():
            raise OSError

        if reason == "bluez":
            monkeypatch.setattr(x.radio, "adapters", down)
        else:
            x.p.runtime = replace(x.p.runtime, outputs=down)
    elif reason == "maintenance":
        x.p.maintenance = True
    elif reason == "terminal":
        x.p.local.add("onboard")
    elif reason == "search":
        x.p.scans.start({"onboard"})
        await asyncio.sleep(0)
    else:
        x.radio.available = ["usb"]
    assert await x.later() == await x.later() == 0
    if reason == "search":
        x.p.tick(False, False)
        assert "onboard" in x.p.scans.tasks  # Still searching.


async def test_never_interrupts_a_lease(visitor):
    x = visitor
    play = lease(x, 2, speaker_id=x.sid, purpose="playback", route_id=x.route)
    x.p.acquire(play, x.controller)
    await x.p.end_unwanted()
    x.clock[0] += QUIET
    await x.p.end_unwanted()
    assert not x.radio.disconnected


@pytest.mark.parametrize("wanted", ["leases", "scans"])
async def test_requests_wait_for_the_disconnect(visitor, monkeypatch, wanted):
    x = visitor
    x.radio.available = ["onboard"]
    # A second silent speaker on the same adapter must not get in between.
    with x.p.db:
        body = json.loads(x.p.db.execute("SELECT body FROM routes").fetchone()[0])
        body.update(speaker_id=uid(), route_id=uid(), device_key="cd" * 32)
        x.p.db.execute(
            "INSERT INTO routes VALUES(?,?,?,?,?)",
            (
                body["speaker_id"],
                body["device_key"],
                json.dumps(body),
                "12:34:56:78:90:AC",
                0,
            ),
        )
    await x.later(0)
    play = lease(x, 2, speaker_id=x.sid, purpose="playback", route_id=x.route)
    started, finish = asyncio.Event(), asyncio.Event()

    async def disconnect(a, address):
        x.radio.disconnected.append((a, address))
        started.set()
        await finish.wait()
        return True

    monkeypatch.setattr(x.radio, "disconnect", disconnect)
    api = Control(x.p.runtime)
    api.proxy = x.p
    monkeypatch.setattr(api, "authorized", lambda r: True)
    async with TestServer(api.app()) as server, ClientSession() as client:
        ending = asyncio.create_task(x.later())
        await started.wait()
        asked = asyncio.create_task(
            client.post(
                server.make_url("/v1/" + wanted),
                json=play if wanted == "leases" else {},
            )
        )
        await asyncio.sleep(0.1)
        assert not asked.done() and not x.p.book.live()
        finish.set()
        reply = await asked
        assert reply.status == (201 if wanted == "leases" else 202), await reply.text()
        assert await ending == 1 and not x.p.parting
        assert await x.later() == 1  # The adapter is in use now.
        for item in x.p.book.live():
            x.p.release(item)


async def test_gives_up_on_a_speaker_that_keeps_connecting(visitor, capsys):
    x = visitor
    for _ in range(12):
        await x.later()
    assert len(x.radio.disconnected) == 3
    assert "keeps connecting" in capsys.readouterr().out
    assert await x.later(WINDOW) == 4


async def test_monitor_survives_a_failed_disconnect(visitor, monkeypatch, capsys):
    x = visitor

    async def fail(a, address):
        raise RuntimeError

    monkeypatch.setattr(x.radio, "disconnect", fail)
    x.clock[0] += QUIET
    task = asyncio.create_task(x.p.monitor())
    async with asyncio.timeout(2):
        while "Idle disconnect failed" not in capsys.readouterr().out:
            await asyncio.sleep(0.01)
    assert not task.done() and not x.p.removing
    task.cancel()


async def test_device_volume_command_is_scoped_and_never_falls_back(lab):
    from test_devices import FakeDeviceRadio

    from bluadio.devices import DeviceManager, _DeviceRecord

    x = await lab()
    p = x.p
    grant = await register(x)
    p.acquire(grant, x.controller)
    sid, lid = grant["speaker_id"], grant["lease_id"]
    p.command(sid, command(grant))
    await p.work[lid]
    initial = p.speaker(sid)["volume"]
    radio = FakeDeviceRadio()
    writes = []
    epoch = uid()
    did = uid()
    address = "12:34:56:78:90:AB"
    manager = DeviceManager(x.db.identity(), x.db, radio, lambda: x.clock[0])
    rec = _DeviceRecord(
        did,
        grant["device_key"],
        "onboard",
        address,
        sid,
        False,
        1,
        "Speaker",
        None,
        ["avrcp"],
        "off",
        [],
        connected=True,
        connection_epoch=epoch,
    )
    manager._records[did] = rec
    manager.avrcp.on_connected(did, epoch)
    manager.observe_avrcp_volume(
        did, connection_epoch=epoch, raw_volume=40, available=True, signal_seq=1
    )
    radio.can_write_device_volume = lambda a, addr: (a, addr) == ("onboard", address)

    async def write(adapter, addr, raw, *, valid, before_write):
        assert valid()
        before_write()
        writes.append((adapter, addr, raw))
        if raw == 127:
            raise Fault("outcome_unknown", 409)
        return raw

    radio.write_device_volume = write
    p.set_device_volume = manager.set_device_volume
    p.mark_mpv_volume = manager.mark_mpv_volume
    x.radio.command = AsyncMock(return_value={"volume": 0.3})

    async def send(n, volume, connection=epoch):
        b = command(grant, n, "volume_set")
        b["args"] = {
            "volume": volume,
            "volume_axis": "device",
            "connection_epoch": connection,
        }
        receipt = p.command(sid, b)
        await p.work[lid]
        assert p.command(sid, b) == receipt
        return p.book.request(b["request_id"])

    assert (await send(2, 0.5))["error_code"] == "volume_axis_locked"
    assert (await send(3, 40 / 127))["status"] == "succeeded"
    assert writes == []
    assert (await send(4, 0.5))["status"] == "succeeded"
    assert writes == [("onboard", address, 64)]
    assert p.speaker(sid)["volume"] == initial
    status = manager.get_device(did)["avrcp_volume"]
    assert status["write_enabled"] and status["volume_axis"] == "device"
    assert status["raw_volume"] == 64
    different_gain = command(grant, 5)
    different_gain["args"]["volume"] = 0.9
    with pytest.raises(Fault, match="volume_axis_locked"):
        p.command(sid, different_gain)
    assert (await send(5, 0.5, uid()))["error_code"] == "route_mismatch"
    assert (await send(6, 1))["error_code"] == "outcome_unknown"
    rec.enabled_features = []
    assert (await send(7, 0.5))["status"] == "failed"
    assert len(writes) == 2
    x.radio.command.assert_not_awaited()
    assert p.book.valid(lid)
    for n, target in [(8, 0.3), (9, initial), (10, 0.3)]:
        b = command(grant, n, "volume_set")
        b["args"] = {"volume": target}
        p.command(sid, b)
        await p.work[lid]
        if n == 8:
            assert p.book.request(b["request_id"])["error_code"] == "volume_axis_locked"
        if n < 10:
            x.radio.command.assert_not_awaited()
            assert p.speaker(sid)["volume"] == initial
    x.radio.command.assert_awaited_once()
    assert p.speaker(sid)["volume"] == 0.3
    assert manager.get_device(did)["avrcp_volume"]["volume_axis"] == "mpv"
    await manager.stop()


async def test_new_play_supersedes_queued_device_volume_selection(lab):
    x = await lab()
    p = x.p
    grant = await register(x)
    p.acquire(grant, x.controller)
    sid, lid = grant["speaker_id"], grant["lease_id"]
    p.command(sid, command(grant))
    await p.work[lid]
    p.set_device_volume = AsyncMock()
    select = command(grant, 2, "volume_set")
    select["args"] = {"volume_axis": "device", "volume": 0.2, "connection_epoch": uid()}
    play = command(grant, 3)
    play["args"]["volume"] = 0.4
    async with p.locks[lid]:
        p.command(sid, select)
        p.command(sid, play)
    await p.work[lid]
    p.set_device_volume.assert_not_awaited()
    assert lid not in p.device_volume_leases
    assert p.book.request(select["request_id"])["error_code"] == "cancelled"
    assert p.book.request(play["request_id"])["status"] == "succeeded"
