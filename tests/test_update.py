import asyncio
import errno
import hashlib
import io
import json
import re
import shutil
import sqlite3
import ssl
import subprocess
import tarfile
import time
from dataclasses import replace
from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from bluadio import install, release, update
from bluadio.api import Control
from bluadio.host import Host
from bluadio.install import Installer, digest, exists
from bluadio.ledger import Fault
from bluadio.release import Trust
from bluadio.runtime import Database, Runtime, Session
from bluadio.update import FINAL, Updater

RID = "00000000-0000-4000-8000-00000000000d"


def program(version, *flags):
    return f"#!/bin/sh\n# {' '.join(flags)}\necho {version}\n".encode()


class PowerCut(BaseException):
    """Not an Exception, so no error handler of the updater can run."""


class FakeHost(Host):
    """Runs whatever program is installed, like systemd would."""

    def __init__(self):
        self.running = b""
        self.launched = 0

    check = reload = enable_linger = lambda self: None

    def linger(self):
        return True

    def bound(self, unit):
        return unit.exists()

    def ready(self, exe, state):
        return False

    def launch(self):
        self.launched += 1

    def stop(self):
        self.running = b""

    def start(self):
        self.running = self.app.exe.read_bytes()
        path = self.app.state / "state.sqlite"
        if b"broken" in self.running:
            return
        store = sqlite3.connect(path)
        version = store.execute("PRAGMA user_version").fetchone()[0]
        with store:
            if b"migrates" in self.running and version < 90:
                store.execute("ALTER TABLE routes ADD COLUMN future TEXT")
                store.execute("CREATE TABLE future(id TEXT)")
                store.execute("PRAGMA user_version=90")
            elif b"migrates" not in self.running and version > 8:
                self.running = b"broken: newer schema"
            if b"forgets" in self.running:
                store.execute(
                    "UPDATE identity SET owner_hash='other', bridge_id='other'"
                )
            if b"runs once" in self.running:
                store.execute("INSERT OR IGNORE INTO generations VALUES('new',9)")
        store.close()

    def report(self, state):
        if not self.running or b"broken" in self.running:
            raise ConnectionRefusedError
        db = sqlite3.connect(state / "state.sqlite")
        bridge, pin = db.execute(
            "SELECT bridge_id,fingerprint FROM identity"
        ).fetchone()
        row = db.execute("SELECT token_hash FROM session").fetchone()
        db.close()
        return {
            "version": self.running.split()[-1].decode(),
            "sqlite": True,
            "probe": True,
            "bridge_id": bridge,
            "fingerprint": pin,
            "registered": bool(row and row[0]),
            "bluetooth": b"no-radio" not in self.running,
        }


class Lab:
    def __init__(self, folder, source=None):
        home = folder / "home"
        home.mkdir()
        self.host = FakeHost()
        self.app = self.host.app = Installer(home, self.host)
        build = folder / "build"
        build.write_bytes(program("1.0.0"))
        # The database exists before the first start of the fake service.
        original = self.host.start
        self.host.start = lambda: self.seed()
        self.app.install(build)
        self.host.start = original
        self.host.start()
        self.updater = self.boot(source)

    def seed(self):
        db = Database(self.app.state / "state.sqlite")
        db.fingerprint("pin")
        db.save(Session("controller", bytes(range(32)), "token", ["https://ha"]))
        with db.db:
            db.db.execute("INSERT INTO generations VALUES('device',7)")
        self.bridge = db.identity()
        db.db.close()

    def boot(self, source=None):
        updater = Updater(self.app, source, "1.0.0")
        updater.pause = 0.001
        updater.patience = 0.05
        return updater

    def rows(self, query):
        db = sqlite3.connect(self.app.state / "state.sqlite")
        try:
            return db.execute(query).fetchall()
        finally:
            db.close()

    def prepare(self, content):
        self.app.next.write_bytes(content)
        self.app.next.chmod(0o700)
        job = self.updater.begin(RID, "update", "2.0.0")
        self.updater.stage(job)

    def consistent(self):
        """Whatever happened, one verified program runs with the user's data."""
        data = self.app.read()
        job = self.updater.job()
        assert digest(self.app.exe) == data["binary"] and "pending" not in data
        assert self.host.running == self.app.exe.read_bytes()
        assert job["status"] in FINAL and not self.app.updating()
        assert not exists(self.app.next) and not exists(self.app.archive)
        assert self.rows("SELECT bridge_id,fingerprint FROM identity") == [
            (self.bridge, "pin")
        ]
        assert self.rows("SELECT controller,token_hash FROM session") == [
            ("controller", "token")
        ]
        assert ("device", 7) in self.rows("SELECT * FROM generations")
        folders = (self.app.root, self.app.state, self.app.unit.parent)
        assert not [p for f in folders for p in f.iterdir() if "part" in p.name]
        self.app.verify(data)
        return job


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def test_update_then_rollback(lab):
    lab.prepare(program("2.0.0", "migrates"))
    assert lab.host.launched == 1 and lab.updater.active()
    unit = lab.app.helper.read_text()
    assert str(lab.app.previous) in unit and "apply-update" in unit
    lab.updater.apply()
    job = lab.consistent()
    assert job["status"] == "succeeded" and job["error_code"] is None
    assert lab.updater.previous() == "1.0.0"
    # The stored schema template holds no registration.
    assert bytes(range(32)) not in lab.app.backup.read_bytes()
    # Everything recorded by the new version survives the way back.
    db = sqlite3.connect(lab.app.state / "state.sqlite")
    with db:
        db.execute("UPDATE generations SET high=12")
        db.execute("INSERT INTO leases VALUES('closed','released','{}')")
        db.execute("INSERT INTO removed VALUES('route','sid','{}')")
    db.close()
    lab.updater.version = "2.0.0"
    job = lab.updater.begin(str(uuid4()), "rollback", "1.0.0")
    asyncio.run(lab.updater.rollback(job))
    lab.updater.apply()
    assert lab.updater.job()["status"] == "rolled_back"
    assert lab.host.running == program("1.0.0")
    assert lab.rows("PRAGMA user_version") == [(8,)]
    assert lab.rows("SELECT * FROM generations") == [("device", 12)]
    assert lab.rows("SELECT id,status FROM leases") == [("closed", "released")]
    assert lab.rows("SELECT route FROM removed") == [("route",)]
    assert lab.updater.previous() is None
    lab.app.uninstall()
    assert not lab.app.root.exists() and not lab.app.state.exists()


