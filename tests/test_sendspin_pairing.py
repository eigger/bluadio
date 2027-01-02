"""Interoperate with the real Sendspin server on an ephemeral loopback port."""

import asyncio
from uuid import uuid4

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from bluadio.runtime import Database
from bluadio.sendspin_client import AioSendspinTransport, probe_sendspin_server


@pytest.mark.parametrize("mode", ["pair", "cancel", "expire"])
async def test_pair_and_reconnect(tmp_path, mode, monkeypatch):
    from aiosendspin.models.types import PairMethod
    from aiosendspin.noise.driver import HandshakeAbortedError
    from aiosendspin.noise.keys import Identity
    from aiosendspin.noise.pairing import PairingAttempt
    from aiosendspin.noise.pairing_token import decode_psk_token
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

    async with TestServer(app) as ws:
        url = str(ws.make_url("/sendspin").with_scheme("ws"))
        paired_events: list[bool] = []
        args = (
            sid,
            db.sendspin_client_id(sid),
            "Test Speaker",
            url,
            ident.peer_id,
            {"pairing_changed": paired_events.append},
        )
        try:
            async with asyncio.timeout(12):
                if mode == "expire":
                    monkeypatch.setattr(
                        "bluadio.sendspin_client.PAIRING_TOKEN_SECONDS", 0.2
                    )
                await transport.connect(*args)
                assert transport.is_paired(sid) is False
                client = transport._clients[sid]
                assert client.implemented_pair_methods == frozenset(
                    {PairMethod.PAIRING_PSK}
                )
                started = await transport.pairing(sid, "start", flow)
                assert started["status"] == "token"
                assert started["token"].startswith("SP:0")
                assert started["expires_in"] >= 0
                tok = decode_psk_token(started["token"])
                cid = transport.protocol_client_id(sid)
                assert tok.client_id == cid
                assert await client.pairing_store.pairing_psk() is not None

                if mode == "cancel":
                    assert await transport.pairing(sid, "cancel", flow) == {
                        "status": "cancelled"
                    }
                    assert await client.pairing_store.pairing_psk() is None
                    assert await transport.pairing(sid, "status", flow) == {
                        "status": "expired"
                    }
                    with pytest.raises(HandshakeAbortedError):
                        await server.initiate_pairing(
                            cid,
                            PairingAttempt(
                                PairMethod.PAIRING_PSK,
                                client_id=tok.client_id,
                                pairing_psk=tok.pairing_psk,
                            ),
                        )
                    return

                if mode == "expire":
                    await asyncio.sleep(0.4)
                    assert await client.pairing_store.pairing_psk() is None
                    assert await transport.pairing(sid, "status", flow) == {
                        "status": "expired"
                    }
                    return

                # Calling start again with same flow id returns the same active token.
                again = await transport.pairing(sid, "start", flow)
                assert again["status"] == "token"
                assert again["token"] == started["token"]

                await server.initiate_pairing(
                    cid,
                    PairingAttempt(
                        PairMethod.PAIRING_PSK,
                        client_id=tok.client_id,
                        pairing_psk=tok.pairing_psk,
                    ),
                )
                # Background watcher pushes pairing_changed(True) without polling status.
                async with asyncio.timeout(3):
                    while paired_events != [True]:
                        await asyncio.sleep(0.05)
                assert transport.is_paired(sid) is True
                assert await client.pairing_store.pairing_psk() is None
                assert await transport.pairing(sid, "status", flow) == {
                    "status": "paired"
                }
                assert paired_events == [True]
                await transport.disconnect(sid)
                assert transport.is_paired(sid) is None
                transport = AioSendspinTransport(db, state_dir=tmp_path)
                await transport.connect(*args)
                assert transport.is_paired(sid) is True
                assert await transport.pairing(sid, "start", str(uuid4())) == {
                    "status": "paired"
                }
                assert paired_events == [True]
                assert transport.protocol_client_id(sid) == cid
        finally:
            await transport.disconnect(sid)
            await server.close()
            db.db.close()


async def test_probe_sendspin_server_reads_id_and_name_without_registering_client():
    from aiosendspin.noise.keys import Identity
    from aiosendspin.noise.trust_store import InMemoryServerPairingStore
    from aiosendspin.server.server import SendspinServer

    ident = Identity.generate()
    store = InMemoryServerPairingStore()
    server = SendspinServer(
        asyncio.get_running_loop(), ident, "Test MA", pairing_store=store
    )
    app = web.Application()
    app.router.add_get("/sendspin", server.on_client_connect)
    async with TestServer(app) as ws:
        url = str(ws.make_url("/sendspin").with_scheme("ws"))
        try:
            probed = await probe_sendspin_server(url, timeout_s=4.0)
            assert probed == {
                "server_id": ident.peer_id,
                "url": url,
                "name": "Test MA",
            }
            await asyncio.sleep(0.1)
            assert list(server.clients) == []
            assert list(server.connected_clients) == []
        finally:
            await server.close()


def test_parse_server_info_extracts_id_url_and_name():
    from zeroconf.asyncio import AsyncServiceInfo

    from bluadio.sendspin_client import SENDSPIN_SERVER_SERVICE, _parse_server_info

    info = AsyncServiceInfo(
        type_=SENDSPIN_SERVER_SERVICE,
        name=f"AbCd1234.{SENDSPIN_SERVER_SERVICE}",
        server="AbCd1234.local.",
        parsed_addresses=["192.0.2.10"],
        port=8929,
        properties={"name": "Music Assistant", "path": "/sendspin"},
    )
    assert _parse_server_info(info) == {
        "server_id": "AbCd1234",
        "url": "ws://192.0.2.10:8929/sendspin",
        "name": "Music Assistant",
        "host": "192.0.2.10",
        "port": 8929,
        "path": "/sendspin",
    }
    bad = AsyncServiceInfo(
        type_=SENDSPIN_SERVER_SERVICE,
        name=f"bad id.{SENDSPIN_SERVER_SERVICE}",
        server="bad.local.",
        parsed_addresses=["192.0.2.10"],
        port=8929,
        properties={"path": "/sendspin"},
    )
    assert _parse_server_info(bad) is None
    bad_path = AsyncServiceInfo(
        type_=SENDSPIN_SERVER_SERVICE,
        name=f"AbCd1234.{SENDSPIN_SERVER_SERVICE}",
        server="AbCd1234.local.",
        parsed_addresses=["192.0.2.10"],
        port=8929,
        properties={"path": "no-slash"},
    )
    assert _parse_server_info(bad_path) is None
