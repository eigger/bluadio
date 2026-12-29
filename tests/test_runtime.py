import asyncio
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import Mock

from bluadio.cli import serve
from bluadio.runtime import Database, Runtime


def test_examples():
    data = json.loads(Path("tests/fixtures/v1.json").read_text())
    paths = set(
        re.findall(
            r"(?:GET|PUT|POST|DELETE|PATCH) /v1/[a-z_{}/-]+",
            Path("DESIGN.md").read_text(encoding="utf8"),
        )
    )
    assert len(paths) == 22
    assert paths == data["http"].keys()
    assert data["events"][0]["data"] == data["http"]["GET /v1/state"]["response"]
    assert [e["seq"] for e in data["gap"]] == [0, 2]
    assert {e["status"] for e in data["errors"]} == {401, 403, 404, 409, 412, 422}
    assert (
        data["duplicate"]["replay"]["body"]["request_id"]
        == data["duplicate"]["conflict"]["request_id"]
    )


async def test_no_host_actions():
    stop = asyncio.Event()
    fake = Mock()
    stop.set()
    await serve(Runtime(fake, lambda: 0, fake, fake, fake), stop)
    assert len(fake.mock_calls) == 1
    fake.identity.assert_called_once()


async def test_cli(tmp_path):
    assert subprocess.check_output(["bluadio", "--version"]).strip()
    path = tmp_path / "empty"
    ids = []
    for _ in range(2):
        proc = await asyncio.create_subprocess_exec(
            "bluadio", "serve", "--data-dir", str(path), stdout=asyncio.subprocess.PIPE
        )
        try:
            assert proc.stdout and b"ready" in await asyncio.wait_for(
                proc.stdout.readline(), 5
            )
        finally:
            if proc.returncode is None:
                proc.terminate()
            assert await asyncio.wait_for(proc.wait(), 5) == 0
        db = Database(path / "state.sqlite")
        ids.append(db.identity())
        db.db.close()
    assert ids[0] == ids[1]
