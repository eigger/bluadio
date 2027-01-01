import asyncio
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import Mock

from bluadio.api import Control
from bluadio.cli import ask
from bluadio.runtime import Database, Runtime


def test_examples():
    data = json.loads(Path("tests/fixtures/v1.json").read_text())
    paths = set(
        re.findall(
            r"(?:GET|PUT|POST|DELETE|PATCH) /v1/[a-z_{}/-]+",
            Path("DESIGN.md").read_text(encoding="utf8"),
        )
    )
    assert len(paths) == 23
    assert paths == data["http"].keys()
    assert data["events"][0]["data"] == data["http"]["GET /v1/state"]["response"]
    assert [e["seq"] for e in data["gap"]] == [0, 2]
    assert {e["status"] for e in data["errors"]} == {401, 403, 404, 409, 412, 422}
    assert (
        data["duplicate"]["replay"]["body"]["request_id"]
        == data["duplicate"]["conflict"]["request_id"]
    )


async def test_no_host_actions():
    fake = Mock()
    device = Mock()
    Control(Runtime(fake, lambda: 0, device, device, device)).state()
    assert not device.mock_calls


async def test_cli(tmp_path):
    assert subprocess.check_output(["bluadio", "--version"]).strip()
    path = tmp_path / "empty"
    ids = []
    for _ in range(2):
        proc = await asyncio.create_subprocess_exec(
            "bluadio",
            "serve",
            "--port",
            "0",
            "--data-dir",
            str(path),
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert proc.stdout and b"ready" in await asyncio.wait_for(
                proc.stdout.readline(), 5
            )
            report = await ask(path / "control.sock", "doctor")
            assert report["address"][0][1] > 0 and report["sqlite"] and report["tls"]
            assert report["bluetooth_diagnostics"]["devices"] == []
            assert "bluetooth_diagnostics" not in await ask(
                path / "control.sock", "health"
            )
        finally:
            if proc.returncode is None:
                proc.terminate()
            assert await asyncio.wait_for(proc.wait(), 5) == 0
        db = Database(path / "state.sqlite")
        ids.append(db.identity())
        db.db.close()
    assert ids[0] == ids[1]
