"""Run under HA's Python (-B), with the service CLI on PATH."""

import asyncio
import base64
import json
import runpy
import secrets
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from aiohttp import ClientSession


@contextmanager
def service(root: Path):
    args = ["bluadio", "--data-dir", str(root)]

    def command(name):
        return json.loads(subprocess.check_output([*args, name], timeout=10))

    process = subprocess.Popen([*args, "serve", "--port", "0"], stdout=subprocess.PIPE)
    try:
        assert process.stdout and b"ready" in process.stdout.readline()
        status = command("status")
        yield command, "https://127.0.0.1:" + str(status["address"][0][1])
    finally:
        process.terminate()
        assert process.wait(timeout=10) == 0


async def check(root: Path, client, bridge_error):
    async with ClientSession() as session:
        with service(root) as (cli, url):
            setup = cli("enroll")
            pin = setup["fingerprint"]
            body = {
                "code": setup["code"],
                "controller_id": str(uuid4()),
                "device_key_secret": base64.b64encode(secrets.token_bytes(32)).decode(),
                "media_origins": ["http://ha.example:8123"],
            }
            result = await client(session, url, pin).request("POST", "enroll", body)
            token = result["token"]
            bridge = result["bridge_id"]
            api = client(session, url, pin, token)
            initial = await api.state(bridge)
            events = api.events()
            try:
                assert (await anext(events))["data"] == initial
                await api.request("PUT", "discovery", {"enabled": False})
                update = await anext(events)
                assert update["seq"] == 1 and update["data"] == {"enabled": False}
            finally:
                await events.aclose()
            assert cli("doctor")["sqlite"]
        with service(root) as (cli, url):
            api = client(session, url, pin, token)
            restored = await api.state(bridge)
            assert (
                not restored["discovery_enabled"]
                and restored["epoch"] != initial["epoch"]
            )
            pending = cli("enroll")
            assert pending["fingerprint"] == pin
            assert cli("revoke")["revoked"]
            body["code"] = pending["code"]
            for request in (api.state(bridge), api.request("POST", "enroll", body)):
                try:
                    await request
                except bridge_error as exc:
                    assert "401" in str(exc)
                else:
                    raise AssertionError("Revocation ineffective")
        with service(root) as (cli, url):
            assert not cli("status")["registered"]


async def main():
    module = runpy.run_path(sys.argv[1])
    with tempfile.TemporaryDirectory() as root:
        async with asyncio.timeout(30):
            await check(Path(root), module["Client"], module["BridgeError"])
    print("Pinned HA client smoke passed")


if __name__ == "__main__":
    asyncio.run(main())
