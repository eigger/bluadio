"""Run the published one-line installer against a local HTTPS release."""

import hashlib
import http.server
import importlib.util
import json
import os
import platform
import shutil
import ssl
import subprocess
import tarfile
import threading
from functools import partial
from pathlib import Path

import pytest

from bluadio import release

TOOLS = Path(__file__).parent.parent / "tools"
spec = importlib.util.spec_from_file_location("installer", TOOLS / "installer.py")
assert spec and spec.loader
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

ARCH = {"aarch64": "arm64", "x86_64": "x86_64"}.get(platform.machine(), "")
OTHER = "x86_64" if ARCH == "arm64" else "arm64"
PROGRAM = """#!/bin/sh
[ "$1" = --version ] && { echo 1.2.3; exit; }
if [ -t 0 ]; then read -r answer; else answer=none; fi
echo "$0 $* answer=$answer" >>"$HOME/calls"
"""


def openssl(*args, **kwargs):
    return subprocess.run(
        ["openssl", *args], check=True, capture_output=True, **kwargs
    ).stdout


def key(path):
    openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", path)
    return openssl("pkey", "-in", path, "-pubout", text=True)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        self.server.seen.append(self.path)


class Site:
    def __init__(self, tmp, port):
        self.files = tmp / "files"
        self.home = tmp / "home"
        self.temp = tmp / "temp"
        self.bin = tmp / "bin"
        for folder in (self.files, self.home, self.temp, self.bin):
            folder.mkdir()
        self.private = tmp / "release.key"
        self.trust = {"feed": f"https://localhost:{port}", "keys": [key(self.private)]}
        self.env = {
            "HOME": str(self.home),
            "TMPDIR": str(self.temp),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "CURL_CA_BUNDLE": str(tmp / "tls.pem"),
        }
        self.tool("dpkg-query", "echo 'install ok installed'")
        self.publish()

    def tool(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def publish(self, manifest=None, **changes):
        source = self.files / "bluadio"
        source.write_text(PROGRAM)
        source.chmod(0o755)
        archive = self.files / f"bluadio-1.2.3-linux-{ARCH}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(source, "bluadio")
        self.archive = archive
        asset = {
            "name": archive.name,
            "os": "linux",
            "arch": ARCH,
            "glibc": "2.17",
            "size": archive.stat().st_size,
            "unpacked": source.stat().st_size,
            "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        } | changes
        other = asset | {"arch": "riscv64", "name": "other.tar.gz", "sha256": "0" * 64}
        self.manifest = {
            "format": 1,
            "version": "1.2.3",
            "supported_api_majors": [1],
            "release_url": "https://example.invalid/1.2.3",
            "assets": [other, asset],
        } | (manifest or {})
        self.sign(json.dumps(self.manifest).encode())

    def sign(self, body):
        (self.files / "release.json").write_bytes(body)
        (self.files / "release.json.sig").write_bytes(
            openssl("dgst", "-sha256", "-sign", self.private, input=body)
        )

    def render(self):
        line = "radios=/sys/class/rfkill\n"
        script = installer.render(self.trust)
        assert script.count(line) == 1
        return script.replace(line, f"radios='{self.home.parent}/radios'\n")

    def run(self, *args, script=None, **env):
        """Pipe the script to sh in a session without a terminal, as cron would."""
        return subprocess.run(
            ["sh", "-s", "--", *args],
            input=script or self.render(),
            env=self.env | env,
            text=True,
            capture_output=True,
            start_new_session=True,
            timeout=30,
        )

    def terminal(self, answers):
        """Pipe the script to sh as a person at a terminal would."""
        script = self.home.parent / "install.sh"
        script.write_text(self.render())
        outer, inner = os.openpty()
        with subprocess.Popen(
            ["setsid", "--ctty", "--wait", "sh", "-c", f"cat '{script}' | sh"],
            env=self.env,
            stdin=inner,
            stdout=inner,
            stderr=inner,
        ) as process:
            os.write(outer, answers.encode())
            code = process.wait(30)
        os.close(inner)
        text = b""
        try:
            while part := os.read(outer, 65536):
                text += part
        except OSError:  # Linux reports the closed terminal this way.
            pass
        os.close(outer)
        return code, text.decode().replace("\r\n", "\n")

    def radio(self, kind="bluetooth", soft=1, hard=0):
        """Add a radio switch and return its software block."""
        folder = self.home.parent / f"radios/rfkill{kind}"
        folder.mkdir(parents=True)
        for name, value in {"type": kind, "soft": soft, "hard": hard}.items():
            (folder / name).write_text(f"{value}\n")
        return folder / "soft"

    def packages(self, *missing, works=True):
        """Until sudo apt-get install runs, these packages are absent."""
        names = "|".join(missing)
        self.tool(
            "dpkg-query",
            f'case "$4" in {names}) [ -e "$HOME/apt" ] || exit 1;; esac\n'
            "echo 'install ok installed'",
        )
        done = 'case "$*" in *" install "*) touch "$HOME/apt";; esac'
        self.tool("sudo", f'echo "$*" >>"$HOME/sudo"\n{done if works else "exit 100"}')

    def sudo(self):
        path = self.home / "sudo"
        return path.read_text().splitlines() if path.exists() else []

    def calls(self):
        path = self.home / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def untouched(self):
        assert self.calls() == [] and list(self.temp.iterdir()) == []
        assert not (self.home / ".local").exists()
        return True


@pytest.fixture(scope="module")
def tls(tmp_path_factory):
    path = tmp_path_factory.mktemp("tls") / "tls.pem"
    subject = ["-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"]
    curve = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"]
    openssl("req", "-x509", *curve, "-nodes", "-keyout", path, "-out", path, *subject)
    made = path.read_text()
    if "CERTIFICATE" not in made or "PRIVATE KEY" not in made:
        private = path.with_name("tls.key")
        openssl(
            *["req", "-x509", *curve, "-nodes", "-keyout", private, "-out", path],
            *subject,
        )
        path.write_text(path.read_text() + private.read_text())
    return path


@pytest.fixture
def site(tmp_path, tls):
    (tmp_path / "tls.pem").write_bytes(tls.read_bytes())
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(Quiet, directory=str(tmp_path / "files"))
    )
    server.seen = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tls)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    result = Site(tmp_path, server.server_address[1])
    result.seen = server.seen
    yield result
    server.shutdown()
    server.server_close()


