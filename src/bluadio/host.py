"""Read-only Linux host checks and explicit, per-user service operations."""

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

UNIT = "bluadio.service"


def command(*args: str) -> str:
    result = subprocess.run(
        args, timeout=30, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def diagnostics() -> dict[str, bool]:
    def check(*args: str) -> bool:
        try:
            command(*args)
            return True
        except (OSError, subprocess.SubprocessError):
            return False

    return {
        "regular_user": os.getuid() != 0,
        "linux": platform.system() == "Linux"
        and platform.machine() in ("aarch64", "x86_64"),
        "openssl": bool(shutil.which("openssl")),
        "user_systemd": check("systemctl", "--user", "show-environment"),
        "bluez": check("systemctl", "is-active", "--quiet", "bluetooth.service"),
        "pipewire": check("pw-cli", "info", "0"),
        "wireplumber": check(
            "systemctl", "--user", "is-active", "--quiet", "wireplumber.service"
        ),
        "bluetooth_audio": check("dpkg-query", "-L", "libspa-0.2-bluetooth"),
        "mpv": bool(shutil.which("mpv")),
    }


class Host:
    def check(self) -> None:
        missing = [name for name, ok in diagnostics().items() if not ok]
        if missing:
            raise RuntimeError(
                "Preflight failed. Sign in as the audio user and install or start missing components: "
                + ", ".join(missing)
                + ". Then rerun install."
            )
        if (
            command("systemctl", "--user", "show", UNIT, "-p", "LoadState", "--value")
            != "not-found"
        ):
            raise RuntimeError(
                "Existing bluadio.service detected. Inspect it before installing."
            )
        with socket.socket() as sock:
            sock.bind(("0.0.0.0", 8787))

    def linger(self) -> bool:
        value = command(
            "loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"
        )
        if value not in ("yes", "no"):
            raise RuntimeError("Check loginctl show-user and retry install.")
        return value == "yes"

    def consent(self, approved: bool) -> None:
        if approved:
            return
        if not sys.stdin.isatty() or input(
            "Enable boot without login for ALL this user's services? [y/N] "
        ).strip().lower() not in ("y", "yes"):
            raise RuntimeError(
                "No changes made. Rerun install and approve shared user startup for unattended boot."
            )

    def enable_linger(self) -> None:
        command("loginctl", "enable-linger", str(os.getuid()))
        if not self.linger():
            raise RuntimeError(
                "Boot without login is unavailable. Check loginctl policy and retry."
            )

    def reload(self) -> None:
        command("systemctl", "--user", "daemon-reload")

    def bound(self, unit: Path) -> bool:
        output = command(
            "systemctl",
            "--user",
            "show",
            UNIT,
            "-p",
            "FragmentPath,LoadState,ActiveState,DropInPaths",
        )
        props = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        if (
            props.get("LoadState") == "not-found"
            and props.get("ActiveState") == "inactive"
            and not props.get("FragmentPath")
        ):
            return False
        if props.get("FragmentPath") != str(unit) or props.get("DropInPaths"):
            raise RuntimeError(
                "Unexpected systemd unit or override. Check systemctl --user cat bluadio.service before retrying."
            )
        return True

    def start(self) -> None:
        command("systemctl", "--user", "start", UNIT)

    def stop(self) -> None:
        command("systemctl", "--user", "stop", UNIT)
        if command(
            "systemctl", "--user", "show", UNIT, "-p", "ActiveState", "--value"
        ) not in ("inactive", "failed"):
            raise RuntimeError(
                "Service is still running. Check systemctl --user status bluadio.service."
            )

    def ready(self, exe: Path, state: Path) -> bool:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                data = json.loads(command(str(exe), "--data-dir", str(state), "doctor"))
                if data["sqlite"] and data["tls"]:
                    return bool(data["registered"])
            except (subprocess.CalledProcessError, OSError):
                pass
            time.sleep(0.5)
        raise RuntimeError(
            "Startup failed. Check journalctl --user -u bluadio.service and rerun install."
        )