@pytest.mark.parametrize("flag", ["broken", "no-radio", "forgets"])
def test_unhealthy_version_is_undone(lab, flag):
    lab.prepare(program("2.0.0", "migrates", "runs once", flag))
    lab.updater.apply()
    job = lab.consistent()
    assert (job["status"], job["error_code"]) == ("rolled_back", "health_check_failed")
    assert lab.host.running == program("1.0.0")
    if flag != "broken":
        # History written by the failed version is kept.
        assert ("new", 9) in lab.rows("SELECT * FROM generations")


def test_wrong_reported_version(lab):
    lab.prepare(program("3.0.0"))
    lab.updater.apply()
    assert lab.consistent()["status"] == "rolled_back"


@pytest.mark.parametrize("flags", [("migrates",), ("migrates", "broken")])
def test_power_cut_at_every_step(tmp_path, monkeypatch, flags):
    outcomes = set()
    cuts = 0
    while True:
        folder = tmp_path / str(cuts)
        folder.mkdir()
        lab = Lab(folder)
        left = cuts

        def step(function):
            def wrapped(*args, **kwargs):
                nonlocal left
                if left == 0:
                    raise PowerCut
                left -= 1
                return function(*args, **kwargs)

            return wrapped

        lab.prepare(program("2.0.0", *flags))
        with monkeypatch.context() as patch:
            patch.setattr(update, "publish", step(install.publish))
            patch.setattr(install, "publish", step(install.publish))
            patch.setattr(update, "snapshot", step(update.snapshot))
            patch.setattr(update, "scrub", step(update.scrub))
            patch.setattr(update, "fit", step(update.fit))
            for name in ("start", "stop", "reload"):
                patch.setattr(lab.host, name, step(getattr(lab.host, name)))
            try:
                lab.updater.apply()
                done = True
            except PowerCut:
                done = False
        if not done:
            # Boot: systemd starts the installed program and the switch unit.
            lab.host.running = b""
            lab.host.start()
            if lab.app.updating():
                lab.updater = lab.boot()
                lab.updater.apply()
            lab.updater.interrupted()
        job = lab.consistent()
        outcomes.add(job["status"])
        if job["status"] == "succeeded":
            assert lab.updater.previous() == "1.0.0"
        else:
            assert lab.host.running == program("1.0.0")
            assert lab.rows("PRAGMA user_version") == [(8,)]
        if done:
            break
        cuts += 1
    assert cuts > 10
    assert outcomes == (
        {"rolled_back"} if "broken" in flags else {"rolled_back", "succeeded"}
    )


def test_restore_failure_stops_retrying(lab):
    lab.prepare(program("2.0.0", "broken"))
    lab.host.report = Mock(side_effect=ConnectionRefusedError)
    for _ in range(2):
        with pytest.raises(Fault):
            lab.updater.apply()
        assert lab.app.updating()
    lab.updater.apply()
    job = lab.updater.job()
    assert (job["status"], job["error_code"]) == ("failed", "restore_failed")
    assert not lab.app.updating() and lab.app.backup.exists()
    assert digest(lab.app.previous) == job["fallback"]