def test_install_runs_the_verified_program(site):
    result = site.run()
    assert result.returncode == 0, result.stderr
    (call,) = site.calls()
    assert call.endswith("/bluadio install answer=none")
    assert call.startswith(str(site.temp)) and list(site.temp.iterdir()) == []
    assert site.run("install", "--enable-linger").returncode == 0
    assert site.calls()[1].endswith("install --enable-linger answer=none")


def test_questions_reach_the_terminal_although_the_script_is_piped(site):
    assert site.terminal("yes\n")[0] == 0
    assert site.calls()[0].endswith("install answer=yes")


def test_signature_is_checked_before_anything_else_is_downloaded(site):
    body = (site.files / "release.json").read_bytes()
    (site.files / "release.json").write_bytes(body.replace(b"1.2.3", b"1.2.4"))
    result = site.run()
    assert result.returncode == 1 and "signature is not valid" in result.stderr
    assert site.seen and not any("tar.gz" in line for line in site.seen)
    assert site.untouched()


def test_another_key_is_refused_and_an_added_key_is_accepted(site, tmp_path):
    old = site.trust["keys"]
    site.trust["keys"] = [key(tmp_path / "another.key")]
    assert "signature is not valid" in site.run().stderr
    assert site.untouched()
    site.trust["keys"] += old
    assert site.run().returncode == 0 and len(site.calls()) == 1


def test_changed_archive_is_refused(site):
    data = bytearray(site.archive.read_bytes())
    data[len(data) // 2] ^= 1
    site.archive.write_bytes(data)
    result = site.run()
    assert result.returncode == 1 and "does not match" in result.stderr
    assert site.untouched()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"arch": "mips"}, "no build for"),
        ({"os": "plan9"}, "no build for"),
        ({"glibc": "9.1"}, "needs glibc 9.1"),
        ({"glibc": "2.999"}, "needs glibc 2.999"),
        ({"glibc": "new"}, "too old"),
        ({"name": "../../evil"}, "damaged"),
        ({"name": "-o"}, "damaged"),
        ({"sha256": "abc"}, "damaged"),
        ({"size": 0}, "damaged"),
        ({"unpacked": 1}, "Could not unpack"),
        ({"size": 10}, "No files changed"),
    ],
)
def test_unsuitable_release_changes_nothing(site, changes, message):
    site.publish(**changes)
    result = site.run()
    assert result.returncode == 1 and message in result.stderr, result.stderr
    assert site.untouched()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"format": 2}, "Unknown release format"),
        ({"version": "1.2.3.dev4"}, "stable version"),
        ({"version": "1.2.3b1"}, "stable version"),
        ({"version": "zzz"}, "stable version"),
    ],
)
def test_manifest_refused_by_the_updater_is_refused_here(site, change, message):
    site.publish(change)
    with pytest.raises(release.Fault):
        release.parse((site.files / "release.json").read_bytes())
    assert message in site.run().stderr
    assert site.untouched()


