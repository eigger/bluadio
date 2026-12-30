"""Switch versions in a separate user process that survives a power cut.

The service prepares files and a journal. A temporary systemd unit, running the
previous program, performs the switch. Its boot link stays until the journal is
final, so an interrupted switch is always undone, even if the new program cannot
start.
"""

import asyncio
import errno
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from . import release
from .host import environment
from .install import (
    NEW,
    Installer,
    digest,
    exists,
    helper_text,
    part,
    publish,
    sync,
)
from .ledger import Fault, require
from .release import Offer, Trust

FINAL = ("succeeded", "rolled_back", "failed")
MARGIN = 64 * 2**20


class JournalError(RuntimeError):
    pass


def failure(exc: Exception) -> str:
    if isinstance(exc, Fault):
        return exc.code
    if isinstance(exc, JournalError):
        return "journal_unreadable"
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return "insufficient_space"
    return "update_failed"


def snapshot(source: Path, target: Path) -> None:
    """A private, consistent copy that appears only when complete."""
    temp = part(target)
    temp.unlink(missing_ok=True)
    os.close(os.open(temp, NEW, 0o600))
    try:
        old, new = sqlite3.connect(source), sqlite3.connect(temp)
        try:
            old.backup(new)
        finally:
            new.close()
            old.close()
        with temp.open("rb") as done:
            os.fsync(done.fileno())
        os.replace(temp, target)
        sync(target.parent)
    finally:
        temp.unlink(missing_ok=True)


def fit(path: Path, template: Path) -> None:
    """Return a migrated database to the schema an older program can open.

    Rows are never taken from the template. Generations, closed leases, request
    results, removals and revocations made since then all stay in force.
    """
    current = sqlite3.connect(path)
    try:
        version = current.execute("PRAGMA user_version").fetchone()[0]
        if not template.exists():
            return
        old = sqlite3.connect(template)
        try:
            if version <= old.execute("PRAGMA user_version").fetchone()[0]:
                return
        finally:
            old.close()
        temp = part(path)
        try:
            snapshot(template, temp)
            new = sqlite3.connect(temp)
            try:
                with new:
                    for (table,) in new.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    ).fetchall():
                        names = [
                            row[1]
                            for row in new.execute(f'PRAGMA table_info("{table}")')
                        ]
                        have = {
                            row[1]
                            for row in current.execute(f'PRAGMA table_info("{table}")')
                        }
                        require(have.issuperset(names), "data_incompatible")
                        columns = ",".join(f'"{n}"' for n in names)
                        new.execute(f'DELETE FROM "{table}"')
                        new.executemany(
                            f'INSERT INTO "{table}"({columns}) VALUES({",".join("?" * len(names))})',
                            current.execute(f'SELECT {columns} FROM "{table}"'),
                        )
                require(
                    new.execute("PRAGMA quick_check").fetchone()[0] == "ok",
                    "data_incompatible",
                )
            finally:
                new.close()
            with temp.open("rb") as done:
                os.fsync(done.fileno())
            os.replace(temp, path)
            sync(path.parent)
        finally:
            temp.unlink(missing_ok=True)
    except sqlite3.Error:
        raise Fault("data_incompatible") from None
    finally:
        current.close()


