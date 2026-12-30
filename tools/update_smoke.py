"""Update, roll back and lose power with real bundles in a private user systemd.

Pass a work folder. Bundles are built there once with throwaway test keys. The
normal user manager only hosts the private ones, and no real unit is touched.
"""

import contextlib
import functools
import hashlib
import http.client
import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from bluadio.host import Host
from bluadio.install import Installer
from bluadio.release import libc

PORT = 18787
BROKEN = b"""#!/bin/sh
[ "$1" = --version ] && { echo 3.0.0; exit; }
exit 1
"""


def run(*args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, **kwargs).stdout


class Bare(Host):
    """No Bluetooth or audio session is required here."""

    def check(self):
        pass

    def linger(self):
        return True


def install(source):
    app = Installer(Path.home(), Bare())
    app.content = app.content.replace(b"--host 0.0.0.0", b"--port 0")
    app.install(Path(source))


def build(work, version, trust):
    out = work / version
    if (out / "dist/bluadio").exists():
        return
    meta = out / "meta" / f"bluadio-{version}.dist-info"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: bluadio\nVersion: {version}\n"
    )
    env = dict(
        os.environ,
        BLUADIO_OUT=str(out),
        BLUADIO_TRUST=str(trust),
        PYTHONPATH=str(meta.parent),
        PYINSTALLER_CONFIG_DIR=str(out / "cache"),
    )
    run("sh", "tools/build-linux.sh", env=env)


