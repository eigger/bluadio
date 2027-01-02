"""All ownership transitions occur synchronously on the service event loop."""

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Callable
from uuid import UUID


class Fault(Exception):
    def __init__(
        self,
        code: str,
        status: int = 409,
        *,
        retryable: bool = False,
        recovery: str | None = None,
    ):
        self.code = code
        self.status = status
        self.retryable = retryable
        self.recovery = recovery
        super().__init__(code)


def require(ok: object, code: str = "invalid_argument", status: int = 422) -> None:
    if not ok:
        raise Fault(code, status)


def uuid(value: str) -> str:
    require(isinstance(value, str) and str(UUID(value)) == value)
    return value


def integer(value: int) -> int:
    require(type(value) is int and 0 < value < 2**63)
    return value


def key(value: str) -> str:
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))
    return value


def signature(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def lookup(db: sqlite3.Connection, query: str, *params: object) -> dict | None:
    row = db.execute(query, params).fetchone()
    return json.loads(row[0]) if row else None


class Ledger:
    def __init__(self, db: sqlite3.Connection, clock: Callable[[], float], bridge: str):
        self.db = db
        self.clock = clock
        self.bridge = bridge
        self.deadlines: dict[str, float] = {}
        with db:
            db.execute("UPDATE leases SET status='draining' WHERE status='active'")
            db.execute("""UPDATE requests SET result=json_set(result,'$.status','unknown')
                WHERE json_extract(result,'$.status')='pending'""")

    def request(self, rid: str, fingerprint: str | None = None) -> dict | None:
        row = self.db.execute(
            "SELECT fingerprint,result FROM requests WHERE id=?", (uuid(rid),)
        ).fetchone()
        if not row:
            return None
        require(not fingerprint or row[0] == fingerprint, "request_conflict", 409)
        return json.loads(row[1])

    def record(
        self, rid: str, fp: str, kind: str, lid: str | None, **extra: object
    ) -> None:
        result: dict = {
            "kind": kind,
            "lease_id": lid,
            "status": "pending",
            "error_code": None,
        }
        result.update(extra)
        self.db.execute(
            "INSERT INTO requests VALUES(?,?,?,?)",
            (rid, fp, json.dumps(result), result.get("job_id")),
        )

    def finish(
        self, rid: str, status: str, error: str | None = None, **extra: object
    ) -> dict:
        result = self.request(rid)
        assert result
        result.update(status=status, error_code=error, **extra)
        self.db.execute(
            "UPDATE requests SET result=? WHERE id=?", (json.dumps(result), rid)
        )
        return result

    def get(self, lid: str) -> dict:
        row = self.db.execute(
            "SELECT status,body FROM leases WHERE id=?", (uuid(lid),)
        ).fetchone()
        if not row:
            raise Fault("not_found", 404)
        status, body = row
        remaining = self.deadlines.get(lid, 0) - self.clock()
        return dict(
            json.loads(body),
            status=status,
            termination_confirmed=status == "released",
            ttl_s=max(0, math.ceil(remaining)) if status == "active" else 0,
        )

    def live(self) -> list[dict]:
        return [
            self.get(row[0])
            for row in self.db.execute(
                "SELECT id FROM leases WHERE status IN ('active','draining')"
            )
        ]

    def valid(self, lid: str) -> bool:
        return (
            self.deadlines.get(lid, float("-inf")) > self.clock()
            and self.get(lid)["status"] == "active"
        )

    def active(self, body: dict, purpose: str) -> dict:
        lid = uuid(body["lease_id"])
        lease = self.get(lid)
        require(
            self.valid(lid)
            and integer(body["generation"]) == lease["generation"]
            and lease.get("purpose") == purpose,
            "lease_expired",
            409,
        )
        return lease

    def high(self, device: str, generation: int) -> int:
        row = self.db.execute(
            "SELECT high FROM generations WHERE device=?", (device,)
        ).fetchone()
        self.db.execute(
            "INSERT INTO generations VALUES(?,?) ON CONFLICT(device) DO UPDATE SET high=max(high,excluded.high)",
            (device, generation),
        )
        return row[0] if row else 0

    def acquire(self, b: dict, controller: str, available: set[str]) -> dict:
        rid = uuid(b["request_id"])
        lid = uuid(b["lease_id"])
        sid = uuid(b["speaker_id"])
        device = key(b["device_key"])
        gen = integer(b["generation"])
        adapter = b["adapter_id"]
        require(
            isinstance(adapter, str)
            and adapter
            and b["purpose"] in ("pair", "playback")
        )
        require(
            b["controller_id"] == controller and b["bridge_id"] == self.bridge,
            "forbidden",
            403,
        )
        allowed = {
            "request_id",
            "lease_id",
            "speaker_id",
            "device_key",
            "generation",
            "adapter_id",
            "controller_id",
            "bridge_id",
            "purpose",
        }
        if b["purpose"] == "playback":
            allowed.add("route_id")
            uuid(b["route_id"])
            if "source" in b:
                source = b["source"]
                require(source in ("mpv", "sendspin"))
                allowed.add("source")
                if source == "sendspin":
                    require("source_request_id" in b)
                    uuid(b["source_request_id"])
                    allowed.add("source_request_id")
                else:
                    require("source_request_id" not in b)
            else:
                require("source_request_id" not in b)
        require(b.keys() == allowed)
        fp = signature(b)
        existing = self.request(rid, fp)
        if existing:
            if existing["error_code"]:
                raise Fault(existing["error_code"])
            require(self.valid(lid), "lease_expired", 409)
            return self.get(lid)
        require(
            not self.db.execute("SELECT 1 FROM leases WHERE id=?", (lid,)).fetchone(),
            "lease_expired",
            409,
        )
        error = None
        with self.db:
            previous = self.high(device, gen)
            route = lookup(
                self.db, "SELECT body FROM routes WHERE sid=? OR device=?", sid, device
            )
            if gen <= previous:
                error = "stale_generation"
            elif adapter not in available:
                error = "adapter_unavailable"
            elif any(
                x["device_key"] == device
                or x["speaker_id"] == sid
                or x["adapter_id"] == adapter
                for x in self.live()
            ):
                error = "busy"
            elif route and (
                route["speaker_id"] != sid or route["device_key"] != device
            ):
                error = "identity_conflict"
            elif b["purpose"] == "playback" and (
                not route
                or route["route_id"] != b["route_id"]
                or route["adapter_id"] != adapter
            ):
                error = "route_mismatch"
            self.db.execute(
                "INSERT INTO leases VALUES(?,?,?)",
                (lid, "rejected" if error else "active", json.dumps(b)),
            )
            self.record(
                rid,
                fp,
                "lease",
                lid,
                status="failed" if error else "succeeded",
                error_code=error,
            )
        if error:
            raise Fault(error)
        self.deadlines[lid] = self.clock() + 15
        return self.get(lid)

    def renew(self, lid: str, b: dict) -> dict:
        lease = self.get(lid)
        require(
            self.valid(lid)
            and integer(b["generation"]) == lease["generation"]
            and key(b["device_key"]) == lease["device_key"]
            and b["controller_id"] == lease["controller_id"],
            "lease_expired",
            409,
        )
        self.deadlines[lid] = self.clock() + 15
        return self.get(lid)

    def cancel(self, lid: str, device: str, generation: int) -> dict:
        uuid(lid)
        key(device)
        integer(generation)
        with self.db:
            body = {
                "lease_id": lid,
                "bridge_id": self.bridge,
                "device_key": device,
                "generation": generation,
            }
            self.db.execute(
                "INSERT OR IGNORE INTO leases VALUES(?,'released',?)",
                (lid, json.dumps(body)),
            )
            lease = self.get(lid)
            require(
                lease["generation"] == generation and lease["device_key"] == device,
                "lease_mismatch",
                409,
            )
            self.high(device, generation)
            self.db.execute(
                """UPDATE leases SET status=CASE WHEN status='rejected' THEN 'released' ELSE 'draining' END
                WHERE id=? AND status IN ('active','rejected')""",
                (lid,),
            )
        self.deadlines.pop(lid, None)
        return self.get(lid)

    def released(self, lid: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE leases SET status='released' WHERE id=? AND status='draining'",
                (lid,),
            )
