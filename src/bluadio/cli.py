import argparse
import asyncio
import fcntl
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path

from aiohttp import web

from .api import Control
from .audio_capture import PipeWireCaptureBackend
from .ble_bluez import BleBlueZ
from .bluetooth_diagnostics import bluetooth_diagnostics
from .bluez import BlueZ
from .device_info import preload_metadata
from .discovery import addresses, advertise
from .graph import Graph, snapshot, wired_outputs
from .hid_evdev import LinuxHidEvdevBackend
from .host import Host, diagnostics
from .install import Installer
from .ledger import Fault
from .local import Local
from .player import Player
from .profile_switch import PipeWireProfileBackend
from .quality import silent, supported
from .release import trust
from .runtime import Database, Runtime
from .sendspin_audio import PipeWireSendspinOutput
from .sendspin_client import HAS_AIOSENDSPIN, AioSendspinTransport
from .terminal import LOCAL, converse, debug, logs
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


def _headset_backends(
    radio: BlueZ,
) -> tuple[PipeWireCaptureBackend | None, PipeWireProfileBackend | None]:
    if not shutil.which("pw-dump"):
        return None, None
    capture = (
        PipeWireCaptureBackend(lambda a: radio.paths.get(a), radio.has_audio_gateway)
        if shutil.which("pw-cat")
        else None
    )
    recovery = (
        PipeWireProfileBackend(lambda a: radio.paths.get(a))
        if shutil.which("wpctl")
        else None
    )
    return capture, recovery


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
    terminal = Local(api.proxy) if api.proxy else None
    if terminal:
        api.tap = terminal.tap
        if isinstance(runtime.bluetooth, BlueZ):
            runtime.bluetooth.trace = terminal.tap

    async def local(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            action = await asyncio.wait_for(reader.readline(), 3)
            if action.startswith(b"{") and terminal:
                await terminal.serve(json.loads(action), reader, writer)
                return
            if action == b"enroll\n":
                ips = addresses(host) if host == "0.0.0.0" else [host]
                data = {
                    "addresses": [
                        f"https://{ip}:{runner.addresses[0][1]}" for ip in ips
                    ],
                    "fingerprint": pin,
                    "code": api.issue(),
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
                if action == b"doctor\n" and isinstance(runtime.bluetooth, BlueZ):
                    radio = runtime.bluetooth
                    data["a2dp_delay"] = [*radio.delays.values(), *radio.closed_delays]
                if action == b"doctor\n":
                    data["bluetooth_diagnostics"] = await bluetooth_diagnostics(
                        api.devices, runtime.bluetooth
                    )
                if action == b"health\n":
                    data.update(
                        bridge_id=store.identity(),
                        fingerprint=pin,
                        bluetooth=bool(
                            api.proxy
                            and any(
                                not a.startswith("pw-")
                                for a in api.proxy.scans.adapters
                            )
                        ),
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
            # A suspended terminal never reads the rest. Do not wait for it.
            with suppress(ConnectionError):
                try:
                    async with asyncio.timeout(2):
                        await writer.wait_closed()
                except TimeoutError:
                    writer.transport.abort()

    try:
        await asyncio.to_thread(preload_metadata)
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
                if terminal:
                    await terminal.close()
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
            ble_radio = BleBlueZ()
            hid_backend = LinuxHidEvdevBackend()
            audio_input_backend, profile_backend = _headset_backends(radio)
            sendspin_transport = (
                AioSendspinTransport(store, state_dir=path)
                if HAS_AIOSENDSPIN
                and shutil.which("pw-cat")
                and shutil.which("pw-dump")
                else None
            )
            sendspin_audio = (
                (lambda: PipeWireSendspinOutput(lambda a: radio.paths.get(a)))
                if sendspin_transport is not None
                else None
            )

            def origins() -> list[str]:
                session = store.session()
                return session.origins if session and session.token_hash else []

            player = Player(lambda a: radio.paths.get(a), origins)
            current = Graph()

            async def outputs() -> list[dict]:
                nonlocal current
                current = await snapshot()
                return wired_outputs(current)

            def options(adapter: str, address: str) -> list[str]:
                wired = adapter.startswith("pw-")
                path = adapter if wired else radio.paths.get(adapter)
                sink = current.sink(path, address) if path else None
                return supported(current, sink, wired) if sink else []

            def quiet(adapter: str, address: str) -> bool:
                path = radio.paths.get(adapter)
                if not path or not radio.quiet(adapter, address):
                    return False
                known = silent(current, path, address)
                # With an audio stream in BlueZ but no card here, another session's
                # PipeWire has the speaker and may be in a call. Without either, the
                # speaker is only linked and nothing can play.
                return not radio.outgoing(adapter, address) if known is None else known

            installer = Installer(Path.home(), Host())
            updater = (
                Updater(installer, trust(), version("bluadio"))
                if path == installer.state and installed(installer)
                else None
            )
            await serve(
                Runtime(
                    store,
                    time.monotonic,
                    radio,
                    player,
                    updater,
                    outputs,
                    options,
                    output_delay=radio.output_delay,
                    quiet=quiet,
                    ble=ble_radio,
                    devices=radio,
                    hid=hid_backend,
                    audio_input=audio_input_backend,
                    profile_switch=profile_backend,
                    sendspin_transport=sendspin_transport,
                    sendspin_audio=sendspin_audio,
                ),
                stop,
                path,
                host,
                port,
                store,
            )
        finally:
            store.db.close()


SPEAKER = ("pair", "connect", "test", "play", "remove")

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


ADVICE |= {
    "adapter_unavailable": "No usable Bluetooth adapter. Run bluadio doctor.",
    "ambiguous": "Several speakers match. Use the five characters shown before the name.",
    "bond_missing": "The speaker did not answer. Put it in pairing mode and run bluadio pair again.",
    "cancelled": "Stopped by another command or because the service is stopping.",
    "disconnected": "The speaker refused the connection. Turn it on and disconnect it from other devices.",
    "file_unreadable": "Use a regular audio file in your home folder. The service cannot see /tmp.",
    "no_reply": "The service stopped or is an older version. Check bluadio status.",
    "not_found": "No such speaker answered. Put it in pairing mode and run bluadio scan.",
    "not_released": "The speaker has not confirmed the disconnection. The adapter is free again when it does. Turn the speaker off if this lasts.",
    "not_paired": "No such paired speaker. Run bluadio speakers or bluadio pair.",
    "pairing_rejected": "The speaker refused. Put it in pairing mode again. bluadio logs shows the reason.",
    "player_timeout": "The speaker connected, but playback did not start in time. Retry once. If it repeats, run bluadio debug.",
    "registered": "Home Assistant uses this speaker. Remove it there first.",
    "sink_missing": "No audio output appeared for this speaker. Run bluadio doctor and bluadio logs.",
    "timeout": "The speaker did not answer in time. Move it closer, turn it on and retry.",
    "unknown_result": "Bluetooth gave no clear answer. Run systemctl --user restart bluadio.service.",
    "unsupported_profile": "This device does not offer Bluetooth speaker audio (A2DP).",
}


def operate(args: argparse.Namespace) -> int:
    """Commands that use speakers from this terminal."""
    socket = args.data_dir / "control.sock"
    if args.action == "logs":
        return logs(args.lines, args.follow, args.bluetooth)
    if args.action == "debug":
        return debug(
            socket, lambda: asyncio.run(local_request(socket, "doctor")), args.lines
        )
    source = args.source
    if source and not source.startswith(("http://", "https://")):
        source = str(Path(source).expanduser().absolute())
    request = {
        "do": args.action,
        "target": args.speaker,
        "source": source,
        "seconds": args.seconds,
        "all": args.all,
        "volume": args.volume / 100,
    }
    shown = 0

    def show(text: str) -> None:
        nonlocal shown
        shown += 1
        print(text, flush=True)

    try:
        code = asyncio.run(converse(socket, request, show))
    except (FileNotFoundError, ConnectionError):
        print("Service is not running. Run systemctl --user start bluadio.service")
        return 1
    if code:
        print(explain(code))
        return 1
    if args.action == "speakers" and not shown:
        print("No paired speakers. Run bluadio scan, then bluadio pair NAME.")
    if args.action == "history" and not shown:
        print("No Home Assistant requests yet.")
    if args.action == "scan" and shown < 2:
        print("Nothing found. Put the speaker in pairing mode and retry.")
    return 0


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
        help=argparse.SUPPRESS,  # No longer needed. Accepted for older guides.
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
            "logs",
            "debug",
            *LOCAL,
        ],
        metavar="action",
        help="status, doctor, enroll, revoke, install, uninstall, preflight, update, "
        "rollback, scan, speakers, pair, connect, test, play, stop, remove, history, "
        "monitor, logs or debug",
    )
    parser.add_argument(
        "speaker", nargs="?", default="", help="Name or last five address characters"
    )
    parser.add_argument("source", nargs="?", default="", help="Audio file or URL")
    parser.add_argument("--volume", type=int, default=30, help="0 to 100, default 30")
    parser.add_argument("--seconds", type=int, default=15, help="Length of a scan")
    parser.add_argument("--all", action="store_true", help="Scan: show other devices")
    parser.add_argument("-n", "--lines", type=int, default=100, help="Log lines")
    parser.add_argument("-f", "--follow", action="store_true", help="Follow the log")
    parser.add_argument(
        "--bluetooth", action="store_true", help="Add the system Bluetooth log"
    )
    args = parser.parse_args()
    if args.speaker and args.action not in SPEAKER:
        parser.error(f"{args.action} takes no further arguments")
    if args.source and args.action != "play":
        parser.error("only play takes a file or URL")
    if args.action == "play" and not args.source:
        parser.error("use bluadio play SPEAKER FILE_OR_URL")
    if args.action in ("pair", "remove") and not args.speaker:
        parser.error(f"use bluadio {args.action} SPEAKER")
    if not 0 <= args.volume <= 100:
        parser.error("--volume is 0 to 100")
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
        if args.action in (*LOCAL, "logs", "debug"):
            parser.exit(operate(args))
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
