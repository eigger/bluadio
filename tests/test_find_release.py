"""The fixed install address must find a release and add nothing of its own."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).parent.parent / "install.sh").read_text()
SITE = "https://github.com/eigger/bluadio/releases"
LATEST = f"{SITE}/latest/download/install.sh"
LIST = "https://api.github.com/repos/eigger/bluadio/releases?per_page=30"

# Stands in for GitHub: one reply per address, everything else is 404.
CURL = """#!/bin/sh
while [ $# -gt 1 ]; do
    [ "$1" = -o ] && out=$2
    shift
done
echo "$1" >>"$HOME/seen"
name=$(printf %s "$1" | tr -c 'A-Za-z0-9.' _)
[ -e "$HOME/web/$name.exit" ] && { printf 000; exit "$(cat "$HOME/web/$name.exit")"; }
if [ -e "$HOME/web/$name" ]; then
    cp "$HOME/web/$name" "$out"
    printf %s "$(cat "$HOME/web/$name.status" 2>/dev/null || echo 200)"
else
    echo 'exit 99' >"$out"
    printf 404
fi
"""


class Web:
    def __init__(self, home):
        self.home, self.temp, self.bin = home, home / "temp", home / "bin"
        self.web = home / "web"
        for folder in (self.temp, self.bin, self.web):
            folder.mkdir()
        (self.bin / "curl").write_text(CURL)
        (self.bin / "curl").chmod(0o755)

    def path(self, url):
        return self.web / "".join(
            c if c.isascii() and (c.isalnum() or c == ".") else "_" for c in url
        )

    def installer(self, url, name, code=0):
        self.path(url).write_text(
            f'echo "{name} $*" >>"$HOME/ran"\ncat >>"$HOME/ran"\nexit {code}\n'
        )

    def listing(self, *releases, indent=2, status=200):
        body = [
            {
                "tag_name": tag,
                "prerelease": tag != "v1.0.0",
                "body": f'"prerelease": false, "browser_download_url": "{SITE}/download/v9.9.9b9/install.sh"',
                "assets": [
                    {"browser_download_url": f"{SITE}/download/{tag}/{name}"}
                    for name in names
                ],
            }
            for tag, *names in releases
        ]
        self.path(LIST).write_text(json.dumps(body, indent=indent))
        Path(f"{self.path(LIST)}.status").write_text(str(status))

    def run(self, *args, script=SCRIPT):
        return subprocess.run(
            ["sh", "-s", "--", *args],
            input=script,
            env={
                "HOME": str(self.home),
                "TMPDIR": str(self.temp),
                "PATH": f"{self.bin}:{os.environ['PATH']}",
            },
            text=True,
            capture_output=True,
            start_new_session=True,
            timeout=30,
        )

    def lines(self, name):
        path = self.home / name
        return path.read_text().splitlines() if path.exists() else []


@pytest.fixture
def web(tmp_path):
    result = Web(tmp_path)
    yield result
    assert list(result.temp.iterdir()) == []


def test_stable_release_wins_over_a_newer_beta(web):
    web.installer(LATEST, "stable")
    web.listing(("v2.0.0b1", "install.sh"))
    assert web.run().returncode == 0
    assert web.lines("ran") == ["stable "] and web.lines("seen") == [LATEST]


@pytest.mark.parametrize("indent", [2, None])
def test_newest_beta_with_an_installer_is_used(web, indent):
    web.listing(
        ("v0.2.0b1", "SHA256SUMS"),
        ("v0.1.0b10", "SHA256SUMS", "install.sh"),
        ("v0.1.0b9", "install.sh"),
        indent=indent,
    )
    web.installer(f"{SITE}/download/v0.1.0b10/install.sh", "b10")
    assert web.run("uninstall", "--keep-data").returncode == 0
    assert web.lines("ran") == ["b10 uninstall --keep-data"]


def test_result_of_the_installer_is_kept(web):
    web.installer(LATEST, "stable", code=7)
    assert web.run("install", "--enable-linger").returncode == 7
    assert web.lines("ran") == ["stable install --enable-linger"]


def test_nothing_published(web):
    web.listing()
    result = web.run()
    assert result.returncode == 1 and "no public release yet" in result.stderr
    web.listing(("v0.1.0rc1", "install.sh"), ("nightly", "install.sh"))
    assert "no public release yet" in web.run().stderr
    assert web.lines("ran") == []


@pytest.mark.parametrize(
    ("status", "message"),
    [(403, "limiting requests"), (429, "limiting requests"), (500, "Could not reach")],
)
def test_release_list_unavailable(web, status, message):
    web.listing(("v0.1.0b1", "install.sh"), status=status)
    result = web.run()
    assert result.returncode == 1 and message in result.stderr
    assert web.lines("ran") == []


def test_interrupted_download_is_not_run(web):
    web.installer(LATEST, "stable")
    Path(f"{web.path(LATEST)}.exit").write_text("18")
    result = web.run()
    assert result.returncode == 1 and "bluadio uninstall" in result.stderr
    assert web.lines("ran") == [] and web.lines("seen") == [LATEST]


def test_incomplete_stable_release_does_not_fall_back_to_a_beta(web):
    web.listing(("v1.0.0", "SHA256SUMS"), ("v0.1.0b1", "install.sh"))
    web.installer(f"{SITE}/download/v0.1.0b1/install.sh", "beta")
    result = web.run()
    assert result.returncode == 1 and "has no installer yet" in result.stderr
    assert web.lines("ran") == []


def test_empty_reply_is_an_error(web):
    web.path(LATEST).write_text("")
    result = web.run()
    assert result.returncode == 1 and "empty reply" in result.stderr


def test_full_disk_is_not_blamed_on_the_network(web):
    Path(f"{web.path(LATEST)}.exit").write_text("23")
    result = web.run()
    assert "Free some space" in result.stderr and "connection" not in result.stderr


def test_listed_installer_missing(web):
    web.listing(("v0.1.0b1", "install.sh"))
    assert "Could not reach GitHub (404)" in web.run().stderr


def test_script_cut_short_runs_nothing(web):
    web.installer(LATEST, "stable")
    start = SCRIPT.index("\nmain() {")
    for end in range(start, len(SCRIPT) - 2, 41):
        web.run("uninstall", script=SCRIPT[:end])
    for end in range(len(SCRIPT) - 15, len(SCRIPT) - 2):
        web.run("uninstall", script=SCRIPT[:end])
    assert web.lines("seen") == []