def test_tampering_after_preparation(lab):
    lab.prepare(program("2.0.0"))
    lab.app.next.write_bytes(program("2.0.0", "changed"))
    lab.updater.apply()
    job = lab.consistent()
    assert (job["status"], job["error_code"]) == ("rolled_back", "checksum_mismatch")


def test_uninstall_during_update(lab):
    lab.prepare(program("2.0.0"))
    with pytest.raises(RuntimeError, match="in progress"):
        lab.app.install(lab.app.previous)
    lab.app.uninstall()
    assert not lab.app.root.exists() and not exists(lab.app.helper_boot)
    lab.updater.apply()
    assert not lab.app.exe.exists()


def test_modified_helper_is_preserved(lab):
    lab.prepare(program("2.0.0"))
    lab.app.helper.write_text("mine")
    with pytest.raises(RuntimeError, match="modified"):
        lab.app.uninstall()
    assert lab.app.helper.read_text() == "mine" and lab.app.exe.exists()


def test_launch_failure_keeps_journal(lab):
    lab.host.launch = Mock(side_effect=subprocess.TimeoutExpired("systemctl", 30))
    lab.prepare(program("2.0.0"))
    assert lab.updater.active()


# Release channel


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    folder = tmp_path_factory.mktemp("keys")
    result = []
    for name in ("trusted", "other"):
        private = folder / name
        subprocess.run(
            ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"]
            + ["-out", private],
            check=True,
        )
        public = subprocess.run(
            ["openssl", "ec", "-in", private, "-pubout"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        result.append((private, public))
    return result


def sign(private, body):
    return subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", private],
        input=body,
        check=True,
        capture_output=True,
    ).stdout


class Feed:
    def __init__(self, private, content=None, version="2.0.0", **changes):
        content = content or program(version)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            for name, data in (("../escape", b"x"), ("bluadio", content)):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        archive = buffer.getvalue()
        import platform

        self.asset = {
            "name": "bluadio.tar.gz",
            "os": "linux",
            "arch": {"aarch64": "arm64"}.get(platform.machine(), platform.machine()),
            "glibc": "2.17",
            "size": len(archive),
            "unpacked": len(content),
            "sha256": hashlib.sha256(archive).hexdigest(),
        }
        self.manifest = {
            "format": 1,
            "version": version,
            "supported_api_majors": [1],
            "release_url": "https://example.org/notes",
            "assets": [self.asset],
        }
        for name, value in changes.items():
            (self.manifest if name in self.manifest else self.asset)[name] = value
        body = json.dumps(self.manifest).encode()
        self.files = {
            "release.json": body,
            "release.json.sig": sign(private, body),
            "bluadio.tar.gz": archive,
        }
        self.requests = []

    async def __aenter__(self):
        async def serve(r):
            self.requests.append(r.path)
            data = self.files.get(r.match_info["name"])
            if isinstance(data, str):
                raise web.HTTPFound(data)
            return web.Response(body=data) if data else web.Response(status=404)

        app = web.Application()
        app.router.add_get("/{name}", serve)
        self.server = TestServer(app)
        await self.server.start_server()
        self.url = str(self.server.make_url("/"))
        return self

    async def __aexit__(self, *args):
        await self.server.close()


async def attempt(tmp_path, keys, feed):
    lab = Lab(tmp_path, Trust(feed.url, (keys[0][1],)))
    offer = await lab.updater.check()
    job = lab.updater.begin(RID, "update", offer.version)
    await lab.updater.install(job, offer)
    return lab


async def test_signed_download(tmp_path, keys):
    async with Feed(keys[0][0]) as feed:
        lab = await attempt(tmp_path, keys, feed)
    assert lab.updater.job()["status"] == "installing"
    assert not lab.app.archive.exists() and not (tmp_path / "escape").exists()
    lab.updater.apply()
    assert lab.consistent()["status"] == "succeeded"


async def test_rotated_key(tmp_path, keys):
    async with Feed(keys[1][0]) as feed:
        source = Trust(feed.url, (keys[0][1], keys[1][1]))
        assert (await release.latest(source)).version == "2.0.0"


@pytest.mark.parametrize(
    "case", ["key", "body", "signature", "missing", "http redirect", "large"]
)
async def test_rejected_list(keys, case):
    async with Feed(keys[1 if case == "key" else 0][0]) as feed:
        if case == "body":
            feed.files["release.json"] = feed.files["release.json"].replace(
                b"2.0.0", b"9.0.0"
            )
        if case == "signature":
            feed.files["release.json.sig"] = b"0"
        if case == "missing":
            del feed.files["release.json.sig"]
        if case == "http redirect":
            feed.files["release.json"] = "http://127.0.0.2:1/release.json"
        if case == "large":
            feed.files["release.json"] = bytes(70000)
        with pytest.raises(Fault) as caught:
            await release.latest(Trust(feed.url, (keys[0][1],)))
    assert caught.value.code == (
        "signature_invalid"
        if case in ("key", "body", "signature")
        else "download_failed"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"format": 2},
        {"version": "2.0.0.dev1"},
        {"version": "2.0.0b1"},
        {"version": "2.0"},
        {"supported_api_majors": []},
        {"release_url": "http://example.org"},
        {"name": "../bluadio"},
        {"sha256": "x"},
        {"size": 2**40},
    ],
)
async def test_invalid_list(keys, change):
    async with Feed(keys[0][0], **change) as feed:
        with pytest.raises(Fault, match="manifest_invalid"):
            await release.latest(Trust(feed.url, (keys[0][1],)))


