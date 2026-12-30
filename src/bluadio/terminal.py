"""The terminal side of local commands. The service does the work."""

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import termios
import time
import tty
from collections.abc import Callable
from pathlib import Path

from .host import diagnostics, environment

LOCAL = (
    "scan",
    "speakers",
    "pair",
    "connect",
    "test",
    "play",
    "stop",
    "remove",
    "history",
    "monitor",
)
ADDRESS = re.compile(
    r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}[:_-]){4}"
    r"(?=[0-9A-Fa-f]{2}[:_-][0-9A-Fa-f]{2}(?![0-9A-Fa-f]))"
)
KEYS = "Keys: p pause or resume, + and - volume, m mute, q stop"


def hide(text: str) -> str:
    """Keep only the last two parts of a Bluetooth address."""
    return ADDRESS.sub("**:**:**:**:", text)


def plain(text: object) -> str:
    """Speakers choose their own names, so keep control codes off the screen."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def describe(e: dict) -> str | None:
    kind = e.get("event")
    who = plain(f"{e.get('id')}  {e.get('name')}")
    if kind == "found":
        note = {
            "speaker": "",
            "audio": "  (audio device)",
            "other": "  (not a speaker)",
        }
        signal_ = f"  {e['rssi']} dBm" if e.get("rssi") is not None else ""
        return who + note.get(e["kind"], "") + signal_
    if kind == "speaker":
        extra = "  connected" if e["connected"] else ""
        if e["home_assistant"]:
            extra += plain(f"  Home Assistant: {e['home_assistant']}")
        return who + extra
    if kind == "searching":
        return (
            f"Searching for {e['seconds']:g} seconds. Put the speaker in pairing mode."
        )
    if kind == "paired":
        return ("Already paired: " if e["already"] else "Paired: ") + who
    if kind == "playback":
        parts = [e["playback"]] if "playback" in e else []
        if "volume" in e:
            parts.append(f"volume {e['volume']:.0%}")
        if e.get("muted"):
            parts.append("muted")
        return ", ".join(parts).capitalize() or None
    if kind == "request":
        error = f"  {e['error_code']}" if e["error_code"] else ""
        return f"{e['kind']}  {e['status']}{error}"
    if kind == "trace":
        shown = " ".join(
            f"{k}={v}"
            for k, v in e["data"].items()
            if v is not None
            and not isinstance(v, (dict, list))
            and k != "device_key"
            and not k.endswith("_id")
        )
        return plain(f"{time.strftime('%H:%M:%S')} {e['kind']} {shown}")
    return {
        "pairing": f"Pairing {who}",
        "connecting": f"Connecting {who}",
        "connected": "Connected",
        "disconnected": "Disconnected",
        "left_connected": "Left connected, as it was before",
        "finished": "Playback finished",
        "stopped": f"Stopped {e.get('count')} local command(s)",
        "removed": f"Pairing removed: {who}",
    }.get(str(kind))


class Keys:
    """Single keys control the playback while this terminal is in front."""

    def __init__(
        self, send: Callable[[str, dict], None], stop: Callable[[], None], volume: float
    ):
        self.send = send
        self.stop = stop
        self.volume = volume
        self.paused = False
        self.muted = False

    def press(self, key: str) -> None:
        if key in "p ":
            self.paused = not self.paused
            self.send("pause" if self.paused else "resume", {})
        elif key in "+=-":
            step = -0.05 if key == "-" else 0.05
            self.volume = round(min(1, max(0, self.volume + step)), 2)
            self.send("volume_set", {"volume": self.volume})
        elif key == "m":
            self.muted = not self.muted
            self.send("mute_set", {"muted": self.muted})
        elif key == "q":
            self.stop()


async def converse(
    socket: Path, request: dict, show: Callable[[str], None]
) -> str | None:
    """Returns the error code, or nothing when it worked or the person stopped it."""
    reader, writer = await asyncio.open_unix_connection(socket)
    loop = asyncio.get_running_loop()
    stopped = False

    def stop() -> None:
        nonlocal stopped
        if stopped:  # The service finishes the clean-up by itself.
            writer.close()
        else:
            stopped = True
            writer.write_eof()

    def send(command: str, args: dict) -> None:
        if not stopped:
            writer.write(json.dumps({"command": command, **args}).encode() + b"\n")

    keys = Keys(send, stop, request.get("volume", 0.3))
    interactive = request["do"] in ("play", "test") and sys.stdin.isatty()
    saved = None

    def listen() -> None:
        # Buffered reads would leave later keys unseen.
        for key in os.read(sys.stdin.fileno(), 64).decode(errors="ignore"):
            keys.press(key)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)
    try:
        writer.write(json.dumps(request).encode() + b"\n")
        while line := await reader.readline():
            event = json.loads(line)
            if event.get("done"):
                code = event["error_code"]
                return None if stopped and code == "cancelled" else code
            if text := describe(event):
                show(text)
            if interactive and event.get("event") == "connected":
                saved = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin)
                loop.add_reader(sys.stdin, listen)
                show(KEYS)
            elif request["do"] == "connect" and event.get("event") == "connected":
                show("Press Ctrl+C to disconnect.")
        return None if stopped else "no_reply"
    finally:
        if saved:
            loop.remove_reader(sys.stdin)
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
        writer.close()


def logs(lines: int, follow: bool, bluetooth: bool) -> int:
    args = ["journalctl", "--no-pager", "--output=short", f"--lines={lines}"]
    if follow:
        args.append("--follow")
    args.append("_SYSTEMD_USER_UNIT=bluadio.service")
    if bluetooth:
        args += ["+", "_SYSTEMD_UNIT=bluetooth.service"]
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, text=True, errors="replace", env=environment()
    ) as process:
        assert process.stdout
        try:
            for line in process.stdout:
                print(hide(line.rstrip("\n")), flush=True)
        except KeyboardInterrupt:
            process.terminate()
            return 0
    return process.returncode


def debug(socket: Path, doctor: Callable[[], None], lines: int) -> int:
    """One report that can be shared: no names, whole addresses or codes."""
    print("== Host")
    for name, ok in diagnostics().items():
        print(name, "ok" if ok else "MISSING", sep="  ")
    failed = 0
    for title, request in (
        ("Service", None),
        ("Paired speakers", {"do": "speakers"}),
        ("Recent requests", {"do": "history"}),
    ):
        print("==", title)
        try:
            if request:
                show = report if request["do"] == "speakers" else print
                if code := asyncio.run(converse(socket, request, show)):
                    print(code)
                    failed = 1
            else:
                doctor()
        except (OSError, RuntimeError) as exc:
            print("Not available:", type(exc).__name__)
            failed = 1
    print("== Log")
    return logs(lines, False, False) or failed


def report(text: str) -> None:
    print(text.split("  ")[0], "connected" if "  connected" in text else "")
