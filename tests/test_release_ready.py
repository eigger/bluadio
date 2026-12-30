"""A rerun of the release workflow must not replace distributed files."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/release_ready.sh"


@pytest.mark.parametrize(
    ("tag", "state", "reason"),
    [
        ("v1.0.0", "false true 0", None),
        ("v1.0.0", "false false 0", None),  # Published without the pre-release tick.
        ("v1.0.0", "false true 4", None),  # An upload stopped halfway.
        ("v1.0.0", "false true 5", "already has its files"),
        ("v1.0.0", "false false 5", "already been distributed"),
        ("v1.0.0", "false false 1", "already been distributed"),
        ("v1.0.0", "true true 0", "still a draft"),
        ("v1.0.0", "true false 5", "still a draft"),
        ("v1.0.0b1", "false true 2", None),
        ("v1.0.0b1", "false true 3", "already has its files"),
        ("v1.0.0", None, "Publish a release"),
    ],
)
def test_only_an_unfinished_release_continues(tmp_path, tag, state, reason):
    gh = tmp_path / "gh"
    gh.write_text(f"#!/bin/sh\necho '{state}'\n" if state else "#!/bin/sh\nexit 1\n")
    gh.chmod(0o755)
    path = f"{tmp_path}{os.pathsep}{os.environ['PATH']}"
    run = subprocess.run(
        ["sh", SCRIPT, tag],
        env={"PATH": path},
        capture_output=True,
        text=True,
    )
    assert (run.returncode == 0) == (reason is None)
    assert (reason or "") in run.stderr
