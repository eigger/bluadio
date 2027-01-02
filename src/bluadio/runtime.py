import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

if TYPE_CHECKING:
    from .update import Updater


@dataclass(frozen=True, repr=False)
class Session:
    controller: str
    secret: bytes
    token_hash: str
    origins: list[str]
    updates: bool = False  # Versions before 0.3.1 check it after a rollback.


class Store(Protocol):
    def accepts(self, controller: str, secret: bytes) -> bool: ...
    def session(self) -> Session | None: ...
    def save(self, session: Session) -> None: ...
    def discovery(self, enabled: bool | None = None) -> bool: ...
    def identity(self) -> str: ...


class Bluetooth(Protocol):
    async def adapters(self) -> list[dict]: ...
    async def power(self, adapter: str) -> None: ...
    async def bonded(self) -> list[tuple[str, str, str, bool]]: ...
    def linked(self, adapter: str, address: str) -> bool | None: ...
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
    async def suspend_finite(self, sid: str, valid: Callable[[], bool]) -> float: ...
    async def restore_finite(
        self,
        sid: str,
        adapter: str,
        address: str,
        valid: Callable[[], bool],
        report: Callable[[dict], None],
    ) -> dict: ...
    def progress(self, speaker_id: str) -> dict: ...
    async def stop(self, speaker_id: str) -> None: ...


class BleBackend(Protocol):
    async def adapters(self) -> list[dict]: ...
    def supported_scan_modes(self, adapter_id: str) -> list[str]: ...
    def scan_session(self) -> int: ...
    async def start_scan(
        self, adapter_id: str, mode: str, observe: Callable[[dict], None]
    ) -> None: ...
    async def stop_scan(self, adapter_id: str) -> bool | None: ...
    async def is_discovering(self, adapter_id: str) -> bool | None: ...
    async def connect(
        self,
        adapter_id: str,
        address: str,
        address_type: str,
        timeout_s: float,
        pair: bool,
        on_disconnect: Callable[[], None],
        on_services_changed: Callable[[], None],
        valid: Callable[[], bool] | None = None,
    ) -> dict: ...
    async def disconnect(self, adapter_id: str, address: str) -> bool: ...
    async def is_connected(self, adapter_id: str, address: str) -> bool | None: ...
    async def services(
        self, adapter_id: str, address: str, refresh: bool = False
    ) -> list[dict]: ...
    async def read(
        self,
        adapter_id: str,
        address: str,
        *,
        characteristic_handle: int | None = None,
        descriptor_handle: int | None = None,
    ) -> bytes: ...
    async def write(
        self,
        adapter_id: str,
        address: str,
        value: bytes,
        response: bool,
        *,
        characteristic_handle: int | None = None,
        descriptor_handle: int | None = None,
    ) -> None: ...
    async def start_notify(
        self,
        adapter_id: str,
        address: str,
        characteristic_handle: int,
        callback: Callable[[str, bytes], None],
    ) -> None: ...
    async def stop_notify(
        self, adapter_id: str, address: str, characteristic_handle: int
    ) -> None: ...
    async def pair(
        self, adapter_id: str, address: str, valid: Callable[[], bool]
    ) -> bool: ...
    async def unpair(
        self,
        adapter_id: str,
        address: str,
        valid: Callable[[], bool] | None = None,
    ) -> None: ...
    async def clear_cache(self, adapter_id: str, address: str) -> list[dict]: ...
    async def is_paired(self, adapter_id: str, address: str) -> bool | None: ...
    async def is_dual_mode(self, adapter_id: str, address: str) -> bool: ...
    async def close(self) -> None: ...


class DeviceBackend(Protocol):
    async def adapters(self) -> list[dict]: ...
    async def bonded_devices(self) -> list[dict]: ...
    async def inspect_device(self, adapter_id: str, address: str) -> dict | None: ...
    async def pair_device(
        self,
        adapter_id: str,
        address: str,
        valid: Callable[[], bool],
        *,
        can_remove: Callable[[], bool] | None = None,
        on_pin: Callable[[str, int | None], None] | None = None,
    ) -> bool: ...
    async def connect_device(
        self, adapter_id: str, address: str, valid: Callable[[], bool]
    ) -> None: ...
    async def disconnect_device(
        self,
        adapter_id: str,
        address: str,
        *,
        can_disconnect_link: Callable[[], bool],
    ) -> bool: ...
    async def remove_device(
        self,
        adapter_id: str,
        address: str,
        *,
        can_remove: Callable[[], bool],
    ) -> None: ...
    def set_device_observer(self, callback: Callable[[dict], None] | None) -> None: ...
    def device_snapshot(self, adapter_id: str, address: str) -> dict | None: ...
    async def register_avrcp_player(self, adapter_id: str) -> bool: ...
    async def unregister_avrcp_player(self, adapter_id: str) -> None: ...
    def avrcp_volume_snapshot(self, adapter_id: str, address: str) -> dict | None: ...


