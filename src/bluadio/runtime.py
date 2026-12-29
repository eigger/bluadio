import asyncio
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
    def session(self) -> Session | None: ...
    def save(self, session: Session) -> None: ...
    def discovery(self, enabled: bool | None = None) -> bool: ...
    def identity(self) -> str: ...


class Bluetooth(Protocol):
    async def scan(self, adapter_id: str, duration: float) -> list[dict]: ...
    async def pair(self, adapter_id: str, candidate_id: str) -> None: ...
    async def connect(self, adapter_id: str, speaker_id: str) -> None: ...


class Audio(Protocol):
    async def play(
        self, speaker_id: str, node: str, source: asyncio.StreamReader
    ) -> None: ...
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
                if version > 2:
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
                    self.db.execute("PRAGMA user_version=2")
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

    def save(self, session: Session) -> None:
        with self.db:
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
