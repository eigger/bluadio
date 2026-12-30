import argparse
import asyncio
import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path

from aiohttp import web

from .api import Control
from .bluez import BlueZ
from .discovery import addresses, advertise
from .host import Host, diagnostics
from .install import Installer
from .ledger import Fault
from .player import Player
from .release import trust
from .runtime import Database, Runtime
from .tls import server_context
from .update import FINAL, Updater, installed


async def local_request(socket: Path, action: str) -> None:
    async with asyncio.timeout(8):
        reader, writer = await asyncio.open_unix_connection(socket)
        try:
            writer.write((action + "\n").encode())
            await writer.drain()
            line = await reader.readline()
            if not line:
                raise RuntimeError("No reply. Check service status before retrying.")
            if action.startswith("enroll") and sys.stdout.isatty():
                setup = json.loads(line)
                print("Home Assistant / Bluadio")
                for address in setup["addresses"]:
                    print("HTTPS", address, sep="  ")
                print("Fingerprint", setup["fingerprint"], sep="  ")
                print("One-time code", setup["code"], sep="  ")
                print("Valid for 10 minutes. Run bluadio enroll to replace this code.")
            else:
                print(line.decode().strip())
        finally:
            writer.close()
            await writer.wait_closed()


async def serve(
    runtime: Runtime,
    stop: asyncio.Event,
    path: Path,
    host: str,
    port: int,
    store: Database,
) -> None:
    ctx, pin = server_context(path, store.fingerprint())
    store.fingerprint(pin)
    api = Control(runtime)
    runner = web.AppRunner(api.app(), access_log=None)
    await runner.setup()
    socket = path / "control.sock"

    async def local(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            action = await asyncio.wait_for(reader.readline(), 3)
            if action in (b"enroll\n", b"enroll-update\n"):
                ips = addresses(host) if host == "0.0.0.0" else [host]
                data = {
                    "addresses": [
                        f"https://{ip}:{runner.addresses[0][1]}" for ip in ips
                    ],
                    "fingerprint": pin,
                    "code": api.issue(action == b"enroll-update\n"),
                    "expires_in_s": 600,
                }
            elif action == b"revoke\n":
                await api.revoke()
                data = {"revoked": True}
            elif action in (b"check\n", b"update\n", b"rollback\n"):
                try:
                    if not api.updates:
                        raise Fault(api.updates_error)
                    data = await api.updates.local(action.decode().strip())
                except Fault as exc:
                    data = {"error_code": exc.code}
                except (RuntimeError, OSError, sqlite3.Error) as exc:
                    print("Update command failed:", exc, flush=True)
                    data = {"error_code": "update_failed"}
            elif action in (b"status\n", b"doctor\n", b"health\n"):
                data = {
                    "version": version("bluadio"),
                    "address": runner.addresses,
                    "registered": bool(api.session and api.session.token_hash),
                    "subscribers": len(api.clients),
                    "maintenance": api.state()["maintenance"],
                }
                if action == b"health\n":
                    data.update(
                        bridge_id=store.identity(),
                        fingerprint=pin,
                        bluetooth=bool(api.proxy and api.proxy.scans.adapters),
                    )
                if action != b"status\n":
                    data.update(
                        sqlite=store.db.execute("PRAGMA quick_check").fetchone()[0]
                        == "ok",
                        tls=True,
                        bluetooth_backend=runtime.bluetooth is not None,
                        audio_backend=runtime.audio is not None,
                        adapters=[
                            {k: v[k] for k in ("transport", "available", "error_code")}
                            for v in (
                                api.proxy.scans.adapters if api.proxy else {}
                            ).values()
                        ],
                    )
            else:
                return
            writer.write((json.dumps(data) + "\n").encode())
            await writer.drain()
        finally:
            writer.close()

    try:
        await web.TCPSite(runner, host, port, ssl_context=ctx).start()
        if socket.is_socket():
            socket.unlink()
        async with await asyncio.start_unix_server(local, path=socket):
            print("HTTPS ready", flush=True)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(
                    advertise(host, runner.addresses[0][1], store.identity(), stop)
                )
                await stop.wait()
    finally:
        await runner.cleanup()


async def run(path: Path, action: str, host: str, port: int) -> None:
    if action == "serve":
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit("Use a private data directory owned by this user (mode 0700).")
    if action != "serve":
        await local_request(path / "control.sock", action)
        return
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    with (path / "service.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store = Database(path / "state.sqlite")
        try:
            radio = BlueZ()

            def origins() -> list[str]:
                session = store.session()
                return session.origins if session and session.token_hash else []

            player = Player(lambda a: radio.paths.get(a), origins)
            installer = Installer(Path.home(), Host())
            updater = (
                Updater(installer, trust(), version("bluadio"))
                if path == installer.state and installed(installer)
                else None
            )
            await serve(
                Runtime(store, time.monotonic, radio, player, updater),
                stop,
                path,
                host,
                port,
                store,
            )
        finally:
            store.db.close()


ADVICE = {
    "busy": "A speaker or another update is active. Stop playback and retry.",
    "update_unavailable": "This build has no release channel. Install an official release to receive updates.",
    "rollback_unavailable": "No previous version is stored on this device.",
    "download_failed": "Check the internet connection and retry. The current version keeps running.",
    "signature_invalid": "The release is not signed by a trusted key and was rejected. Do not install it by hand.",
    "checksum_mismatch": "The downloaded file is damaged and was rejected. Retry later.",
    "insufficient_space": "Free some disk space and retry. The current version keeps running.",
    "unsupported_platform": "This release does not support this system. The current version keeps running.",
    "health_check_failed": "The new version did not work here, so the previous version was restored.",
    "update_failed": "Check journalctl --user -u bluadio.service for the reason. The current version is kept.",
    "journal_unreadable": "Move ~/.local/share/bluadio/update.json aside, then run systemctl --user restart bluadio.service.",
    "launch_failed": "The rollback is prepared and runs at the next sign-in or restart of this device.",
    "restore_failed": "Restoring failed. Keep all files and check journalctl --user -u bluadio-update.service.",
}


def explain(code: str) -> str:
    return f"{code}: {ADVICE.get(code, 'Check bluadio status before retrying.')}"


async def ask(path: Path, action: str) -> dict:
    # Checking may download the signed list, so it takes longer than a status.
    async with asyncio.timeout(60):
        reader, writer = await asyncio.open_unix_connection(path)
        try:
            writer.write((action + "\n").encode())
            await writer.drain()
            return json.loads(await reader.readline())
        finally:
            writer.close()


def maintain(updater: Updater, action: str, check: bool) -> int:
    app = updater.app
    app.read()
    try:
        reply = asyncio.run(
            ask(app.state / "control.sock", "check" if check else action)
        )
    except (FileNotFoundError, ConnectionError):
        if action != "rollback":
            print("Service is not running. Start it with bluadio install and retry.")
            return 1
        # A stopped service cannot hold a speaker, so it can be recovered here.
        try:
            updater.recover()
        except Fault as exc:
            print(explain(exc.code))
            return 1
        reply = {}
    # A refusal has no status. A status may still carry an earlier job's error.
    if reply and "status" not in reply:
        print(explain(reply["error_code"]))
        return 1
    if reply and (check or reply["status"] not in ("pending", "installing")):
        latest = reply["latest_version"]
        if latest in (None, reply["installed_version"]):
            print("Up to date:", reply["installed_version"])
        else:
            print("Update available:", latest, reply["release_url"])
            print("Run bluadio update to install it.")
        return 0
    print("Speakers are unavailable until this finishes.", flush=True)
    shown = ""
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        job = updater.job()
        if not job:
            break
        if job["status"] != shown:
            shown = job["status"]
            print(shown, job["from"], "->", job["to"], flush=True)
        if shown in FINAL:
            if job["error_code"]:
                print(explain(job["error_code"]))
            return 1 if job["error_code"] else 0
        time.sleep(0.5)
    print("Still running. Check bluadio status.")
    return 1


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=version("bluadio"))
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        / "bluadio",
    )
    parser.add_argument(
        "--keep-data",
        action="store_true",
        help="Remove authentication but keep identity and preferences",
    )
    parser.add_argument(
        "--enable-linger",
        action="store_true",
        help="Allow all user services to start without login",
    )
    parser.add_argument(
        "--allow-update",
        action="store_true",
        help="Let the controller enrolled with this code install updates",
    )
    parser.add_argument(
        "--check", action="store_true", help="Only look for a signed update"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument(
        "action",
        choices=[
            "serve",
            "status",
            "doctor",
            "enroll",
            "revoke",
            "install",
            "uninstall",
            "preflight",
            "update",
            "rollback",
            "apply-update",
        ],
    )
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "preflight":
            report = diagnostics()
            print(json.dumps(report))
            if not all(report.values()):
                parser.exit(1, "Resolve the missing components before installation.\n")
            return
        if args.action in ("install", "uninstall"):
            if os.getuid() == 0:
                parser.exit(1, "Run as the audio session user without sudo.\n")
            installer = Installer(Path.home(), Host())
            if args.action == "uninstall":
                installer.uninstall(args.keep_data)
                return
            if not getattr(sys, "frozen", False):
                parser.exit(1, "Run install from the standalone Linux build.\n")
            if (
                args.data_dir != installer.state
                or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
                != Path.home() / ".config"
            ):
                parser.exit(
                    1,
                    "Custom XDG paths are not supported by this build. No files changed.\n",
                )
            registered = installer.install(Path(sys.executable), args.enable_linger)
            print("Automatic startup enabled. Remove with", installer.link, "uninstall")
            if not registered:
                if sys.stdout.isatty():
                    asyncio.run(
                        local_request(installer.state / "control.sock", "enroll")
                    )
                else:
                    print(
                        "Run",
                        installer.link,
                        "enroll in a terminal to pair Home Assistant.",
                    )
            return
        if args.action in ("update", "rollback", "apply-update"):
            if os.getuid() == 0:
                parser.exit(1, "Run as the audio session user without sudo.\n")
            installer = Installer(Path.home(), Host())
            updater = Updater(installer, trust(), version("bluadio"))
            if args.action == "apply-update":
                updater.apply()
                return
            parser.exit(maintain(updater, args.action, args.check))
        if args.action == "enroll" and args.allow_update:
            args.action = "enroll-update"
        asyncio.run(run(args.data_dir, args.action, args.host, args.port))
    except BlockingIOError:
        parser.exit(1, "Already running. Use bluadio status.\n")
    except (ValueError, KeyError, TypeError):
        parser.exit(
            1,
            "Invalid local state. Restore the installation record or database from a private backup.\n",
        )
    except Fault as exc:
        parser.exit(1, explain(exc.code) + "\n")
    except RuntimeError as exc:
        parser.exit(1, str(exc) + "\n")
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        parser.exit(
            1,
            "Check the running service, data directory, OpenSSL and port. Preserve existing data.\n",
        )
