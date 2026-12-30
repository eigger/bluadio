"""Read-only Linux host checks and explicit, per-user service operations."""

import http.client
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

UNIT = "bluadio.service"
UPDATE_UNIT = "bluadio-update.service"


def environment() -> dict[str, str]:
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        env["LD_LIBRARY_PATH"] = env.get("LD_LIBRARY_PATH_ORIG", "")
    return env


def command(*args: str) -> str:
    result = subprocess.run(
        args, timeout=30, capture_output=True, text=True, check=True, env=environment()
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
        "pipewire": check("pw-cli", "info", "0") and bool(shutil.which("pw-dump")),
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
                "Bluadio was not installed. Rerun install and approve shared user startup for unattended boot."
            )

    def repair(self, folders: list[Path]) -> bool:
        if not sys.stdin.isatty():
            return False
        print("Other accounts can change these folders:", *folders, sep="\n  ")
        answer = input("Allow only this account to change them? [y/N] ")
        return answer.strip().lower() in ("y", "yes")

    def enable_linger(self) -> None:
        """Works without sudo when polkit is present. Minimal systems lack it."""
        try:
            command("loginctl", "--no-ask-password", "enable-linger", str(os.getuid()))
            enabled = self.linger()
        except (OSError, subprocess.SubprocessError):
            enabled = False
        if not enabled:
            raise RuntimeError(
                "This account may not enable startup without login. "
                f"Run sudo loginctl enable-linger {os.getuid()} once, then install again."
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

    def launch(self) -> None:
        """Start the switch without waiting. It will stop this service."""
        subprocess.run(
            ["systemctl", "--user", "reset-failed", UPDATE_UNIT],
            timeout=30,
            capture_output=True,
            env=environment(),
        )
        command("systemctl", "--user", "start", "--no-block", UPDATE_UNIT)

    def report(self, state: Path) -> dict:
        """Ask the running service directly, then check its HTTPS endpoint."""
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(8)
            sock.connect(str(state / "control.sock"))
            sock.sendall(b"health\n")
            with sock.makefile() as reply:
                data = json.loads(reply.readline(65536))
        data["probe"] = self.probe(state, data["address"][0][1])
        return data

    def probe(self, state: Path, port: int) -> bool:
        # No credentials are sent. Verify both the private certificate and API challenge.
        end = "-----END CERTIFICATE-----"
        cert = (state / "server.pem").read_text().split(end)[0] + end
        ctx = ssl.create_default_context(cadata=cert)
        ctx.check_hostname = False
        conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=2)
        try:
            conn.connect()
            expected = ssl.PEM_cert_to_DER_cert(cert)
            if (
                not isinstance(conn.sock, ssl.SSLSocket)
                or conn.sock.getpeercert(binary_form=True) != expected
            ):
                return False
            conn.request("GET", "/v1/state")
            reply = conn.getresponse()
            return (
                reply.status == 401
                and json.loads(reply.read(4096)).get("error_code") == "unauthorized"
            )
        finally:
            conn.close()

    def ready(self, exe: Path, state: Path) -> bool:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                data = json.loads(command(str(exe), "--data-dir", str(state), "doctor"))
                if (
                    data["sqlite"]
                    and data["tls"]
                    and self.probe(state, data["address"][0][1])
                ):
                    return bool(data["registered"])
            except (subprocess.CalledProcessError, OSError):
                pass
            time.sleep(0.5)
        raise RuntimeError(
            "Startup failed. Check journalctl --user -u bluadio.service and rerun install."
        )