def test_first_build_that_fits_is_chosen_like_the_updater(site):
    newer, fits = (dict(a) for a in site.manifest["assets"])
    newer |= {"arch": ARCH, "glibc": "2.999"}
    site.manifest["assets"] = [newer, fits]
    body = json.dumps(site.manifest).encode()
    site.sign(body)
    offer = release.parse(body)
    assert offer.asset and offer.asset["name"] == fits["name"]
    assert site.run().returncode == 0 and len(site.calls()) == 1


def pinned(site, version="1.2.3b1", place="only", **changes):
    archive = site.files / f"bluadio-{version}-linux-{ARCH}.tar.gz"
    archive.write_bytes(site.archive.read_bytes())
    asset = {
        "arch": ARCH,
        "size": archive.stat().st_size,
        "unpacked": (site.files / "bluadio").stat().st_size,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    } | changes
    other = asset | {"arch": OTHER, "sha256": "0" * 64}
    assets = {"first": [asset, other], "last": [other, asset], "only": [asset]}[place]
    return archive, installer.beta(version, assets, site.trust["feed"] + "/")


@pytest.mark.parametrize("place", ["first", "last", "only"])
def test_unsigned_beta_accepts_only_its_own_file(site, place):
    archive, script = pinned(site, place=place)
    for args in ((), ("install", "--enable-linger")):
        result = site.run(*args, script=script)
        assert result.returncode == 0 and "beta is unsigned" in result.stdout
    assert len(site.calls()) == 2 and set(site.seen) == {f"/{archive.name}"}
    (site.home / "calls").unlink()
    archive.write_bytes(archive.read_bytes()[:-1] + b"x")
    assert "does not match" in site.run(script=script).stderr
    assert site.untouched()


def test_edited_script_cannot_skip_the_signature_of_a_stable_version(site):
    _, script = pinned(site)
    result = site.run(script=script.replace("PIN='1.2.3b1", "PIN='1.2.3"))
    assert "Only a beta" in result.stderr
    assert site.seen == [] and site.untouched()


def test_unsigned_beta_for_another_processor(site):
    _, script = pinned(site, arch=OTHER)
    assert f"no build for {ARCH}" in site.run(script=script).stderr
    assert site.seen == [] and site.untouched()


def test_only_a_beta_may_go_without_a_signature(site):
    for version in ("1.2.3", "1.2.3.dev1", "1.2.3b1'; touch x; '"):
        with pytest.raises(ValueError):
            installer.beta(
                version, [{"arch": ARCH, "size": 1, "unpacked": 1, "sha256": "0" * 64}]
            )


def test_documents_use_the_address_that_never_changes():
    root = TOOLS.parent
    address = "https://raw.githubusercontent.com/eigger/bluadio/main/install.sh"
    for name in ("README.md", "README.ko.md", "INSTALL.ko.md"):
        text = (root / name).read_text()
        assert text.count(f"curl -fsSL {address} | sh") == 2
        assert installer.RELEASES not in text


@pytest.mark.parametrize("sign", ["HUP", "INT", "PIPE", "TERM"])
def test_signals_remove_the_temporary_folder(site, sign):
    site.tool("curl", f"kill -{sign} $PPID; sleep 0.2; exit 1")
    assert site.run().returncode != 0
    assert site.untouched()


def test_full_disk_is_not_blamed_on_the_network(site):
    site.tool("curl", "exit 23")
    assert "Free some space" in site.run().stderr
    assert site.untouched()


def test_reader_agrees_with_the_updater(site):
    """Indented manifests are valid JSON too, and both readers must cope."""
    body = json.dumps(site.manifest, indent=2).encode()
    site.sign(body)
    offer = release.parse(body)
    assert offer.asset and offer.asset["name"] == site.archive.name
    assert site.run().returncode == 0 and len(site.calls()) == 1


def test_unreachable_release_changes_nothing(site):
    (site.files / "release.json.sig").unlink()
    result = site.run()
    assert "Could not download release.json.sig" in result.stderr
    assert site.untouched()


def test_untrusted_server_is_refused(site):
    assert "Could not download" in site.run(CURL_CA_BUNDLE="/dev/null").stderr
    assert site.untouched()