class Feed:
    def __init__(self, work):
        self.folder = work / "feed"
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir()
        self.key = work / "test.key"
        handler = functools.partial(Quiet, directory=str(self.folder))
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def offer(self, program, version, tamper=False):
        archive = self.folder / f"bluadio-{version}.tar.gz"
        with tarfile.open(archive, "w:gz", compresslevel=1) as tar:
            tar.add(program, "bluadio")
        body = json.dumps(
            {
                "format": 1,
                "version": version,
                "supported_api_majors": [1],
                "release_url": "https://example.org/" + version,
                "assets": [
                    {
                        "name": archive.name,
                        "os": "linux",
                        "arch": {"aarch64": "arm64"}.get(
                            os.uname().machine, os.uname().machine
                        ),
                        "glibc": ".".join(map(str, libc())),
                        "size": archive.stat().st_size,
                        "unpacked": program.stat().st_size,
                        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    }
                ],
            }
        ).encode()
        if tamper:
            with archive.open("r+b") as file:
                file.seek(-20, 2)
                file.write(b"tampered")
        (self.folder / "release.json").write_bytes(body)
        (self.folder / "release.json.sig").write_bytes(
            run("openssl", "dgst", "-sha256", "-sign", self.key, input=body)
        )


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Lab:
    def __init__(self, source):
        self.root = Path(tempfile.mkdtemp(dir=os.environ["XDG_RUNTIME_DIR"]))
        self.home = self.root / "home"
        self.home.mkdir()
        self.unit = "bluadio-lab-" + uuid4().hex[:8]
        self.env = {
            "HOME": str(self.home),
            "XDG_RUNTIME_DIR": str(self.root / "run"),
            "PATH": os.environ["PATH"],
            "PYTHONPATH": "src",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.boot()
        run(sys.executable, __file__, "--install", source, env=self.env)
        self.app = Installer(self.home, Host())

    def boot(self):
        self.remove(self.root / "run")
        (self.root / "run").mkdir(mode=0o700)
        run(
            *("systemd-run", "--user", "--quiet", "--collect", "--unit", self.unit),
            *("-p", "Delegate=yes", "-p", "RuntimeMaxSec=400"),
            *("--setenv=HOME=" + str(self.home),),
            *("--setenv=XDG_RUNTIME_DIR=" + str(self.root / "run"),),
            *("/usr/lib/systemd/systemd", "--user"),
        )
        self.wait(lambda: (self.root / "run/systemd/private").exists(), 10)

    def power_cut(self):
        run("systemctl", "--user", "kill", "--signal=KILL", self.unit)
        self.wait(
            lambda: (
                subprocess.run(
                    ["systemctl", "--user", "is-active", "--quiet", self.unit]
                ).returncode
            ),
            10,
        )
        subprocess.run(
            ["systemctl", "--user", "reset-failed", self.unit], capture_output=True
        )

    def close(self):
        subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True)
        self.remove(self.root)

    @staticmethod
    def remove(folder):
        # systemd keeps some of its runtime files unreadable.
        if folder.exists():
            run("find", folder, "-type", "d", "-exec", "chmod", "u+rwx", "{}", ";")
            shutil.rmtree(folder)

    @staticmethod
    def wait(ready, seconds):
        deadline = time.monotonic() + seconds
        while not ready():
            assert time.monotonic() < deadline, "timed out"
            time.sleep(0.02)

    def cli(self, *args, code=0):
        result = subprocess.run(
            [self.app.link, *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=150,
        )
        assert result.returncode == code, (args, result.stdout, result.stderr)
        assert "Traceback" not in result.stderr, result.stderr
        return result.stdout

    def journal(self):
        try:
            return json.loads(self.app.journal.read_text())
        except FileNotFoundError:
            return {}

    def version(self):
        return json.loads(self.cli("status"))["version"]

    def call(self, method, path, body=None, token=""):
        context = ssl.create_default_context(cafile=self.app.state / "server.pem")
        context.check_hostname = False
        port = json.loads(self.cli("status"))["address"][0][1]
        connection = http.client.HTTPSConnection("127.0.0.1", port, context=context)
        try:
            connection.request(
                method,
                "/v1/" + path,
                json.dumps(body) if body else None,
                {"Authorization": "Bearer " + token},
            )
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            connection.close()

    def enroll(self):
        code = json.loads(self.cli("enroll", "--allow-update"))["code"]
        status, reply = self.call(
            "POST",
            "enroll",
            {
                "code": code,
                "controller_id": str(uuid4()),
                "device_key_secret": "A" * 43 + "=",
                "media_origins": [],
            },
        )
        assert status == 200 and "update" in reply["scopes"]
        return reply


@contextlib.contextmanager
def failing_fast(labs):
    """Report and clean up before the pool waits for commands still running."""
    try:
        yield
    except BaseException:
        traceback.print_exc()
        for lab in labs():
            print(lab.journal(), file=sys.stderr)
            lab.close()
        os._exit(1)


def main():
    if sys.argv[1] == "--install":
        install(sys.argv[2])
        return
    work = Path(sys.argv[1]).resolve()
    work.mkdir(exist_ok=True)
    key = work / "test.key"
    if not key.exists():
        run(
            "openssl",
            "ecparam",
            "-name",
            "prime256v1",
            "-genkey",
            "-noout",
            "-out",
            key,
        )
    trust = work / "trust.json"
    public = run("openssl", "ec", "-in", key, "-pubout", text=True)
    trust.write_text(json.dumps({"feed": f"http://127.0.0.1:{PORT}", "keys": [public]}))
    with ThreadPoolExecutor() as pool:
        list(pool.map(lambda v: build(work, v, trust), ("1.0.0", "2.0.0")))
    if "--build" in sys.argv:
        return
    old = work / "1.0.0/dist/bluadio"
    new = work / "2.0.0/dist/bluadio"
    broken = work / "broken"
    broken.write_bytes(BROKEN)
    feed = Feed(work)
    labs = []
    try:
        with ThreadPoolExecutor() as pool, failing_fast(lambda: labs):
            labs = list(pool.map(lambda _: Lab(old), range(3)))
            main_lab, power, bad = labs
            owner = main_lab.enroll()
            token = owner["token"]

            feed.offer(new, "2.0.0", tamper=True)
            output = main_lab.cli("update", code=1)
            assert "checksum_mismatch" in output and main_lab.version() == "1.0.0"
            print("ok tampered download rejected", flush=True)

            feed.offer(new, "2.0.0")
            assert "Update available: 2.0.0" in main_lab.cli("update", "--check")
            cut = pool.submit(power.cli, "update", code=0)
            request = str(uuid4())
            body = {"version": "2.0.0", "request_id": request}
            assert main_lab.call("POST", "update", body, token)[0] == 202
            assert main_lab.call("GET", "state", token=token)[1]["maintenance"]

            power.wait(lambda: power.journal().get("phase") == "switching", 60)
            power.power_cut()
            assert power.app.helper_boot.is_symlink()
            power.boot()
            assert cut.exception() is None or isinstance(
                cut.exception(), AssertionError
            )
            power.wait(lambda: power.journal()["phase"] == "done", 100)
            assert power.journal()["status"] == "rolled_back"
            assert power.version() == "1.0.0" and not power.app.updating()
            print("ok power cut while switching restored 1.0.0", flush=True)

            # Both downloads are complete. The slowest case runs beside the rest.
            main_lab.wait(lambda: main_lab.journal()["status"] != "pending", 60)
            feed.offer(broken, "3.0.0")
            failing = pool.submit(bad.cli, "update", code=1)

            main_lab.wait(lambda: main_lab.journal()["phase"] == "done", 60)
            assert main_lab.journal()["status"] == "succeeded", main_lab.journal()
            status, state = main_lab.call("GET", "state", token=token)
            assert status == 200 and state["service_version"] == "2.0.0"
            assert state["bridge_id"] == owner["bridge_id"]
            main_lab.wait(
                lambda: (
                    not main_lab.call("GET", "state", token=token)[1]["maintenance"]
                ),
                10,
            )
            assert (
                main_lab.call("GET", "requests/" + request, token=token)[1]["status"]
                == "succeeded"
            )
            assert main_lab.call("POST", "update", body, token)[0] == 202
            assert main_lab.version() == "2.0.0"
            print("ok remote update kept identity and registration", flush=True)

            assert "rolled_back" in main_lab.cli("rollback")
            status, state = main_lab.call("GET", "state", token=token)
            assert status == 200 and state["service_version"] == "1.0.0"
            assert "rollback_unavailable" in main_lab.cli("rollback", code=1)
            print("ok local rollback", flush=True)

            output = failing.result()
            assert "health_check_failed" in output, output
            assert bad.version() == "1.0.0" and not bad.app.updating()
            print("ok failing version undone", flush=True)

            for lab in labs:
                lab.cli("uninstall")
                assert not lab.app.root.exists() and not lab.app.state.exists()
                assert not lab.app.helper.exists() and not lab.app.unit.exists()
            print("ok nothing left after uninstall", flush=True)
    finally:
        for lab in labs:
            lab.close()
    print("Real bundle update, rollback and recovery passed")


if __name__ == "__main__":
    main()
