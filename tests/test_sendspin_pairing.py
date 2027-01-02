"""Interoperate with the real Sendspin server on an ephemeral loopback port."""

import asyncio
from uuid import uuid4

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from bluadio.runtime import Database
from bluadio.sendspin_client import AioSendspinTransport


@pytest.mark.parametrize("expire", [False, True])
async def test_pair_and_reconnect(tmp_path, expire, monkeypatch):
    from aiosendspin.models.types import PairingCodeFormat, PairMethod
    from aiosendspin.noise.keys import Identity
    from aiosendspin.noise.pairing import PairingAbortError, PairingAttempt
    from aiosendspin.noise.trust_store import InMemoryServerPairingStore
    from aiosendspin.server.server import SendspinServer

    ident = Identity.generate()
    store = InMemoryServerPairingStore()
    server = SendspinServer(
        asyncio.get_running_loop(), ident, "Test", pairing_store=store
    )
    app = web.Application()
    app.router.add_get("/sendspin", server.on_client_connect)
    db = Database(tmp_path / "test.sqlite")
    sid, flow = str(uuid4()), str(uuid4())
    transport = AioSendspinTransport(db, state_dir=tmp_path)

    async def enter_code():
        async with asyncio.timeout(5):
            while True:
                data = await transport.pairing(sid, "status", flow)
                if data["status"] == "code":
                    if expire:
                        code_seen.set()
                        await asyncio.Event().wait()
                    return data["code"].replace("-", "")
                await asyncio.sleep(0.01)

    async with TestServer(app) as ws:
        url = str(ws.make_url("/sendspin").with_scheme("ws"))
        args = (sid, db.sendspin_client_id(sid), "Test Speaker", url, ident.peer_id, {})
        try:
            async with asyncio.timeout(12):
                code_seen = asyncio.Event()
                if expire:
                    monkeypatch.setattr(
                        "bluadio.sendspin_client.PAIRING_DISPLAY_SECONDS", 1
                    )
                await transport.connect(*args)
                assert await transport.pairing(sid, "start", flow) == {
                    "status": "waiting"
                }
                cid = transport.protocol_client_id(sid)
                pairing = server.initiate_pairing(
                    cid,
                    PairingAttempt(
                        method=PairMethod.DYNAMIC_PAIRING_CODE,
                        pairing_format=PairingCodeFormat.DIGITS,
                        pairing_code_provider=enter_code,
                    ),
                )
                if expire:
                    with pytest.raises(PairingAbortError):
                        await pairing
                    assert code_seen.is_set()
                    assert await transport.pairing(sid, "status", flow) == {
                        "status": "expired"
                    }
                    return
                await pairing
                assert await transport.pairing(sid, "status", flow) == {
                    "status": "paired"
                }
                await transport.disconnect(sid)
                transport = AioSendspinTransport(db, state_dir=tmp_path)
                await transport.connect(*args)
                assert await transport.pairing(sid, "start", str(uuid4())) == {
                    "status": "paired"
                }
                assert transport.protocol_client_id(sid) == cid
        finally:
            await transport.disconnect(sid)
            await server.close()
            db.db.close()
