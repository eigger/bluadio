"""Install into a disposable home with a real bundle and transient user unit."""

import json
import os
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from bluadio.host import Host, command
from bluadio.install import Installer


class Sandbox(Host):
    def __init__(self, home: Path):
        self.name = "bluadio-smoke-" + uuid4().hex
        self.home = home
        self.running = False

    def check(self) -> None:
        pass

    def linger(self) -> bool:
        return True

    def reload(self) -> None:
        pass

    def bound(self, unit: Path) -> bool:
        return self.running or unit.is_file()

    def start(self) -> None:
        if self.running:
            return
        app = Installer(self.home, self)
        command("systemd-analyze", "--user", "verify", str(app.unit))
        command(
            "systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--unit=" + self.name,
            "-p",
            "RuntimeMaxSec=90",
            "-p",
            "NoNewPrivileges=yes",
            "-p",
            "PrivateTmp=yes",
            "-p",
            "UMask=0077",
            str(app.exe),
            "serve",
            "--data-dir",
            str(app.state),
            "--port",
            "0",
        )
        self.running = True

    def stop(self) -> None:
        if self.running:
            command("systemctl", "--user", "stop", self.name)
            self.running = False


def main():
    source = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["XDG_RUNTIME_DIR"]) as tmp:
        home = Path(tmp)
        host = Sandbox(home)
        app = Installer(home, host)
        try:
            app.install(source)
            assert app.boot.resolve() == app.unit

            def info():
                return json.loads(
                    command(str(app.link), "--data-dir", str(app.state), "enroll")
                )

            initial = info()
            host.stop()
            app.install(source)
            assert info()["fingerprint"] == initial["fingerprint"]
            app.uninstall(keep=True)
            assert not (app.state / "server.pem").exists()
            app.install(source)
            assert info()["fingerprint"] != initial["fingerprint"]
            app.uninstall()
            app.uninstall()
            assert not app.root.exists() and not app.state.exists()
        finally:
            host.stop()
    print("Transient unit and isolated installation passed")


if __name__ == "__main__":
    main()
