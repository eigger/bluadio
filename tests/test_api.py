import base64
import hashlib
import ssl
import subprocess
from uuid import uuid4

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
            assert result["scopes"] == ["control"]
            assert (await enroll()).status == 401
            headers = {"Authorization": "Bearer " + result["token"]}
            state = server.make_url("/v1/state")
            assert (await client.get(state, ssl=pin)).status == 401
            snapshot = await (await client.get(state, ssl=pin, headers=headers)).json()
            async with client.ws_connect(
                server.make_url("/v1/events"), ssl=pin, headers=headers
            ) as ws:
                assert (await ws.receive_json())["data"] == snapshot
                import asyncio

                revoke = asyncio.create_task(
                    client.delete(
                        server.make_url("/v1/session"), ssl=pin, headers=headers
                    )
                )
                assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                assert (await revoke).status == 204
            assert (await client.get(state, ssl=pin, headers=headers)).status == 401
    finally:
        await server.close()
        db.db.close()
