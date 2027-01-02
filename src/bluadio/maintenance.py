"""Service side of updates. The lock and lease checks share one event-loop step."""

import asyncio
import random
import sqlite3
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from .ledger import Fault, require, signature, uuid
from .proxy import Proxy
from .release import Offer
from .update import FINAL, Updater

CHECK_INTERVAL = 6 * 3600.0
# Without any result yet, for example while the network starts, retry sooner.
FIRST_RETRY = 600.0
# A finished result stays visible this long, then the status is idle again.
SHOWN = 600.0


class Maintenance:
    def __init__(
        self, updater: Updater, proxy: Proxy, emit: Callable[[str, dict], None]
    ):
        self.updater = updater
        self.proxy = proxy
        self.emit = emit
        self.offer: Offer | None = None
        self.checked_at: str | None = None
        self.check_error: str | None = None
        self.checking: asyncio.Task[Offer] | None = None
        self.task: asyncio.Task | None = None
        self.job: dict | None = None
        self.status = ""
        self.progress: int | None = None
        self.next_check = proxy.runtime.clock() + random.uniform(5, 30)
        self.next_launch = proxy.runtime.clock() + 120
        updater.interrupted()
        job = updater.job()
        proxy.maintenance = bool(job and job["status"] not in FINAL)
        if job:
            self.record(job)

    def record(self, job: dict) -> None:
        """Carry the journal's outcome over to the request ledger."""
        book = self.proxy.book
        request = book.request(job["request_id"])
        if not request or request["status"] not in ("pending", "unknown"):
            return
        if job["status"] not in FINAL:
            status = "pending"
        elif job["error_code"]:
            status = "failed"
        else:
            status = "succeeded"
        with book.db:
            book.finish(job["request_id"], status, job["error_code"])

    def latest(self) -> dict | None:
        """The journal, unless this job ended without space to write it down."""
        job = self.updater.job()
        mine = self.job
        if job and mine and job["request_id"] == mine["request_id"]:
            if job["status"] == "pending" and mine["status"] in FINAL:
                return mine
        return job

    def public(self) -> dict:
        job = self.latest()
        offer = self.offer
        latest = None
        if offer:
            if not self.updater.newer(offer):
                latest = self.updater.version
            elif offer.asset:
                latest = offer.version
        shown = job and self.updater.recent(job, SHOWN)
        status = job["status"] if job and shown else "idle"
        progress = (
            self.progress
            if self.progress is not None
            else (95 if status == "installing" else 0)
        )
        return {
            "installed_version": self.updater.version,
            "deployment": "standalone",
            "latest_version": latest,
            "supported_api_majors": list(offer.apis) if offer else [1],
            "release_url": offer.url if offer else None,
            "request_id": job["request_id"] if job else None,
            "status": status,
            "progress": progress if status in ("pending", "installing") else None,
            "error_code": job["error_code"] if job else None,
            **(
                {
                    "last_error": {
                        "at": job["finished"],
                        "code": job["error_code"],
                        "operation": "update",
                    }
                }
                if job and job.get("finished") and job.get("error_code")
                else {}
            ),
            "checked_at": self.checked_at,
            "check_error": self.check_error,
        }

    async def check(self) -> Offer:
        """Callers that arrive during a check share its result."""
        if not self.checking or self.checking.done():
            self.checking = asyncio.create_task(self.fetch())
        return await asyncio.shield(self.checking)

    async def fetch(self) -> Offer:
        self.next_check = self.proxy.runtime.clock() + CHECK_INTERVAL
        try:
            offer = await self.updater.check()
        except (Fault, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            # Keep the last known offer and the time it was confirmed.
            self.check_error = exc.code if isinstance(exc, Fault) else "check_failed"
            if not self.offer:
                self.next_check = self.proxy.runtime.clock() + FIRST_RETRY
            self.emit("update.updated", self.public())
            raise
        self.offer = offer
        self.checked_at = datetime.now(UTC).isoformat(timespec="seconds")
        self.check_error = None
        self.emit("update.updated", self.public())
        return offer

    async def refresh(self) -> dict:
        """A failed check is part of the report, not a failed request."""
        if not self.proxy.maintenance:
            try:
                await self.check()
            except (Fault, RuntimeError, OSError, subprocess.SubprocessError):
                pass
        return self.public()

    def request(self, body: dict) -> dict:
        """An authenticated remote request can only pick the offered version."""
        require(body.keys() == {"version", "request_id"})
        rid = uuid(body["request_id"])
        fingerprint = signature({"update": body})
        if self.proxy.book.request(rid, fingerprint):
            return {"request_id": rid}
        offer = self.offer
        if not offer or not offer.asset or not self.updater.newer(offer):
            raise Fault("update_unavailable")
        require(body["version"] == offer.version, "version_mismatch", 409)
        self.start("update", offer.version, rid, fingerprint, offer)
        return {"request_id": rid}

    async def local(self, kind: str) -> dict:
        """Commands from the control socket, which only this user can open."""
        offer = None
        if kind == "rollback":
            target = await asyncio.to_thread(self.updater.previous)
            if not target:
                raise Fault("rollback_unavailable")
        else:
            offer = await self.check()
            if not self.updater.newer(offer):
                return self.public()
            if not offer.asset:
                raise Fault("unsupported_platform")
            if kind == "check":
                return self.public()
            target = offer.version
        rid = str(uuid4())
        self.start(kind, target, rid, signature({kind: rid}), offer)
        return self.public()

    def start(
        self, kind: str, target: str, rid: str, fingerprint: str, offer: Offer | None
    ) -> None:
        proxy = self.proxy
        # No await between this check and the lock.
        if proxy.maintenance or proxy.busy():
            raise Fault("busy")
        with proxy.db:
            proxy.book.record(rid, fingerprint, "update", None)
        try:
            job = self.updater.begin(rid, kind, target)
        except Exception:
            with proxy.db:
                proxy.book.finish(rid, "failed", "update_failed")
            raise Fault("update_failed") from None
        proxy.maintenance = True
        self.job = job
        self.status = "pending"
        self.progress = 0
        last_emitted = 0
        self.next_launch = proxy.runtime.clock() + 120
        for adapter in proxy.scans.available():
            proxy.scans.pause(adapter)
        self.emit("update.updated", self.public())

        def report(percent: int) -> None:
            nonlocal last_emitted
            value = max(0, min(100, percent))
            if self.progress is not None and value <= self.progress:
                return
            self.progress = value
            try:
                latest = self.latest()
                status = latest["status"] if latest else self.status
                status_changed = status != self.status
                self.status = status
                if value - last_emitted >= 5 or value >= 95 or status_changed:
                    last_emitted = value
                    self.emit("update.updated", self.public())
            except (OSError, RuntimeError):
                # Progress telemetry must never abort a download or committed switch.
                return

        self.task = asyncio.create_task(
            self.updater.install(job, offer, report)
            if offer
            else self.updater.rollback(job, report)
        )

    async def poll(self) -> None:
        if self.task and not self.task.done():
            return
        if not self.proxy.maintenance:
            job = self.updater.job()
            if not job or job["status"] != "installing":
                return
            # A local rollback was committed while this service was starting.
            self.proxy.maintenance = True
            self.next_launch = self.proxy.runtime.clock() + 120
        job = self.latest()
        if job and job["status"] == "pending":
            # Nobody here is preparing it. A local rollback may be, under its lock.
            await asyncio.to_thread(self.updater.interrupted)
            job = self.latest()
        if job and job["status"] not in FINAL:
            if job["status"] != self.status:
                self.status = job["status"]
                self.emit("update.updated", self.public())
            if (
                job["status"] == "installing"
                and self.proxy.runtime.clock() >= self.next_launch
            ):
                self.next_launch = self.proxy.runtime.clock() + 120
                try:
                    await asyncio.to_thread(self.updater.host.launch)
                except (OSError, subprocess.SubprocessError):
                    pass
            return
        self.proxy.maintenance = False
        self.progress = None
        if job:
            try:
                self.record(job)
            except sqlite3.Error:
                pass  # Repeated from the journal at the next start.
        self.emit("update.updated", self.public())

    async def watch(self) -> None:
        while True:
            try:
                await self.poll()
                if (
                    self.updater.source
                    and not self.proxy.maintenance
                    and self.proxy.runtime.clock() >= self.next_check
                ):
                    await self.check()
            except (
                Fault,
                RuntimeError,
                OSError,
                sqlite3.Error,
                subprocess.SubprocessError,
            ):
                # Keep the last known offer. The next attempt is scheduled.
                pass
            await asyncio.sleep(1)

    async def close(self) -> None:
        for task in (self.checking, self.task):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