@pytest.mark.parametrize(
    "case,code",
    [
        ("tampered", "checksum_mismatch"),
        ("truncated", "checksum_mismatch"),
        ("oversized", "download_failed"),
        ("api", "unsupported_api"),
        ("arch", "unsupported_platform"),
        ("glibc", "unsupported_platform"),
        ("crashes", "unsupported_platform"),
        ("space", "insufficient_space"),
        ("full", "insufficient_space"),
    ],
)
async def test_failed_preparation_changes_nothing(
    tmp_path, keys, monkeypatch, case, code
):
    changes = {
        "api": {"supported_api_majors": [2]},
        "arch": {"arch": "riscv"},
        "glibc": {"glibc": "99.0"},
        "crashes": {"content": b"#!/bin/sh\nexit 1\n"},
    }.get(case, {})
    async with Feed(keys[0][0], **changes) as feed:
        archive = feed.files["bluadio.tar.gz"]
        if case == "tampered":
            feed.files["bluadio.tar.gz"] = archive[:-1] + bytes([archive[-1] ^ 1])
        if case == "truncated":
            feed.files["bluadio.tar.gz"] = archive[:-1]
        if case == "oversized":
            feed.files["bluadio.tar.gz"] = archive + b"0"
        if case == "space":
            monkeypatch.setattr(shutil, "disk_usage", lambda p: Mock(free=1000))
        if case == "full":

            def full(*args):
                raise OSError(errno.ENOSPC, "full")

            monkeypatch.setattr(release, "unpack", full)
        lab = await attempt(tmp_path, keys, feed)
    job = lab.consistent()
    assert (job["status"], job["error_code"]) == ("failed", code)
    assert lab.host.launched == 0 and lab.host.running == program("1.0.0")


@pytest.mark.parametrize(
    "older,newer",
    [
        ("1.9.0", "1.10.0"),
        ("1.0.0.dev0", "1.0.0"),
        ("1.0.0", "1.0.1.dev1"),
        ("1.0.0.dev9", "1.0.0b1"),
        ("1.0.0b2", "1.0.0b10"),
        ("1.0.0b10", "1.0.0"),
        ("1.0.0", "1.0.1b1"),
    ],
)
def test_version_order(older, newer):
    assert release.order(older) < release.order(newer)


# Service


class Radio:
    async def adapters(self):
        return []

    async def bonded(self):
        return []

    def linked(self, adapter, address):
        return None

    async def close(self):
        pass


class Service:
    """The real API on a real database, without TLS."""

    def __init__(self, lab):
        self.lab = lab
        self.clock = [0.0]
        self.db = Database(lab.app.state / "state.sqlite")
        self.api = Control(
            Runtime(self.db, lambda: self.clock[0], Radio(), None, lab.updater)
        )
        self.api.proxy.scans.adapters = {
            "a": {"adapter_id": "a", "available": True},
        }
        self.events = []
        self.api.updates.emit = lambda kind, data: self.events.append((kind, data))

    def acquire(self):
        return self.api.proxy.acquire(
            {
                "request_id": str(uuid4()),
                "lease_id": str(uuid4()),
                "speaker_id": str(uuid4()),
                "device_key": "a" * 64,
                "generation": 20,
                "adapter_id": "a",
                "controller_id": "controller",
                "bridge_id": self.lab.bridge,
                "purpose": "pair",
            },
            "controller",
        )

    async def settled(self):
        await asyncio.gather(self.api.updates.task)
        await self.api.updates.poll()


