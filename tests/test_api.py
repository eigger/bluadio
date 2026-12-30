import asyncio
import base64
import hashlib
import ssl
import subprocess
from uuid import uuid4

import pytest
from aiohttp import ClientSession, Fingerprint, WSMsgType
from aiohttp.test_utils import TestServer

from bluadio.api import Control
from bluadio.runtime import Database, Runtime


async def test_https(tmp_path):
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
    now = 0
    db = Database(tmp_path / "test.db")
    service = Control(Runtime(db, lambda: now))
    server = TestServer(service.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            url = server.make_url("/v1/enroll")
            body = {
                "code": service.issue(),
                "controller_id": str(uuid4()),
                "device_key_secret": base64.b64encode(bytes(32)).decode(),
                "media_origins": [],
            }

            async def enroll():
                return await client.post(url, json=body, ssl=pin)

            now = 600
            assert (await enroll()).status == 401
            code = service.issue()
            for _ in range(5):
                assert (await enroll()).status == 401
            body["code"] = code
            assert (await enroll()).status == 401
            body["code"] = service.issue()
            result = await (await enroll()).json()
            assert result["scopes"] == ["control", "update"]
            assert (await enroll()).status == 401
            headers = {"Authorization": "Bearer " + result["token"]}
            state = server.make_url("/v1/state")
            assert (await client.get(state, ssl=pin)).status == 401
            assert (
                await client.delete(server.make_url("/v1/session"), ssl=pin)
            ).status == 401
            from aiohttp import WSServerHandshakeError

            events = server.make_url("/v1/events")
            with pytest.raises(WSServerHandshakeError) as refused:
                await client.ws_connect(events, ssl=pin)
            assert refused.value.status == 401
            for field, value in (
                ("controller_id", str(uuid4())),
                ("device_key_secret", base64.b64encode(bytes(range(32))).decode()),
            ):
                body["code"] = service.issue()
                old = body[field]
                body[field] = value
                assert (await enroll()).status == 403
                body[field] = old
                assert (await client.get(state, ssl=pin, headers=headers)).status == 200
            async with client.ws_connect(events, ssl=pin, headers=headers) as previous:
                await previous.receive_json()
                body["code"] = service.issue()
                pending = asyncio.create_task(enroll())
                assert (await previous.receive(timeout=3)).type == WSMsgType.CLOSE
                replacement = await (await pending).json()
            assert (await client.get(state, ssl=pin, headers=headers)).status == 401
            headers = {"Authorization": "Bearer " + replacement["token"]}
            snapshot = await (await client.get(state, ssl=pin, headers=headers)).json()
            async with client.ws_connect(
                server.make_url("/v1/events"), ssl=pin, headers=headers
            ) as ws:
                assert (await ws.receive_json())["data"] == snapshot

                body["code"] = service.issue()
                revoke = asyncio.create_task(
                    client.delete(
                        server.make_url("/v1/session"), ssl=pin, headers=headers
                    )
                )
                assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                assert (await revoke).status == 204
            assert (await client.get(state, ssl=pin, headers=headers)).status == 401
            assert (await enroll()).status == 200
            body["code"] = service.issue()
            await service.revoke()
            assert (await enroll()).status == 401
    finally:
        await server.close()
        db.db.close()


async def test_plain_http(tmp_path):
    db = Database(tmp_path / "plain.db")
    service = Control(Runtime(db, lambda: 0))
    try:
        async with TestServer(service.app()) as server, ClientSession() as client:
            assert (
                await client.post(server.make_url("/v1/enroll"), json={})
            ).status == 403
    finally:
        db.db.close()


async def test_close_concurrently(tmp_path):
    db = Database(tmp_path / "close.db")
    service = Control(Runtime(db, lambda: 0))
    barrier = asyncio.Barrier(3)

    class Slow:
        async def close(self, code):
            await barrier.wait()

    try:
        service.clients.update(Slow() for _ in range(3))
        await asyncio.wait_for(service.close(service.app()), 1)
    finally:
        db.db.close()
