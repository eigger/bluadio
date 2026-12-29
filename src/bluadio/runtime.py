import asyncio
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import uuid4


class Store(Protocol):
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
        self.db = sqlite3.connect(path)
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version > 1:
                    raise RuntimeError(
                        "Newer database schema. Restore the matching service version."
                    )
                if not version:
                    self.db.execute(
                        "CREATE TABLE identity (id INTEGER PRIMARY KEY CHECK(id=1), bridge_id TEXT UNIQUE NOT NULL)"
                    )
                    self.db.execute("INSERT INTO identity VALUES(1,?)", (str(uuid4()),))
                    self.db.execute("PRAGMA user_version=1")
        except BaseException:
            self.db.close()
            raise

    def identity(self) -> str:
        return self.db.execute("SELECT bridge_id FROM identity WHERE id=1").fetchone()[
            0
        ]