async def test_service_update(tmp_path, keys):
    async with Feed(keys[0][0]) as feed:
        lab = Lab(tmp_path, Trust(feed.url, (keys[0][1],)))
        s = Service(lab)
        m = s.api.updates
        body = {"version": "2.0.0", "request_id": RID}
        with pytest.raises(Fault, match="update_unavailable"):
            m.request(body)
        await m.check()
        assert m.public()["latest_version"] == "2.0.0"
        assert m.public()["status"] == "idle"
        assert m.public()["progress"] is None
        with pytest.raises(Fault, match="version_mismatch"):
            m.request(dict(body, version="3.0.0"))
        # A speaker in use wins, and is not interrupted.
        lease = s.acquire()
        with pytest.raises(Fault, match="busy"):
            m.request(body)
        assert s.api.proxy.book.valid(lease["lease_id"])
        s.api.proxy.release(lease)
        assert m.request(body) == {"request_id": RID}
        # From this moment no lease is issued, and no second update starts.
        assert s.api.state()["maintenance"]
        with pytest.raises(Fault, match="busy"):
            s.acquire()
        with pytest.raises(Fault, match="busy"):
            m.request(dict(body, request_id=str(uuid4())))
        count = len(feed.requests)
        assert m.request(body) == {"request_id": RID}
        with pytest.raises(Fault, match="request_conflict"):
            m.request(dict(body, version="2.0.1"))
        await s.settled()
        assert len(feed.requests) == count + 1
        assert s.api.state()["maintenance"] and m.public()["status"] == "installing"
        assert m.public()["progress"] == 95
        events = [data for kind, data in s.events if kind == "update.updated"]
        progress = [e["progress"] for e in events if e["progress"] is not None]
        assert progress[0] == 0 and progress[-1] == 95
        assert progress == sorted(progress) and len(set(progress)) >= 4
        assert events[-1]["status"] == "installing"
    s.db.db.close()
    # The switch, then the next start of the service.
    lab.updater.apply()
    lab.updater.version = "2.0.0"
    s = Service(lab)
    assert not s.api.state()["maintenance"]
    assert s.api.proxy.book.request(RID)["status"] == "succeeded"
    assert s.api.updates.public()["status"] == "succeeded"
    assert s.api.updates.public()["progress"] is None
    # The same request never installs again.
    assert s.api.updates.request(body) == {"request_id": RID}
    assert s.api.updates.task is None
    # The outcome is shown for a while, then a new update can be offered.
    job = dict(lab.updater.job(), finished=time.time() - 700)
    lab.updater.save(job)
    assert s.api.updates.public()["status"] == "idle"
    s.db.db.close()


async def test_service_restarts_during_switch(tmp_path):
    lab = Lab(tmp_path)
    lab.prepare(program("2.0.0", "broken"))
    s = Service(lab)
    m = s.api.updates
    s.api.proxy.book.db.execute(
        "INSERT INTO requests VALUES(?,?,?,NULL)",
        (RID, "", '{"kind":"update","status":"unknown","error_code":null}'),
    )
    assert s.api.state()["maintenance"]
    await m.poll()
    assert s.api.state()["maintenance"] and lab.host.launched == 1
    s.clock[0] = 121
    await m.poll()
    assert lab.host.launched == 2
    s.db.db.commit()
    lab.updater.apply()
    await m.poll()
    assert not s.api.state()["maintenance"]
    assert s.api.proxy.book.request(RID)["status"] == "failed"
    assert s.events[-1][1]["status"] == "rolled_back"
    s.db.db.close()


async def test_preparation_failure_reopens_service(tmp_path, keys):
    async with Feed(keys[0][0], glibc="99.0") as feed:
        lab = Lab(tmp_path, Trust(feed.url, (keys[0][1],)))
        s = Service(lab)
        with pytest.raises(Fault, match="unsupported_platform"):
            await s.api.updates.local("update")
        assert s.api.updates.public()["latest_version"] is None
    async with Feed(keys[0][0], b"#!/bin/sh\nexit 1\n") as feed:
        lab.updater.source = Trust(feed.url, (keys[0][1],))
        assert (await s.api.updates.local("check"))["status"] == "idle"
        assert (await s.api.updates.local("update"))["status"] == "pending"
        await s.settled()
    assert not s.api.state()["maintenance"]
    assert s.api.updates.public()["error_code"] == "unsupported_platform"
    assert s.api.updates.public()["last_error"]["at"] == lab.updater.job()["finished"]
    s.acquire()
    s.db.db.close()


def test_interrupted_download(lab):
    lab.updater.begin(RID, "update", "2.0.0")
    lab.app.archive.write_bytes(b"part")
    s = Service(lab)
    assert not s.api.state()["maintenance"] and not lab.app.archive.exists()
    assert lab.updater.job()["error_code"] == "interrupted"
    s.db.db.close()


