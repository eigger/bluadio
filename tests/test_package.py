import importlib.metadata
import runpy
from pathlib import Path

import pytest

TOOL = runpy.run_path(str(Path(__file__).parents[1] / "tools/package.py"))


def program(tmp_path, version):
    path = tmp_path / "bluadio"
    path.write_text(f"#!/bin/sh\necho {version}\n")
    path.chmod(0o700)
    return path


def test_wrong_program_is_not_packed(tmp_path):
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="reports 9.9.9"):
        TOOL["pack"](program(tmp_path, "9.9.9"), out)
    assert not out.exists()


def test_package_without_license_text_is_refused(tmp_path):
    info = tmp_path / "bare-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: bare\nVersion: 1.0\n")
    (info / "RECORD").write_text("bare-1.0.dist-info/METADATA,,\n")
    with pytest.raises(ValueError, match="bare"):
        TOOL["package_texts"](importlib.metadata.Distribution.at(info))


def test_every_runtime_dependency_is_listed():
    names = {d.name.lower().replace("_", "-") for d in TOOL["bundled"]()}
    assert {"bluadio", "aiohttp", "zeroconf", "yarl", "ifaddr", "dbus-fast"} <= names
    assert "pytest" not in names