class HidBackend(Protocol):
    def set_observer(self, callback: Callable[[dict], None] | None) -> None: ...
    def sync_approved(self, devices: list[dict]) -> None: ...
    def status(self, device_id: str) -> dict: ...
    def rescan(self) -> None: ...
    def close(self) -> None: ...


class CaptureStream(Protocol):
    async def read_frame(self) -> bytes | None: ...
    async def close(self) -> None: ...


class AudioCaptureBackend(Protocol):
    async def has_source(self, adapter_id: str, address: str) -> dict: ...
    async def open_capture(
        self,
        adapter_id: str,
        address: str,
        *,
        valid: Callable[[], bool],
        on_error: Callable[[str], None],
    ) -> CaptureStream: ...


class ProfileBackend(Protocol):
    async def current_profile(self, adapter_id: str, address: str) -> dict: ...
    async def switch_profile(
        self,
        adapter_id: str,
        address: str,
        target_profile: str,
        *,
        valid: Callable[[], bool],
    ) -> dict: ...


class SendspinOutputStream(Protocol):
    async def start(
        self,
        adapter_id: str,
        address: str,
        audio_format: dict,
        *,
        valid: Callable[[], bool],
        on_error: Callable[[str], None],
    ) -> None: ...
    async def write_pcm(self, data: bytes) -> None: ...
    def set_volume(self, volume: float) -> float: ...
    def set_mute(self, muted: bool) -> bool: ...
    async def finish(self) -> None: ...
    async def clear(self) -> None: ...
    async def stop(self) -> bool: ...
    def is_running(self) -> bool: ...
    def output_delay_ms(self) -> float: ...


class SendspinTransportBackend(Protocol):
    def connected_server(self, speaker_id: str) -> tuple[str, str] | None: ...
    async def connect(
        self,
        speaker_id: str,
        client_id: str,
        client_name: str,
        server_url: str,
        server_id: str,
        callbacks: dict[str, Callable],
    ) -> None: ...
    async def pairing(self, speaker_id: str, action: str, request_id: str) -> dict: ...
    async def send_player_state(
        self,
        speaker_id: str,
        *,
        available: bool,
        volume: int,
        muted: bool,
    ) -> None: ...
    async def send_group_command(
        self,
        speaker_id: str,
        command: str,
        **kwargs: object,
    ) -> None: ...
    def compute_play_time_us(
        self, speaker_id: str, server_timestamp_us: int
    ) -> int | None: ...
    def now_us(self, speaker_id: str) -> int: ...
    def is_time_synchronized(self, speaker_id: str) -> bool: ...
    def is_connected(self, speaker_id: str) -> bool: ...
    def protocol_client_id(self, speaker_id: str) -> str | None: ...
    async def disconnect(self, speaker_id: str) -> None: ...