def test_damaged_journal_does_not_stop_playback(lab):
    lab.app.journal.write_text("{")
    db = Database(lab.app.state / "state.sqlite")
    api = Control(Runtime(db, lambda: 0.0, Radio(), None, lab.updater))
    assert api.updates is None and not api.state()["maintenance"]
    assert api.updates_error == "journal_unreadable"
    db.db.close()


@pytest.mark.parametrize("old", [False, True])
async def test_every_registered_controller_may_update(tmp_path, keys, old):
    from aiohttp import ClientSession

    from bluadio.tls import server_context

    async with Feed(keys[0][0]) as feed:
        lab = Lab(tmp_path, Trust(feed.url, (keys[0][1],)))
        s = Service(lab)
        with s.db.db:
            s.db.db.execute("DELETE FROM session")
            s.db.db.execute("UPDATE identity SET owner_hash=NULL")
        s.api.session = None
        await s.api.updates.check()
        ctx, _ = server_context(tmp_path, None)
        server = TestServer(s.api.app())
        await server.start_server(ssl=ctx)
        trust = ssl.create_default_context(cafile=tmp_path / "server.pem")
        trust.check_hostname = False
        async with ClientSession() as http:

            async def call(method, path, token="", body=None):
                async with http.request(
                    method,
                    server.make_url("/v1/" + path),
                    ssl=trust,
                    json=body,
                    headers={"Authorization": "Bearer " + token},
                ) as r:
                    return r.status, await r.json()

            _, reply = await call(
                "POST",
                "enroll",
                body={
                    "code": s.api.issue(),
                    "controller_id": str(uuid4()),
                    "device_key_secret": "A" * 43 + "=",
                    "media_origins": [],
                },
            )
            assert "update" in reply["scopes"]
            token = reply["token"]
            if old:  # Registered before 0.3.1 without --allow-update.
                s.api.persist(replace(s.api.session, updates=False))
            assert (await call("GET", "update"))[0] == 401
            body = {"version": "2.0.0", "request_id": RID}
            assert (await call("POST", "update", "", body))[0] == 401
            status, info = await call("GET", "update", token)
            assert status == 200 and info["latest_version"] == "2.0.0"
            assert (await call("GET", "state", token))[1]["capabilities"] == [
                "self_update"
            ]
            assert (await call("GET", "state", token))[1]["scopes"] == [
                "control",
                "update",
            ]
            assert await call("POST", "update", token, body) == (
                202,
                {"request_id": RID},
            )
            await s.api.updates.task
            await s.api.updates.poll()
            assert (await call("POST", "update/check", "", {}))[0] == 401
            assert (await call("POST", "update/check", token, {"url": "x"}))[0] == 422
        await server.close()
        s.db.db.close()


async def test_check_on_request_keeps_last_result(tmp_path, keys):
    async with Feed(keys[0][0]) as feed:
        lab = Lab(tmp_path, Trust(feed.url, (keys[0][1],)))
        s = Service(lab)
        m = s.api.updates
        assert m.public()["checked_at"] is None and 5 <= m.next_check <= 30
        # Without a result, a failure is retried soon.
        files, feed.files = feed.files, {}
        report = await m.refresh()
        assert report["check_error"] == "download_failed"
        assert report["checked_at"] is None and m.next_check == 600
        feed.files = files
        count = len(feed.requests)
        first, second = await asyncio.gather(m.refresh(), m.refresh())
        assert first == second and len(feed.requests) == count + 2
        assert first["latest_version"] == "2.0.0" and first["check_error"] is None
        assert datetime.fromisoformat(first["checked_at"]).tzinfo
        assert m.next_check == 6 * 3600
        assert s.events[-1] == ("update.updated", first)
        # A later failure keeps the version and the time it was confirmed.
        feed.files = {}
        s.clock[0] = 100.0
        failed = await m.refresh()
        assert failed == dict(first, check_error="download_failed")
        assert s.events[-1] == ("update.updated", failed)
        assert m.next_check == 100 + 6 * 3600
        # Nothing is fetched while an update is running.
        count = len(feed.requests)
        s.api.proxy.maintenance = True
        assert await m.refresh() == failed and len(feed.requests) == count
        await m.close()
    s.db.db.close()


def test_public_shape_matches_contract(lab):
    from pathlib import Path

    fixture = json.loads((Path(__file__).parent / "fixtures/v1.json").read_text())
    s = Service(lab)
    expected = fixture["http"]["GET /v1/update"]["response"]
    assert s.api.updates.public().keys() == expected.keys()
    checked = fixture["http"]["POST /v1/update/check"]["response"]
    assert checked.keys() == expected.keys()
    s.db.db.close()


def test_no_channel_in_source_checkout():
    assert release.trust() is None
    assert re.fullmatch(r"\d+", str(release.API))


# Failures found by review


