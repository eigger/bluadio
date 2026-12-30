"""Exercise the peer's transport and lease coordinator with three real TLS endpoints."""

import asyncio
import base64
import importlib
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from aiohttp import ClientSession
from aiohttp.test_utils import TestServer

from bluadio.api import Control
from bluadio.runtime import Database, Runtime
from bluadio.tls import server_context


def uid():
    return str(uuid4())


async def main():
    peer = ModuleType("peer")
    peer.__path__ = [str(Path(sys.argv[1]).resolve())]
    sys.modules["peer"] = peer
    api = importlib.import_module("peer.api")
    sessions = importlib.import_module("peer.sessions")
    sessions.Records = lambda *args, **kw: SimpleNamespace(
        async_save=AsyncMock(), async_load=AsyncMock(return_value=None)
    )
    fake = importlib.import_module("test_proxy").Fake
    controller = uid()
    entry = SimpleNamespace(
        entry_id=uid(),
        data={"controller_id": controller, "speakers": {}},
        async_create_background_task=lambda hass, coro, name: asyncio.create_task(coro),
    )
    bridges = {}
    hardware = {}
    async with AsyncExitStack() as stack:
        http = await stack.enter_async_context(ClientSession())
        for _ in range(3):
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            ctx, pin = server_context(folder, None)
            db = Database(folder / "state.sqlite")
            stack.callback(db.db.close)
            radio = fake()
            control = Control(Runtime(db, time.monotonic, radio, radio))
            server = TestServer(control.app())
            await server.start_server(ssl=ctx)
            stack.push_async_callback(server.close)
            base = str(server.make_url("/")).rstrip("/")
            reply = await api.Client(http, base, pin).request(
                "POST",
                "enroll",
                {
                    "code": control.issue(),
                    "controller_id": controller,
                    "device_key_secret": base64.b64encode(bytes(32)).decode(),
                    "media_origins": ["https://ha.example"],
                },
            )
            bid = reply["bridge_id"]
            client = api.Client(http, base, pin, reply["token"])
            stream = client.events()
            stack.push_async_callback(stream.aclose)
            snapshot = await anext(stream)
            assert snapshot["type"] == "snapshot"
            bridges[bid] = SimpleNamespace(
                last_update_success=True,
                data=snapshot["data"],
                client=client,
                stream=stream,
            )
            hardware[bid] = radio
        rt = sessions.Sessions(None, entry, bridges)
        await rt.load()
        sid = uid()
        routes = {}
        keys = set()
        for bid, bridge in bridges.items():
            client = bridge.client
            stream = bridge.stream
            await client.request("POST", "scans", {"adapter_id": "onboard"})
            event = await anext(stream)
            assert event["type"] == "discovery.updated"
            c = event["data"]
            key = c["device_key"]
            keys.add(key)
            rt.data["pending"][key] = {}
            owner = await rt.acquire(key, sid, bid, "onboard")
            request = {
                "scan_id": c["scan_id"],
                "candidate_id": c["candidate_id"],
                "device_key": key,
                "speaker_id": sid,
                "lease_id": owner["lease_id"],
                "generation": owner["generation"],
                "request_id": uid(),
                "name_revision": 1,
            }
            job = await client.request("POST", "pairings", request)
            assert job == await client.request("POST", "pairings", request)
            while True:
                result = await client.request("GET", "pairings/" + job["job_id"])
                if result["status"] != "pending":
                    break
                await asyncio.sleep(0.01)
            assert result["status"] == "succeeded"
            routes[bid] = result["route_id"]
            await rt.release(key)
        assert len(keys) == 1 and not any(r.plays for r in hardware.values())
        assert [len(r.connections) for r in hardware.values()] == [1, 1, 1]
        for r in hardware.values():
            r.connections.clear()
        first, second, third = bridges
        owner = await rt.acquire(key, sid, first, "onboard", routes[first])
        await rt.command(key, "play_url", {"url": "https://ha.example/mock"})
        client = bridges[first].client
        while (await client.lookup(owner["command_id"]))["status"] == "pending":
            await asyncio.sleep(0.01)
        assert [len(r.plays) for r in hardware.values()] == [1, 0, 0]
        hardware[first].confirm = False
        try:
            await rt.release(key)
        except api.BridgeError:
            pass
        else:
            raise AssertionError("Unconfirmed release was accepted")
        try:
            await rt.acquire(key, sid, second, "onboard", routes[second])
        except api.BridgeError:
            pass
        else:
            raise AssertionError("Unsafe failover")
        hardware[first].confirm = True
        await rt.release(key)
        await rt.acquire(key, sid, second, "onboard", routes[second])
        await rt.release(key)
        assert [len(r.connections) for r in hardware.values()] == [1, 0, 0]
    print("HA transport and session coordinator with three proxies passed")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), 25))
