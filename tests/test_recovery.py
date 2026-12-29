import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

from bluadio.api import origins
from bluadio.runtime import Database, Session
from bluadio.tls import server_context


def test_migration_and_interrupted_commit(tmp_path):
    path = tmp_path / "state.sqlite"
    bridge = str(uuid4())
    old = sqlite3.connect(path)
    with old:
        old.execute(
            "CREATE TABLE identity(id INTEGER PRIMARY KEY,bridge_id TEXT NOT NULL)"
        )
        old.execute("INSERT INTO identity VALUES(1,?)", (bridge,))
        old.execute("PRAGMA user_version=1")
    old.close()
    path.chmod(0o600)
    db = Database(path)
    assert db.identity() == bridge
    first = Session(str(uuid4()), bytes(32), "original", [])
    db.save(first)
    with pytest.raises(RuntimeError):
        db.save(Session(str(uuid4()), bytes(32), "replacement", []))
    db.db.close()
    interrupted = subprocess.run(
        [
            sys.executable,
            "-c",
            """import sqlite3,sys,os
c=sqlite3.connect(sys.argv[1])
c.execute("UPDATE session SET token_hash='uncommitted'")
c.execute("DELETE FROM identity")
os._exit(23)""",
            path,
        ]
    )
    assert interrupted.returncode == 23
    recovered = Database(path)
    assert recovered.identity() == bridge and recovered.session() == first
    recovered.db.close()


def test_certificate(tmp_path):
    _, pin = server_context(tmp_path, None)
    pem = tmp_path / "server.pem"
    assert pem.stat().st_mode & 0o077 == 0
    assert server_context(tmp_path, pin)[1] == pin
    with pytest.raises(RuntimeError, match="changed"):
        server_context(tmp_path, "wrong")
    pem.unlink()
    with pytest.raises(RuntimeError, match="Missing"):
        server_context(tmp_path, pin)
    assert not pem.exists()


@pytest.mark.parametrize(
    "value",
    [
        "https://user@example.org",
        "file:///tmp/test",
        "https://ha/path",
        "https://ha?token=x",
        "http://ha:0",
        "https://ha#x",
        "http://ha\\a",
        "https://ha/../",
    ],
)
def test_invalid_origin(value):
    with pytest.raises(ValueError):
        origins([value])


def test_allowed_origins():
    allowed = ["http://ha.local:8123", "https://[::1]"]
    assert origins(allowed) == allowed


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "permissions", "journal"])
def test_unsafe_restore(tmp_path, kind):
    path = tmp_path / "state.sqlite"
    other = tmp_path / "other"
    other.write_bytes(b"untouched")
    other.chmod(0o600)
    if kind == "symlink":
        path.symlink_to(other)
    elif kind == "hardlink":
        path.hardlink_to(other)
    elif kind == "permissions":
        path.touch()
        path.chmod(0o644)
    else:
        (tmp_path / "state.sqlite-journal").symlink_to(other)
    with pytest.raises(RuntimeError, match="private database"):
        Database(path)
    assert other.read_bytes() == b"untouched"