def scrub(path: Path) -> None:
    """Rollback needs only the old schema. Keep no registration or history."""
    if not path.exists():
        return
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("PRAGMA secure_delete=ON")
            for (table,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall():
                db.execute(f'DELETE FROM "{table}"')
    finally:
        db.close()


class Updater:
    def __init__(self, app: Installer, source: Trust | None, version: str):
        self.app = app
        self.host = app.host
        self.source = source
        self.version = version
        self.patience = 90.0
        self.pause = 1.0

    # Journal

    def job(self) -> dict | None:
        path = self.app.journal
        try:
            if path.is_symlink():
                raise ValueError
            data = json.loads(path.read_text())
            if data["format"] != 1 or not isinstance(data["status"], str):
                raise ValueError
            return data
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError):
            raise JournalError(
                "Unreadable update journal. Preserve update.json and check the installed version."
            ) from None

    def save(self, job: dict) -> None:
        path = self.app.journal
        publish(path, json.dumps(job).encode(), replace=exists(path))

    def active(self) -> bool:
        job = self.job()
        return bool(job and job["status"] not in FINAL)

    def fail(self, job: dict, code: str) -> dict:
        job.update(status="failed", phase="done", error_code=code, finished=time.time())
        self.save(job)
        return job

    def recent(self, job: dict, seconds: float) -> bool:
        return job["status"] not in FINAL or (
            0 <= time.time() - job.get("finished", 0) < seconds
        )

    def interrupted(self) -> None:
        """Called at service start. Preparation never outlives its process."""
        try:
            with self.app.locked():
                self.expire()
        except BlockingIOError:
            pass  # A local rollback or the switch itself is at work.

    def expire(self) -> None:
        job = self.job()
        if job and (
            job["status"] == "installing" or job["error_code"] == "restore_failed"
        ):
            return
        # Free the space first. The journal needs some of it.
        self.discard()
        if job and job["status"] == "pending":
            self.fail(job, "interrupted")

    # Preparation, in the service or a local command

    async def check(self) -> Offer:
        if not self.source:
            raise Fault("update_unavailable")
        return await release.latest(self.source)

    def newer(self, offer: Offer) -> bool:
        return release.order(offer.version) > release.order(self.version)

    def begin(self, rid: str, kind: str, target: str) -> dict:
        """The caller has made sure that no other preparation is running."""
        old = self.job()
        require(not old or old["status"] != "installing", "busy")
        job = {
            "format": 1,
            "request_id": rid,
            "kind": kind,
            "from": self.version,
            "to": target,
            "status": "pending",
            "phase": "preparing",
            "error_code": None,
            "attempts": 0,
        }
        self.save(job)
        return job

    def discard(self) -> None:
        for path in (self.app.archive, self.app.next):
            path.unlink(missing_ok=True)
        self.app.discard_parts()

    def reset(self) -> None:
        # A local rollback may be writing one of these files under this lock.
        try:
            with self.app.locked():
                self.discard()
        except BlockingIOError:
            raise Fault("busy") from None

    async def install(
        self,
        job: dict,
        offer: Offer,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        """Any failure here leaves the running version untouched."""
        app = self.app

        def report(value: int) -> None:
            if progress:
                progress(value)

        try:
            asset = offer.asset
            if not asset or not self.source:
                raise Fault("unsupported_platform")
            require(release.API in offer.apis, "unsupported_api")
            await asyncio.to_thread(self.reset)
            free = shutil.disk_usage(app.root).free
            need = asset["size"] + asset["unpacked"] + 2 * app.exe.stat().st_size
            require(free >= need + MARGIN, "insufficient_space")
            report(5)
            total = asset["size"]

            def downloaded(received: int) -> None:
                if total > 0:
                    report(5 + int(65 * min(received, total) / total))

            await release.download(
                self.source, asset, app.archive, on_progress=downloaded
            )
            report(70)
            await asyncio.to_thread(release.unpack, app.archive, asset, app.next)
            app.archive.unlink()
            report(80)
            await asyncio.to_thread(self.trial, offer.version)
            report(90)
            await asyncio.to_thread(self.stage, job)
        except Exception as exc:
            await asyncio.to_thread(self.abandon, job, exc)
        else:
            report(95)

    async def rollback(
        self, job: dict, progress: Callable[[int], None] | None = None
    ) -> None:
        try:
            if progress:
                progress(10)
            await asyncio.to_thread(self.stage, job)
        except Exception as exc:
            await asyncio.to_thread(self.abandon, job, exc)
        else:
            if progress:
                progress(95)

    def recover(self) -> None:
        """Roll back while the service is stopped, or keeps failing to start.

        One lock covers everything, so a service starting now leaves it alone.
        """
        with self.app.locked():
            self.expire()
            target = self.previous()
            if not target:
                raise Fault("rollback_unavailable")
            job = self.begin(str(uuid4()), "rollback", target)
            try:
                self.prepare(job)
            except Exception as exc:
                self.abandon(job, exc, self.discard)
                raise Fault(job["error_code"]) from None
        try:
            self.host.launch()
        except (OSError, subprocess.SubprocessError):
            raise Fault("launch_failed") from None

    def abandon(
        self, job: dict, exc: Exception, clear: Callable[[], None] | None = None
    ) -> None:
        """Always settle the job, whatever else goes wrong."""
        code = failure(exc)
        if code == "update_failed":
            print("Update stopped:", exc, flush=True)
        job.update(status="failed", phase="done", error_code=code, finished=time.time())
        try:
            (clear or self.reset)()
        except (OSError, RuntimeError, Fault):
            pass
        self.save(job)
        try:
            self.withdraw()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # Either not ours, or harmless: it does nothing for a settled job.
            pass

    def trial(self, version: str) -> None:
        """Prove that the verified program loads on this system."""
        try:
            result = subprocess.run(
                [self.app.next, "--version"],
                capture_output=True,
                text=True,
                timeout=60,
                env=dict(environment(), PYINSTALLER_RESET_ENVIRONMENT="1"),
            )
        except (OSError, subprocess.SubprocessError):
            raise Fault("unsupported_platform") from None
        require(
            result.returncode == 0 and result.stdout.strip() == version,
            "unsupported_platform",
        )

    def previous(self) -> str | None:
        """The version that rollback would restore."""
        data = self.app.read()
        saved = data.get("previous")
        if not saved or saved["binary"] == data["binary"] or data.get("pending"):
            return None
        path = self.app.previous
        if path.is_symlink() or not path.is_file() or digest(path) != saved["binary"]:
            return None
        return saved["version"]

    def stage(self, job: dict) -> None:
        try:
            with self.app.locked():
                self.prepare(job)
        except BlockingIOError:
            raise Fault("busy") from None
        # The journal is committed, so a failed launch must not undo it. The
        # service retries, and the boot link covers a restart.
        try:
            self.host.launch()
        except (OSError, subprocess.SubprocessError):
            pass

    def prepare(self, job: dict) -> None:
        app = self.app
        data = app.read()
        require(data["phase"] == "installed", "update_unavailable")
        app.verify(data)
        if job["kind"] == "update":
            publish(app.previous, app.exe, replace=exists(app.previous))
            target, fallback = app.next, app.previous
        else:
            require(self.previous() == job["to"], "rollback_unavailable")
            publish(app.next, app.exe, replace=exists(app.next))
            target, fallback = app.previous, app.next
        require(digest(fallback) == data["binary"], "update_failed")
        job.update(
            target=digest(target),
            fallback=data["binary"],
            status="installing",
            phase="ready",
        )
        app.verify_helper()
        program = app.previous if job["kind"] == "update" else app.next
        publish(app.helper, helper_text(program).encode(), replace=exists(app.helper))
        app.helper_boot.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not exists(app.helper_boot):
            app.helper_boot.symlink_to(app.helper)
        sync(app.helper_boot.parent)
        self.host.reload()
        self.save(job)

    # The switch, in the temporary unit

    def withdraw(self) -> None:
        app = self.app
        if not app.updating():
            return
        app.verify_helper()
        app.helper_boot.unlink(missing_ok=True)
        app.helper.unlink(missing_ok=True)
        self.host.reload()

    def apply(self) -> None:
        deadline = time.monotonic() + self.patience
        while True:
            try:
                with self.app.locked():
                    self.resume()
                return
            except BlockingIOError:
                # Another install command. It cannot last long.
                if time.monotonic() >= deadline:
                    raise
                time.sleep(self.pause)

    def resume(self) -> None:
        job = self.job()
        if not job or job["status"] != "installing" or not exists(self.app.record):
            self.withdraw()
            return
        data = self.app.read()
        if job["phase"] == "confirmed":
            self.complete(job, data)
            return
        if job["phase"] == "ready":
            try:
                self.switch(job, data)
            except Exception as exc:
                job["error_code"] = failure(exc)
            else:
                self.complete(job, data)
                return
        elif job["phase"] == "switching":
            job["error_code"] = "interrupted"
        self.revert(job, data)

    def paths(self, job: dict) -> tuple[Path, Path]:
        app = self.app
        if job["kind"] == "update":
            return app.next, app.previous
        return app.previous, app.next

    def facts(self) -> dict:
        path = self.app.state / "state.sqlite"
        db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
        try:
            bridge, pin, owner = db.execute(
                "SELECT bridge_id,fingerprint,owner_hash FROM identity WHERE id=1"
            ).fetchone()
            row = db.execute("SELECT token_hash FROM session WHERE id=1").fetchone()
            return {
                "bridge_id": bridge,
                "fingerprint": pin,
                "owner": owner,
                "registered": bool(row and row[0]),
            }
        finally:
            db.close()

    def restore_identity(self, job: dict) -> None:
        """These values never change once set, so a failed version cannot win."""
        path = self.app.state / "state.sqlite"
        db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
        try:
            with db:
                db.execute(
                    """UPDATE identity SET bridge_id=coalesce(?,bridge_id),
                    fingerprint=coalesce(?,fingerprint),
                    owner_hash=coalesce(?,owner_hash) WHERE id=1""",
                    (job.get("bridge_id"), job.get("fingerprint"), job.get("owner")),
                )
        finally:
            db.close()

    def switch(self, job: dict, data: dict) -> None:
        app = self.app
        target, fallback = self.paths(job)
        app.verify(data)
        require(
            digest(target) == job["target"] and digest(fallback) == job["fallback"],
            "checksum_mismatch",
        )
        try:
            job["bluetooth"] = self.host.report(app.state).get("bluetooth")
        except (OSError, ValueError, LookupError):
            job["bluetooth"] = False  # Not running, so there is nothing to compare.
        self.host.stop()
        job.update({k: v for k, v in self.facts().items() if k != "registered"})
        if job["kind"] == "update":
            snapshot(app.state / "state.sqlite", app.backup)
        data["pending"] = job["target"]
        app.write(data, "installed")
        job["phase"] = "switching"
        self.save(job)
        if job["kind"] == "rollback":
            fit(app.state / "state.sqlite", app.backup)
        publish(app.exe, target, replace=True)
        app.start()
        self.healthy(job, job["to"])
        job["phase"] = "confirmed"
        self.save(job)

    def healthy(self, job: dict, version: str) -> None:
        """Same identity, administrator, database and radio access as before."""
        deadline = time.monotonic() + self.patience
        passed = 0
        while time.monotonic() < deadline:
            try:
                facts = self.facts()
                report = self.host.report(self.app.state)
                ok = (
                    report["version"] == version
                    and report["sqlite"]
                    and report["probe"]
                    and report["registered"] == facts["registered"]
                    and all(
                        report[k] == facts[k] == job.get(k, facts[k])
                        for k in ("bridge_id", "fingerprint")
                    )
                    and facts["owner"] == (job.get("owner") or facts["owner"])
                    and (report["bluetooth"] or not job.get("bluetooth"))
                )
            except (
                OSError,
                KeyError,
                ValueError,
                TypeError,
                sqlite3.Error,
                subprocess.SubprocessError,
            ):
                ok = False
            passed = passed + 1 if ok else 0
            if passed == 2:
                return
            time.sleep(self.pause)
        raise Fault("health_check_failed")

    def complete(self, job: dict, data: dict) -> None:
        update = job["kind"] == "update"
        data["binary"] = job["target"]
        data["previous"] = (
            {"version": job["from"], "binary": job["fallback"]} if update else None
        )
        data.pop("pending", None)
        self.app.write(data, "installed")
        if update:
            scrub(self.app.backup)
        self.close(job, "succeeded" if update else "rolled_back", None)
        if not update:
            self.app.previous.unlink(missing_ok=True)
            self.app.backup.unlink(missing_ok=True)

    def close(self, job: dict, status: str, code: str | None) -> None:
        job.update(status=status, phase="done", error_code=code, finished=time.time())
        self.save(job)
        self.withdraw()
        self.discard()

    def revert(self, job: dict, data: dict) -> None:
        """Repeatable from any point. Retried by the unit, then by the next boot."""
        app = self.app
        job["phase"] = "reverting"
        job["attempts"] += 1
        try:
            self.save(job)
        except OSError:
            # Undoing an update does not need the new program. Its space lets
            # the journal advance, so a retry cannot repeat the whole switch.
            if job["kind"] == "update":
                self.discard()
            try:
                self.save(job)
            except OSError:
                pass  # Even so, do not keep the previous version stopped.
        _, fallback = self.paths(job)
        try:
            require(digest(fallback) == job["fallback"], "checksum_mismatch")
            self.host.stop()
            if job["kind"] == "update" and data.get("pending"):
                fit(app.state / "state.sqlite", app.backup)
                self.restore_identity(job)
            if digest(app.exe) != job["fallback"]:
                publish(app.exe, fallback, replace=True)
            app.start()
            self.healthy(job, job["from"])
        except Exception:
            if job["attempts"] < 3:
                raise
            # Keep both programs and databases for manual recovery.
            self.fail(job, "restore_failed")
            self.withdraw()
            return
        data["binary"] = job["fallback"]
        if job["kind"] == "update":
            data["previous"] = None  # Overwritten while preparing.
        data.pop("pending", None)
        app.write(data, "installed")
        if job["kind"] == "update":
            app.backup.unlink(missing_ok=True)
        self.close(
            job,
            "rolled_back" if job["kind"] == "update" else "failed",
            job["error_code"] or "update_failed",
        )


def installed(app: Installer) -> bool:
    """Only the managed copy may replace itself."""
    try:
        return (
            bool(getattr(sys, "frozen", False))
            and Path(sys.executable) == app.exe
            and app.read()["phase"] in ("starting", "installed")
        )
    except (RuntimeError, ValueError, OSError):
        return False