@dataclass(frozen=True)
class Runtime:
    store: Store
    clock: Callable[[], float]
    bluetooth: Bluetooth | None = None
    audio: Audio | None = None
    update: "Updater | None" = None
    outputs: Callable[[], Awaitable[list[dict]]] | None = None
    output_options: Callable[[str, str], list[str]] | None = None
    output_delay: Callable[[str, str], dict | None] | None = None
    quiet: Callable[[str, str], bool] | None = None
    ble: BleBackend | None = None
    devices: DeviceBackend | None = None
    hid: HidBackend | None = None
    audio_input: AudioCaptureBackend | None = None
    profile_switch: ProfileBackend | None = None
    sendspin_transport: SendspinTransportBackend | None = None
    sendspin_audio: Callable[[], SendspinOutputStream] | None = None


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
                if version > 8:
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
                if version < 5:
                    self.db.execute(
                        "ALTER TABLE session ADD COLUMN updates INTEGER NOT NULL DEFAULT 0"
                    )
                if version < 6:
                    self.db.execute(
                        "CREATE TABLE ble_config(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL DEFAULT '{}')"
                    )
                    self.db.execute(
                        "INSERT OR IGNORE INTO ble_config(id,enabled,body) VALUES(1,0,'{}')"
                    )
                    self.db.execute(
                        "CREATE TABLE ble_bonds(adapter TEXT NOT NULL, address TEXT NOT NULL, PRIMARY KEY(adapter, address))"
                    )
                if version < 7:
                    self.db.execute(
                        "CREATE TABLE devices("
                        "device_id TEXT PRIMARY KEY, "
                        "device_key TEXT UNIQUE NOT NULL, "
                        "adapter_id TEXT NOT NULL, "
                        "address TEXT NOT NULL, "
                        "speaker_id TEXT, "
                        "owned INTEGER NOT NULL DEFAULT 0, "
                        "config_revision INTEGER NOT NULL DEFAULT 1, "
                        "body TEXT NOT NULL)"
                    )
                    self.db.execute(
                        "CREATE TABLE device_removed("
                        "device_id TEXT PRIMARY KEY, "
                        "result TEXT NOT NULL)"
                    )
                    self.db.execute(
                        "CREATE TABLE device_requests("
                        "id TEXT PRIMARY KEY, "
                        "fingerprint TEXT NOT NULL, "
                        "result TEXT NOT NULL, "
                        "job TEXT UNIQUE)"
                    )
                    self.db.execute("PRAGMA user_version=7")
                if version < 8:
                    self.db.execute(
                        "CREATE TABLE IF NOT EXISTS sendspin_config("
                        "id INTEGER PRIMARY KEY CHECK(id=1), "
                        "enabled INTEGER NOT NULL DEFAULT 0, "
                        "body TEXT NOT NULL DEFAULT '{}')"
                    )
                    self.db.execute(
                        "INSERT OR IGNORE INTO sendspin_config(id,enabled,body) VALUES(1,0,'{}')"
                    )
                    self.db.execute(
                        "CREATE TABLE IF NOT EXISTS sendspin_clients("
                        "speaker_id TEXT PRIMARY KEY, "
                        "client_id TEXT UNIQUE NOT NULL, "
                        "pairing_json TEXT NOT NULL DEFAULT '{}')"
                    )
                    self.db.execute("PRAGMA user_version=8")
        except BaseException:
            self.db.close()
            raise

    def identity(self) -> str:
        return self.db.execute("SELECT bridge_id FROM identity WHERE id=1").fetchone()[
            0
        ]

    def session(self) -> Session | None:
        row = self.db.execute(
            "SELECT controller,secret,token_hash,origins,updates FROM session WHERE id=1"
        ).fetchone()
        if not row:
            return None
        return Session(row[0], row[1], row[2], json.loads(row[3]), bool(row[4]))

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
                """INSERT INTO session(id,controller,secret,token_hash,origins,updates) VALUES(1,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash, origins=excluded.origins, updates=excluded.updates
                WHERE controller=excluded.controller AND secret=excluded.secret""",
                (
                    session.controller,
                    session.secret,
                    session.token_hash,
                    json.dumps(session.origins),
                    session.updates,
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

    def ble_config(self) -> tuple[bool, dict]:
        row = self.db.execute(
            "SELECT enabled, body FROM ble_config WHERE id=1"
        ).fetchone()
        if not row:
            return False, {}
        return bool(row[0]), json.loads(row[1])

    def save_ble_config(self, enabled: bool, body: dict) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO ble_config(id,enabled,body) VALUES(1,?,?) "
                "ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled, body=excluded.body",
                (int(enabled), json.dumps(body)),
            )

    def add_ble_bond(self, adapter: str, address: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO ble_bonds(adapter, address) VALUES(?,?)",
                (adapter, address.upper()),
            )

    def has_ble_bond(self, adapter: str, address: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM ble_bonds WHERE adapter=? AND address=?",
            (adapter, address.upper()),
        ).fetchone()
        return row is not None

    def remove_ble_bond(self, adapter: str, address: str) -> None:
        with self.db:
            self.db.execute(
                "DELETE FROM ble_bonds WHERE adapter=? AND address=?",
                (adapter, address.upper()),
            )

    def sendspin_config(self) -> tuple[bool, dict]:
        row = self.db.execute(
            "SELECT enabled, body FROM sendspin_config WHERE id=1"
        ).fetchone()
        if not row:
            return False, {}
        return bool(row[0]), json.loads(row[1])

    def save_sendspin_config(self, enabled: bool, body: dict) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO sendspin_config(id,enabled,body) VALUES(1,?,?) "
                "ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled, body=excluded.body",
                (int(enabled), json.dumps(body)),
            )

    def sendspin_client_id(self, speaker_id: str) -> str:
        row = self.db.execute(
            "SELECT client_id FROM sendspin_clients WHERE speaker_id=?",
            (speaker_id,),
        ).fetchone()
        if row:
            return str(row[0])
        client_id = str(uuid4())
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO sendspin_clients(speaker_id, client_id, pairing_json) "
                "VALUES(?,?, '{}')",
                (speaker_id, client_id),
            )
        row = self.db.execute(
            "SELECT client_id FROM sendspin_clients WHERE speaker_id=?",
            (speaker_id,),
        ).fetchone()
        assert row
        return str(row[0])

    def sendspin_pairing(self, speaker_id: str) -> dict:
        row = self.db.execute(
            "SELECT pairing_json FROM sendspin_clients WHERE speaker_id=?",
            (speaker_id,),
        ).fetchone()
        if not row or not row[0]:
            return {}
        return json.loads(row[0])

    def save_sendspin_pairing(self, speaker_id: str, data: dict) -> None:
        self.sendspin_client_id(speaker_id)
        with self.db:
            self.db.execute(
                "UPDATE sendspin_clients SET pairing_json=? WHERE speaker_id=?",
                (json.dumps(data), speaker_id),
            )

    def delete_sendspin_client(self, speaker_id: str) -> None:
        with self.db:
            self.db.execute(
                "DELETE FROM sendspin_clients WHERE speaker_id=?",
                (speaker_id,),
            )
