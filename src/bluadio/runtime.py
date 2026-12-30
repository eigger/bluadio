import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4


@dataclass(frozen=True, repr=False)
class Session:
    controller: str
    secret: bytes
    token_hash: str
    origins: list[str]


class Store(Protocol):
    def accepts(self, controller: str, secret: bytes) -> bool: ...
    def session(self) -> Session | None: ...
    def save(self, session: Session) -> None: ...
    def discovery(self, enabled: bool | None = None) -> bool: ...
    def identity(self) -> str: ...


class Bluetooth(Protocol):
    async def adapters(self) -> list[dict]: ...
    async def scan(self, adapter: str, observe: Callable[[dict], None]) -> None: ...
    async def pair(
        self, adapter: str, address: str, valid: Callable[[], bool]
    ) -> bool: ...
    async def connect(
        self, adapter: str, address: str, valid: Callable[[], bool]
    ) -> None: ...
    async def disconnect(self, adapter: str, address: str) -> bool: ...
    async def remove(self, adapter: str, address: str) -> None: ...
    async def close(self) -> None: ...


class Audio(Protocol):
    async def command(
        self,
        sid: str,
        adapter: str,
        address: str,
        cmd: str,
        args: dict,
        valid: Callable[[], bool],
        report: Callable[[dict], None],
    ) -> dict: ...
    async def stop(self, speaker_id: str) -> None: ...


@dataclass(frozen=True)
class Runtime:
    store: Store
    clock: Callable[[], float]
    bluetooth: Bluetooth | None = None
    audio: Audio | None = None
    update: Callable[[str], Awaitable[None]] | None = None


class Database:
    def __init__(self, path: Path):
        try:
            fd = os.open(
                path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
            )
        except FileExistsError:
            pass
        else:
            os.close(fd)
        for suffix in ("", "-wal", "-journal", "-shm"):
            try:
                info = path.with_name(path.name + suffix).lstat()
            except FileNotFoundError:
                if suffix:
                    continue
                raise
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or info.st_mode & 0o077
            ):
                raise RuntimeError(
                    "Restore a private database owned by this user (regular files, mode 0600)."
                )
        self.db = sqlite3.connect(path)
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version > 4:
                    raise RuntimeError(
                        "Newer database schema. Restore the matching service version."
                    )
                if not version:
                    self.db.execute(
                        "CREATE TABLE identity (id INTEGER PRIMARY KEY CHECK(id=1), bridge_id TEXT UNIQUE NOT NULL)"
                    )
                    self.db.execute("INSERT INTO identity VALUES(1,?)", (str(uuid4()),))
                if version < 2:
                    self.db.execute("ALTER TABLE identity ADD COLUMN fingerprint TEXT")
                    self.db.execute(
                        "ALTER TABLE identity ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1"
                    )
                    self.db.execute(
                        "CREATE TABLE session(id INTEGER PRIMARY KEY CHECK(id=1),controller TEXT NOT NULL,secret BLOB NOT NULL,token_hash TEXT NOT NULL,origins TEXT NOT NULL)"
                    )
                if version < 3:
                    for sql in (
                        "CREATE TABLE routes(sid TEXT PRIMARY KEY, device TEXT UNIQUE NOT NULL, body TEXT NOT NULL, address TEXT NOT NULL, owned INTEGER NOT NULL)",
                        "CREATE TABLE removed(route TEXT PRIMARY KEY,sid TEXT NOT NULL,result TEXT NOT NULL)",
                        "CREATE TABLE generations(device TEXT PRIMARY KEY, high INTEGER NOT NULL)",
                        "CREATE TABLE operations(lid TEXT PRIMARY KEY, address TEXT NOT NULL, sequence INTEGER NOT NULL, rid TEXT NOT NULL)",
                        "CREATE TABLE leases(id TEXT PRIMARY KEY, status TEXT NOT NULL,body TEXT NOT NULL)",
                        "CREATE TABLE requests(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL, job TEXT UNIQUE)",
                        "ALTER TABLE identity ADD COLUMN owner_hash TEXT",
                    ):
                        self.db.execute(sql)
                if version < 4:
                    self.db.execute(
                        "CREATE TABLE radio_pending(lid TEXT PRIMARY KEY, boot TEXT NOT NULL)"
                    )
                    if version == 3:
                        self.db.execute(
                            "INSERT INTO radio_pending SELECT id,'' FROM leases JOIN operations ON lid=id WHERE status IN ('active','draining')"
                        )
                    self.db.execute("PRAGMA user_version=4")
        except BaseException:
            self.db.close()
            raise

    def identity(self) -> str:
        return self.db.execute("SELECT bridge_id FROM identity WHERE id=1").fetchone()[
            0
        ]

    def session(self) -> Session | None:
        row = self.db.execute(
            "SELECT controller,secret,token_hash,origins FROM session WHERE id=1"
        ).fetchone()
        return Session(row[0], row[1], row[2], json.loads(row[3])) if row else None

    def accepts(self, controller: str, secret: bytes) -> bool:
        owner = self.db.execute(
            "SELECT owner_hash FROM identity WHERE id=1"
        ).fetchone()[0]
        return (
            owner is None
            or owner == hashlib.sha256(controller.encode() + secret).hexdigest()
        )

    def save(self, session: Session) -> None:
        with self.db:
            if not self.accepts(session.controller, session.secret):
                raise RuntimeError(
                    "Controller mismatch. Restore the original credentials."
                )
            self.db.execute(
                "UPDATE identity SET owner_hash=? WHERE id=1",
                (
                    hashlib.sha256(
                        session.controller.encode() + session.secret
                    ).hexdigest(),
                ),
            )
            result = self.db.execute(
                """INSERT INTO session VALUES(1,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash, origins=excluded.origins
                WHERE controller=excluded.controller AND secret=excluded.secret""",
                (
                    session.controller,
                    session.secret,
                    session.token_hash,
                    json.dumps(session.origins),
                ),
            )
            if result.rowcount != 1:
                raise RuntimeError(
                    "Controller mismatch. Restore the original controller credentials."
                )

    def discovery(self, enabled: bool | None = None) -> bool:
        if enabled is not None:
            with self.db:
                self.db.execute("UPDATE identity SET enabled=? WHERE id=1", (enabled,))
        return bool(
            self.db.execute("SELECT enabled FROM identity WHERE id=1").fetchone()[0]
        )

    def fingerprint(self, pin: str | None = None) -> str | None:
        if pin:
            with self.db:
                self.db.execute(
                    "UPDATE identity SET fingerprint=? WHERE id=1 AND fingerprint IS NULL",
                    (pin,),
                )
        return self.db.execute(
            "SELECT fingerprint FROM identity WHERE id=1"
        ).fetchone()[0]