def test_missing_packages_are_named_without_installing_them(site):
    site.tool(
        "dpkg-query",
        'case "$4" in mpv) exit 1;; bluez) echo "deinstall ok config-files";;'
        ' *) echo "install ok installed";; esac',
    )
    site.tool("apt", 'echo apt >>"$HOME/calls"')
    site.tool("sudo", 'echo sudo >>"$HOME/calls"')
    result = site.run()
    assert result.returncode == 1
    assert not any("tar.gz" in line for line in site.seen)
    assert "  sudo apt install bluez mpv\n" in result.stderr
    assert site.untouched()


def test_missing_packages_are_installed_after_consent(site):
    site.packages("mpv")
    code, text = site.terminal("y\nyes\n")
    assert code == 0, text
    assert "system packages: mpv\n" in text
    assert site.sudo() == [
        "apt-get update",
        "apt-get install -y --no-remove --no-install-recommends mpv",
    ]
    assert site.calls()[0].endswith("install answer=yes")


@pytest.mark.parametrize("answer", ["n\n", "\n", "yep\n"])
def test_packages_are_not_installed_without_consent(site, answer):
    site.packages("mpv", "bluez")
    code, text = site.terminal(answer)
    assert code == 1 and "sudo apt install bluez mpv" in text
    assert site.sudo() == [] and site.untouched()


def test_failed_package_installation_stops(site):
    site.packages("mpv", works=False)
    code, text = site.terminal("y\n")
    assert code == 1 and "still missing: mpv" in text
    assert len(site.sudo()) == 2 and site.untouched()


@pytest.mark.parametrize("name", ["bluez", "pipewire-bin", "libspa-0.2-bluetooth"])
def test_new_audio_services_need_another_sign_in(site, name):
    site.packages("mpv", name)
    code, text = site.terminal("y\n")
    assert code == 1 and "sign in again" in text
    assert site.untouched()


def test_only_openssl_is_offered_before_the_release_is_checked(site):
    """Hide the real openssl, then let the pretend apt put it back."""
    tools = site.home.parent / "tools"
    tools.mkdir()
    for folder in ("/usr/bin", "/bin"):
        for path in Path(folder).iterdir():
            link = tools / path.name
            if path.name != "openssl" and not link.is_symlink():
                link.symlink_to(path)
    site.env["PATH"] = f"{site.bin}:{tools}"
    site.publish(glibc="2.999")
    site.packages("openssl", "mpv")
    real = shutil.which("openssl")
    with (site.bin / "sudo").open("a") as file:
        file.write(f'ln -sf {real} "{site.bin}/openssl"\n')
    code, text = site.terminal("y\n")
    assert code == 1 and "needs glibc 2.999. System packages were installed" in text
    assert site.sudo()[-1].endswith("--no-install-recommends openssl")

    (site.home / "sudo").unlink()
    (site.bin / "openssl").unlink()
    (site.home / "apt").unlink()
    site.tool("uname", '[ "$1" = -m ] && echo armv7l || echo Linux')
    code, text = site.terminal("y\n")
    assert code == 1 and "armv7l" in text and site.sudo() == []


def test_later_failure_does_not_hide_installed_packages(site):
    site.packages("mpv")
    site.archive.write_bytes(b"x" * site.archive.stat().st_size)
    code, text = site.terminal("y\n")
    assert code == 1 and "does not match" in text
    assert "System packages were installed and stay" in text
    assert "No files changed" not in text and site.calls() == []


def test_packages_are_not_offered_for_a_release_that_cannot_run(site):
    site.publish(glibc="2.999")
    site.packages("mpv")
    code, text = site.terminal("y\n")
    assert code == 1 and "needs glibc 2.999" in text
    assert "Install them" not in text and site.sudo() == [] and site.untouched()


def test_root_and_other_systems_are_refused(site):
    site.tool("id", "echo 0")
    assert "without sudo" in site.run().stderr
    assert "without sudo" in site.run("uninstall").stderr
    (site.bin / "id").unlink()
    site.tool("uname", "echo Darwin")
    assert "Linux host" in site.run().stderr
    site.tool("uname", '[ "$1" = -m ] && echo armv7l || echo Linux')
    assert "(armv7l) is not supported" in site.run().stderr
    assert site.seen == [] and site.untouched()


@pytest.mark.parametrize(
    "args", [("remove",), ("install", "--keep-data"), ("uninstall", "extra")]
)
def test_unknown_arguments_do_nothing(site, args):
    result = site.run(*args)
    assert result.returncode == 2 and "Usage" in result.stderr
    assert site.seen == [] and site.untouched()


