"""The owner's key script and the check that runs beside the signing key."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

TOOLS = Path(__file__).parent.parent / "tools"
GH = """#!/bin/sh
echo "$*" >>"$HOME/gh"
case "$*" in
    'api user --jq .id') [ ! -e "$HOME/signed-out" ] && echo 7 ;;
    *deployment-branch-policies' --jq '*) cat "$HOME/branches" 2>/dev/null || : ;;
    *'-f name=main') echo main >"$HOME/branches" ;;
    *'--input -') cat >"$HOME/environment"; echo release >"$HOME/names" ;;
    *'/environments --jq '*) [ -e "$HOME/offline" ] && exit 1; cat "$HOME/names" 2>/dev/null || : ;;
    'secret list '*) [ ! -e "$HOME/secret" ] || echo RELEASE_KEY ;;
    'secret set '*) cat >"$HOME/secret" ;;
esac
"""


MACHINES = {"arm64": 183, "x86_64": 62}


def elf(machine):
    return b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little") + b"code"


class Owner:
    def __init__(self, home):
        self.home, self.tools = home, home / "repo/tools"
        self.tools.mkdir(parents=True)
        for name in ("new-key.sh", "sign_release.py", "combine.py"):
            shutil.copy(TOOLS / name, self.tools)
        for name in ("installer.py", "install.sh"):
            shutil.copy(TOOLS / name, self.tools)
        (home / "bin").mkdir()
        (home / "bin/gh").write_text(GH)
        (home / "bin/gh").chmod(0o755)
        self.key = home / ".config/bluadio-release/signing.key"
        self.trust = self.tools / "trust.json"
        self.out = home / "out"

    def run(self, *args, **env):
        path = f"{self.home / 'bin'}:{os.environ['PATH']}"
        return subprocess.run(
            args,
            env={"HOME": str(self.home), "PATH": path} | env,
            cwd=self.home,
            text=True,
            capture_output=True,
            timeout=30,
        )

    def new_key(self):
        return self.run("sh", str(self.tools / "new-key.sh"))

    def tool(self, action, tag="v1.2.3", **env):
        script = str(self.tools / "sign_release.py")
        return self.run(sys.executable, script, action, str(self.out), tag, **env)

    def sums(self):
        lines = [
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in sorted(self.out.glob("*.tar.gz"))
        ]
        (self.out / "SHA256SUMS").write_text("".join(lines))

    def split(self):
        """The same release as the build jobs hand it over."""
        builds = self.home / "builds"
        shutil.rmtree(builds, ignore_errors=True)
        builds.mkdir()
        for asset in self.manifest["assets"]:
            shutil.copy(self.out / asset["name"], builds)
            build = {"version": self.manifest["version"], "apis": [1], "asset": asset}
            (builds / f"build-{asset['arch']}.json").write_text(json.dumps(build))
        shutil.rmtree(self.out)
        return builds

    def combine(self):
        script = str(self.tools / "combine.py")
        builds = str(self.home / "builds")
        return self.run(sys.executable, script, builds, str(self.out))

    def pack(self, version="1.2.3", programs=None):
        shutil.rmtree(self.out, ignore_errors=True)
        self.out.mkdir()
        assets = []
        for arch, glibc in (("arm64", "2.39"), ("x86_64", "2.41")):
            archive = self.out / f"bluadio-{version}-linux-{arch}.tar.gz"
            program = self.home / arch
            program.write_bytes((programs or {}).get(arch, elf(MACHINES[arch])))
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(program, "bluadio")
            asset = {
                "name": archive.name,
                "os": "linux",
                "arch": arch,
                "glibc": glibc,
                "size": archive.stat().st_size,
                "unpacked": program.stat().st_size,
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            }
            assets.append(asset)
        self.sums()
        site = "https://github.com/eigger/bluadio/releases/tag"
        self.manifest = {
            "format": 1,
            "version": version,
            "supported_api_majors": [1],
            "release_url": f"{site}/v{version}",
            "assets": assets,
        }
        (self.out / "release.json").write_text(json.dumps(self.manifest))
        code = f"import installer, json; t = json.load(open({str(self.trust)!r}))"
        code += f"; print(installer.stable(t, {version!r}), end='')"
        made = self.run(sys.executable, "-c", code, PYTHONPATH=str(self.tools))
        (self.out / "install.sh").write_text(made.stdout)


@pytest.fixture
def owner(tmp_path):
    return Owner(tmp_path)


def test_key_is_stored_once_and_never_shown(owner):
    first = owner.new_key()
    assert first.returncode == 0, first.stderr
    private = owner.key.read_text()
    assert owner.key.stat().st_mode & 0o777 == 0o600
    assert (owner.home / "secret").read_text() == private
    secret = private.splitlines()[1]
    assert secret not in first.stdout + first.stderr + (owner.home / "gh").read_text()
    assert "PRIVATE" not in owner.trust.read_text()
    trust = json.loads(owner.trust.read_text())
    assert trust["feed"].endswith("/releases/latest/download/")
    rules = json.loads((owner.home / "environment").read_text())
    assert rules["reviewers"] is None
    assert rules["deployment_branch_policy"]["custom_branch_policies"] is True
    assert (owner.home / "branches").read_text() == "main\n"

    before = owner.trust.read_bytes()
    assert owner.new_key().returncode == 0
    assert owner.key.read_text() == private and owner.trust.read_bytes() == before


def test_lost_or_different_key_is_not_replaced(owner):
    owner.new_key()
    owner.key.rename(owner.home / "backup")
    result = owner.new_key()
    assert result.returncode == 1 and "Restore the key" in result.stderr
    assert not owner.key.exists()

    stray = Owner(owner.home / "other")
    stray.new_key()
    shutil.copy(stray.key, owner.key)
    (owner.home / "secret").unlink()
    result = owner.new_key()
    assert result.returncode == 1 and "Restore the matching key" in result.stderr
    assert not (owner.home / "secret").exists()


def test_key_on_github_is_not_replaced_from_another_computer(owner):
    owner.new_key()
    first = (owner.home / "secret").read_bytes()
    owner.key.unlink()
    owner.trust.unlink()
    result = owner.new_key()
    assert result.returncode == 1 and "already holds a signing key" in result.stderr
    (owner.home / "offline").touch()
    result = owner.new_key()
    assert result.returncode == 1 and "Could not check" in result.stderr
    assert (owner.home / "secret").read_bytes() == first
    assert not owner.key.exists() and not owner.trust.exists()


def test_key_is_not_uploaded_when_other_branches_could_use_it(owner):
    (owner.home / "branches").write_text("main\ndevelopment\n")
    result = owner.new_key()
    assert result.returncode == 1 and "development" in result.stderr
    assert not (owner.home / "secret").exists() and not owner.trust.exists()


def test_signed_out_owner_changes_nothing(owner):
    (owner.home / "signed-out").touch()
    result = owner.new_key()
    assert result.returncode == 1 and "gh auth login" in result.stderr
    assert not owner.key.exists() and not owner.trust.exists()


def test_sign_and_verify(owner):
    owner.new_key()
    owner.pack()
    assert owner.tool("verify").returncode == 1
    private = owner.key.read_text()
    result = owner.tool("sign", RELEASE_KEY=private)
    assert result.returncode == 0, result.stderr
    assert owner.tool("verify").returncode == 0

    (owner.out / "release.json.sig").write_bytes(b"damaged")
    assert "signature does not match" in owner.tool("verify").stderr


def test_missing_or_wrong_key_is_refused(owner):
    owner.new_key()
    owner.pack()
    assert "RELEASE_KEY is empty" in owner.tool("sign").stderr
    assert "could not sign" in owner.tool("sign", RELEASE_KEY="nonsense").stderr
    stray = Owner(owner.home / "other")
    stray.new_key()
    result = owner.tool("sign", RELEASE_KEY=stray.key.read_text())
    assert result.returncode == 1 and "does not match a key" in result.stderr


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda o: (o / "extra").touch(), "unexpected files"),
        (lambda o: (o / "SHA256SUMS").unlink(), "unexpected files"),
        (
            lambda o: (o / "bluadio-1.2.3-linux-arm64.tar.gz").write_bytes(b"changed"),
            "SHA256SUMS does not match",
        ),
        (lambda o: (o / "bluadio-1.2.3-linux-x86_64.tar.gz").unlink(), "unexpected"),
        (lambda o: (o / "install.sh").write_text("exit 0\n"), "install.sh differs"),
    ],
)
def test_unexpected_build_output_is_not_signed(owner, change, message):
    owner.new_key()
    owner.pack()
    change(owner.out)
    result = owner.tool("sign", RELEASE_KEY=owner.key.read_text())
    assert result.returncode == 1 and message in result.stderr
    assert not (owner.out / "release.json.sig").exists()


@pytest.mark.parametrize(
    "change",
    [
        {"format": 2},
        {"supported_api_majors": []},
        {"release_url": "https://example.invalid/"},
        {"extra": 1},
        {"arch": "other"},
        {"assets": []},
        {"os": "other"},
        {"glibc": "9.9"},
        {"size": 1},
        {"unpacked": 1},
        {"sha256": "0" * 64},
    ],
)
@pytest.mark.parametrize("build", [0, 1])
def test_wrong_release_list_is_not_signed(owner, change, build):
    owner.new_key()
    owner.pack()
    asset = owner.manifest["assets"][build]
    (asset if change.keys() <= asset.keys() else owner.manifest).update(change)
    (owner.out / "release.json").write_text(json.dumps(owner.manifest))
    result = owner.tool("sign", RELEASE_KEY=owner.key.read_text())
    assert result.returncode == 1 and "Not signed" in result.stderr
    assert not (owner.out / "release.json.sig").exists()


def test_release_list_without_one_processor_is_not_signed(owner):
    owner.new_key()
    owner.pack()
    for assets in (owner.manifest["assets"][:1], owner.manifest["assets"][::-1]):
        body = json.dumps(owner.manifest | {"assets": assets})
        (owner.out / "release.json").write_text(body)
        result = owner.tool("sign", RELEASE_KEY=owner.key.read_text())
        assert result.returncode == 1 and "release.json does not" in result.stderr


def test_builds_are_combined_and_signed(owner):
    owner.new_key()
    owner.pack()
    owner.split()
    result = owner.combine()
    assert result.returncode == 0, result.stderr
    assert json.loads((owner.out / "release.json").read_text()) == owner.manifest
    result = owner.tool("sign", RELEASE_KEY=owner.key.read_text())
    assert result.returncode == 0, result.stderr


def test_beta_is_combined_without_a_release_list(owner):
    owner.new_key()
    owner.pack("1.2.3b1")
    owner.split()
    assert owner.combine().returncode == 0
    assert not (owner.out / "release.json").exists()
    assert len((owner.out / "SHA256SUMS").read_text().splitlines()) == 2
    script = (owner.out / "install.sh").read_text()
    for asset in owner.manifest["assets"]:
        assert f"1.2.3b1 {asset['arch']} {asset['size']} " in script
    assert "BEGIN PUBLIC KEY" not in script.split("unchanged=")[0]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda b: (b / "build-x86_64.json").unlink(), "x86_64 build is missing"),
        (
            lambda b: (b / "bluadio-1.2.3-linux-x86_64.tar.gz").write_bytes(b"x"),
            "does not match its description",
        ),
        (
            lambda b: shutil.copy(b / "build-arm64.json", b / "build-x86_64.json"),
            "describes another build",
        ),
        (
            lambda b: (b / "build-x86_64.json").write_text(
                (b / "build-x86_64.json").read_text().replace("[1]", "[2]")
            ),
            "different versions",
        ),
    ],
)
def test_incomplete_or_mixed_builds_are_not_combined(owner, change, message):
    owner.new_key()
    owner.pack()
    change(owner.split())
    result = owner.combine()
    assert result.returncode == 1 and message in result.stderr
    assert not owner.out.exists()


@pytest.mark.parametrize("arch", ["arm64", "x86_64"])
def test_archive_without_the_program_is_not_signed(owner, arch):
    owner.new_key()
    for damage in (True, False):
        owner.pack()
        archive = owner.out / f"bluadio-1.2.3-linux-{arch}.tar.gz"
        if damage:
            archive.write_bytes(b"not an archive")
        else:
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(owner.home / "bin/gh", "other")
        owner.sums()
        result = owner.tool("sign", RELEASE_KEY=owner.key.read_text())
        assert result.returncode == 1 and "Not signed" in result.stderr
        assert not (owner.out / "release.json.sig").exists()


@pytest.mark.parametrize(
    ("programs", "arch"),
    [
        ({"arm64": elf(62), "x86_64": elf(183)}, "arm64"),
        ({"arm64": elf(62)}, "arm64"),
        ({"x86_64": elf(183)}, "x86_64"),
        ({"x86_64": GH.encode()}, "x86_64"),
        ({"x86_64": elf(62)[:19]}, "x86_64"),
        ({"x86_64": b""}, "x86_64"),
    ],
)
def test_program_for_another_processor_is_not_signed(owner, programs, arch):
    owner.new_key()
    owner.pack(programs=programs)
    result = owner.tool("sign", RELEASE_KEY=owner.key.read_text())
    assert result.returncode == 1
    assert f"does not hold a program for {arch}" in result.stderr
    assert not (owner.out / "release.json.sig").exists()


def test_only_the_tagged_stable_version_is_signed(owner):
    owner.new_key()
    owner.pack()
    for tag in ("v1.2.4", "v1.2.3b1", "1.2.3"):
        assert owner.tool("sign", tag, RELEASE_KEY=owner.key.read_text()).returncode
    assert not (owner.out / "release.json.sig").exists()