async def prepared_service(folder, feed, keys):
    lab = Lab(folder, Trust(feed.url, (keys[0][1],)))
    s = Service(lab)
    await s.api.updates.check()
    return lab, s


@pytest.mark.parametrize("room", [True, False])
async def test_disk_filled_during_download(tmp_path, keys, monkeypatch, room):
    async with Feed(keys[0][0]) as feed:
        lab, s = await prepared_service(tmp_path, feed, keys)

        async def download(source, asset, path, *, on_progress=None):
            path.write_bytes(b"part")
            raise Fault("insufficient_space")

        def publish(*args, **kwargs):
            if not room or lab.app.archive.exists():
                raise OSError(errno.ENOSPC, "full")
            install.publish(*args, **kwargs)

        monkeypatch.setattr(release, "download", download)
        s.api.updates.request({"version": "2.0.0", "request_id": RID})
        with monkeypatch.context() as patch:
            patch.setattr(update, "publish", publish)
            await asyncio.gather(s.api.updates.task, return_exceptions=True)
            await s.api.updates.poll()
            assert not s.api.state()["maintenance"]
            info = s.api.updates.public()
            assert (info["status"], info["error_code"]) == (
                "failed",
                "insufficient_space",
            )
            assert not lab.app.archive.exists()
            s.api.proxy.release(s.acquire())
            s.db.db.close()
            # The service must start on a full disk too.
            db = Database(lab.app.state / "state.sqlite")
            api = Control(Runtime(db, lambda: 0.0, Radio(), None, lab.updater))
            assert not api.state()["maintenance"] and bool(api.updates) is room
            db.db.close()


@pytest.mark.parametrize("case", ["helper", "reload"])
async def test_failed_cleanup_releases_the_lock(tmp_path, keys, case):
    async with Feed(keys[0][0]) as feed:
        lab, s = await prepared_service(tmp_path, feed, keys)
        if case == "helper":
            lab.app.helper.write_text("mine")
        else:
            lab.host.reload = Mock(side_effect=subprocess.TimeoutExpired("x", 30))
        s.api.updates.request({"version": "2.0.0", "request_id": RID})
        await s.settled()
        assert not s.api.state()["maintenance"]
        assert s.api.updates.public()["error_code"] == "update_failed"
        assert case != "helper" or lab.app.helper.read_text() == "mine"
        s.db.db.close()


def updated(lab):
    lab.prepare(program("2.0.0"))
    lab.updater.apply()
    lab.updater.version = "2.0.0"


def test_service_start_during_local_rollback(lab):
    updated(lab)
    seen = []

    def reload():
        if not seen:
            seen.append(Service(lab))
            assert seen[0].api.state()["maintenance"]

    lab.host.reload = reload
    lab.updater.recover()
    assert lab.updater.job()["status"] == "installing" and lab.app.next.exists()
    seen[0].db.db.close()
    lab.updater.apply()
    assert lab.host.running == program("1.0.0")
    assert lab.updater.job()["status"] == "rolled_back"


def test_local_rollback_after_interruption(lab):
    updated(lab)
    lab.updater.begin(str(uuid4()), "rollback", "1.0.0")
    lab.updater.recover()
    assert lab.updater.active()
    with pytest.raises(Fault, match="rollback_unavailable|busy"):
        lab.updater.recover()


@pytest.mark.parametrize("target", ["backup", "database"])
def test_copy_cut_short_leaves_no_secret(lab, monkeypatch, target):
    lab.prepare(program("2.0.0", "migrates"))
    if target == "database":
        # Migrated, but unhealthy, so the older schema has to be restored.
        lab.host.report = Mock(side_effect=ConnectionRefusedError)
    path = lab.app.backup if target == "backup" else lab.app.state / "state.sqlite"
    replace = update.os.replace

    def cut(source, destination):
        if destination == path:
            raise PowerCut
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(update.os, "replace", cut)
        # A real cut also skips the cleanup of open files.
        patch.setattr(update.Path, "unlink", lambda *a, **k: None)
        with pytest.raises((PowerCut, FileExistsError)):
            lab.updater.apply()
    leftovers = [p for p in lab.app.state.iterdir() if "part" in p.name]
    assert any(bytes(range(32)) in p.read_bytes() for p in leftovers)
    lab.app.uninstall()
    assert not lab.app.state.exists() and not lab.app.root.exists()


def test_restore_failure_keeps_both_programs(lab):
    lab.prepare(program("2.0.0", "broken"))
    lab.host.report = Mock(side_effect=ConnectionRefusedError)
    for _ in range(3):
        try:
            lab.updater.apply()
        except Fault:
            pass
    s = Service(lab)
    assert lab.app.next.exists() and lab.app.previous.exists()
    s.db.db.close()