def test_uninstall_uses_the_installed_program(site):
    root = site.home / ".local/share/bluadio"
    root.mkdir(parents=True)
    (root / "install.json").write_text("{}")
    (root / "bluadio").write_text(PROGRAM)
    (root / "bluadio").chmod(0o700)
    assert site.run("uninstall", "--keep-data").returncode == 0
    assert site.calls() == [f"{root}/bluadio uninstall --keep-data answer=none"]
    assert site.seen == []


def test_uninstall_without_a_program_borrows_a_verified_one(site):
    """After --keep-data, or a damaged install, only the record is left."""
    site.tool("dpkg-query", "exit 1")  # Removal must not require audio packages.
    root = site.home / ".local/share/bluadio"
    root.mkdir(parents=True)
    (root / "install.json").write_text("{}")
    assert site.run("uninstall").returncode == 0
    (call,) = site.calls()
    assert call.startswith(str(site.temp)) and "uninstall answer" in call
    assert list(site.temp.iterdir()) == []


def test_uninstall_when_nothing_is_installed(site):
    for _ in range(2):
        result = site.run("uninstall")
        assert result.returncode == 0 and "not installed" in result.stdout
    assert site.seen == [] and site.untouched()


def test_program_failure_is_reported(site):
    root = site.home / ".local/share/bluadio"
    root.mkdir(parents=True)
    (root / "install.json").write_text("{}")
    (root / "bluadio").write_text('#!/bin/sh\n[ "$1" = --version ] || exit 7\n')
    (root / "bluadio").chmod(0o700)
    assert site.run("uninstall").returncode == 7


def test_source_script_has_no_release(site):
    result = site.run(script=installer.SOURCE.read_text())
    assert result.returncode == 1 and "no public release yet" in result.stderr
    assert site.seen == [] and site.untouched()


def test_interrupted_download_of_the_script_runs_nothing(site):
    script = installer.render(site.trust)
    start = script.index("\nmain() {")
    for end in (
        *range(start, len(script) - 2, 97),
        *range(len(script) - 15, len(script) - 2),
    ):
        site.run("uninstall", script=script[:end])
        assert site.run(script=script[:end]).stdout == ""
    assert site.seen == [] and site.untouched()


@pytest.mark.parametrize(
    "change",
    [
        {"feed": "http://example.com"},
        {"feed": "https://example.com/'; touch x; '"},
        {"keys": []},
        {"keys": ["'; touch x; '"]},
    ],
)
def test_unsafe_trust_is_not_rendered(site, change):
    with pytest.raises(ValueError):
        installer.render(site.trust | change)


def test_a_bluetooth_block_is_lifted(site):
    wifi, soft = site.radio("wlan"), site.radio()
    site.tool("rfkill", "exit 1")
    site.tool("sudo", 'echo "$*" >>"$HOME/sudo"\n[ "$1" != -n ] || shift\nexec "$@"')
    result = site.run()
    assert result.returncode == 0, result.stderr
    assert "Turning it on" in result.stdout and "still off" not in result.stderr
    assert soft.read_text() == "0\n" and wifi.read_text() == "1\n"
    assert site.sudo() == [f"-n tee {soft}"]
    assert "Turning it on" not in site.run().stdout and len(site.sudo()) == 1


def test_a_bluetooth_block_needs_no_sudo_if_the_account_may_lift_it(site):
    soft = site.radio()
    site.tool("rfkill", f"[ \"$*\" = 'unblock bluetooth' ] && echo 0 >'{soft}'")
    site.tool("sudo", 'echo "$*" >>"$HOME/sudo"')
    assert site.run().returncode == 0
    assert soft.read_text() == "0\n" and site.sudo() == []


def test_a_remaining_bluetooth_block_does_not_stop_the_install(site):
    site.radio()
    site.tool("rfkill", "exit 1")
    site.tool("sudo", "exit 1")
    result = site.run()
    assert result.returncode == 0 and len(site.calls()) == 1
    assert "sudo rfkill unblock bluetooth" in result.stderr


def test_a_hardware_switch_and_removal_leave_bluetooth_alone(site):
    soft = site.radio(hard=1)
    site.tool("sudo", 'echo "$*" >>"$HOME/sudo"')
    result = site.run()
    assert result.returncode == 0 and "switch on this device" in result.stderr
    (soft.parent / "hard").write_text("0\n")
    site.run("uninstall")
    assert soft.read_text() == "1\n" and site.sudo() == []