def test_no_backup_after_undoing(lab):
    lab.prepare(program("2.0.0", "broken"))
    lab.updater.apply()
    lab.consistent()
    assert not lab.app.backup.exists()


async def test_every_status_is_announced(tmp_path, keys):
    from itertools import groupby

    async with Feed(keys[0][0]) as feed:
        lab, s = await prepared_service(tmp_path, feed, keys)
        s.api.updates.request({"version": "2.0.0", "request_id": RID})
        await s.settled()
        await s.api.updates.poll()
        lab.updater.apply()
        await s.api.updates.poll()
        statuses = [e[1]["status"] for e in s.events]
        assert [k for k, _ in groupby(statuses)] == [
            "idle",  # The release check.
            "pending",
            "installing",
            "succeeded",
        ]
        progress = [e[1]["progress"] for e in s.events if e[1]["progress"] is not None]
        assert progress == sorted(progress) and progress[0] == 0 and progress[-1] == 95
        assert s.events[0][1]["progress"] is None
        assert s.events[-1][1]["progress"] is None
        s.db.db.close()


async def test_progress_error_after_stage_never_abandons_update(
    tmp_path, keys, monkeypatch
):
    """A journal read error while reporting progress must never undo a committed stage."""
    async with Feed(keys[0][0]) as feed:
        lab, s = await prepared_service(tmp_path, feed, keys)
        m = s.api.updates
        real_job = lab.updater.job
        staged = False

        def flaky_job():
            if staged:
                raise OSError(errno.EIO, "transient read error")
            return real_job()

        real_stage = lab.updater.stage

        def mark_staged(job):
            nonlocal staged
            real_stage(job)
            staged = True

        monkeypatch.setattr(lab.updater, "stage", mark_staged)
        monkeypatch.setattr(lab.updater, "job", flaky_job)
        m.request({"version": "2.0.0", "request_id": RID})
        await asyncio.gather(m.task)
        staged = False
        await m.poll()
        assert real_job()["status"] == "installing"
        assert lab.app.next.exists()
        assert m.progress == 95
        s.db.db.close()


def test_disk_filled_during_switch(lab, monkeypatch):
    lab.prepare(program("2.0.0"))
    starts = []
    start = lab.host.start
    lab.host.start = lambda: (starts.append(1), start())

    def publish(*args, **kwargs):
        if lab.app.next.exists():
            raise OSError(errno.ENOSPC, "full")
        install.publish(*args, **kwargs)

    monkeypatch.setattr(update, "publish", publish)
    lab.updater.apply()
    job = lab.consistent()
    assert (job["status"], job["error_code"]) == ("rolled_back", "insufficient_space")
    assert len(starts) == 1


async def test_rollback_committed_while_service_starts(lab):
    updated(lab)
    s = Service(lab)
    assert not s.api.state()["maintenance"]
    lab.updater.recover()
    await s.api.updates.poll()
    assert s.api.state()["maintenance"]
    with pytest.raises(Fault, match="busy"):
        s.acquire()
    s.db.db.close()


async def test_preparation_respects_local_rollback(tmp_path, keys):
    async with Feed(keys[0][0]) as feed:
        lab, s = await prepared_service(tmp_path, feed, keys)
        lab.app.next.write_bytes(b"in use")
        with lab.app.locked():
            s.api.updates.request({"version": "2.0.0", "request_id": RID})
            await s.api.updates.task
        assert lab.app.next.read_bytes() == b"in use"
        assert lab.updater.job()["error_code"] == "busy"
        s.db.db.close()


def test_failed_rollback_restores_or_keeps_the_current_version(lab):
    updated(lab)
    report = lab.host.report
    # The older version no longer works here. The current one still does.
    lab.host.report = lambda state: (
        report(state) if b"2.0.0" in lab.host.running else {}
    )
    lab.updater.recover()
    lab.updater.apply()
    job = lab.consistent()
    assert (job["status"], job["error_code"]) == ("failed", "health_check_failed")
    assert lab.host.running == program("2.0.0")
    # Nothing works any more. The fallback is not deleted.
    lab.host.report = Mock(side_effect=ConnectionRefusedError)
    lab.updater.recover()
    for _ in range(3):
        try:
            lab.updater.apply()
        except Fault:
            pass
    assert lab.updater.job()["error_code"] == "restore_failed"
    s = Service(lab)
    assert lab.app.next.read_bytes() == program("2.0.0")
    s.db.db.close()


def test_uninstall_keeps_data_of_a_newer_schema(lab):
    updated(lab)
    path = lab.app.state / "state.sqlite"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=90")
    db.close()
    lab.app.uninstall(keep=True)
    assert bytes(range(32)) not in path.read_bytes()
    assert ("device", 7) in lab.rows("SELECT * FROM generations")
    assert not lab.app.backup.exists()
