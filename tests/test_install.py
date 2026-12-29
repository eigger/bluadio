import subprocess
from unittest.mock import Mock

import pytest

from bluadio.host import Host
from bluadio.install import Installer
from bluadio.runtime import Database, Session


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / "build"
    source.write_bytes(b"local test")
    host = Mock(spec=Host)
    host.linger.return_value = True
    host.ready.return_value = False
    home = tmp_path / "test home"
    home.mkdir()
    return Installer(home, host), source, host


def test_install_repeat_and_remove(setup):
    app, source, host = setup
    assert not app.install(source)
    assert app.link.resolve() == app.exe and app.boot.resolve() == app.unit
    assert app.unit.read_text().count("ExecStart=") == 1
    assert "Restart=on-failure" in app.unit.read_text()
    host.enable_linger.assert_not_called()
    app.install(source)
    host.check.assert_called_once()
    extra = app.root / "mine"
    extra.write_bytes(b"preserved")
    app.uninstall()
    app.uninstall()
    host.stop.assert_called_once()
    assert extra.read_bytes() == b"preserved"
    assert not any(
        p.exists() or p.is_symlink()
        for p in (app.unit, app.boot, app.link, app.exe, app.record)
    )


def test_no_permission_no_change(setup):
    app, source, host = setup
    host.linger.return_value = False
    host.consent.side_effect = RuntimeError("declined")
    with pytest.raises(RuntimeError, match="declined"):
        app.install(source)
    assert not app.root.exists()
    host.start.assert_not_called()
    host.enable_linger.assert_not_called()


def test_linger_only_after_start(setup):
    app, source, host = setup
    host.linger.return_value = False
    app.install(source, True)
    host.consent.assert_called_once_with(True)
    host.enable_linger.assert_called_once()
    assert [call[0] for call in host.method_calls][-2:] == ["ready", "enable_linger"]


@pytest.mark.parametrize("step", ["check", "start", "ready", "enable_linger"])
def test_failure_rolls_back(setup, step):
    app, source, host = setup
    host.linger.return_value = False
    getattr(host, step).side_effect = RuntimeError(step)
    with pytest.raises(RuntimeError, match=step):
        app.install(source, True)
    assert not any(
        p.exists() or p.is_symlink()
        for p in (app.unit, app.boot, app.link, app.exe, app.record, app.state)
    )
    getattr(host, step).side_effect = None
    app.install(source, True)
    app.uninstall()


@pytest.mark.parametrize("which", ["link", "boot", "unit", "exe", "state"])
def test_conflict_before_changes(setup, which):
    app, source, host = setup
    path = getattr(app, which)
    path.parent.mkdir(parents=True)
    path.write_text("mine")
    with pytest.raises(RuntimeError):
        app.install(source)
    host.start.assert_not_called()
    assert path.read_text() == "mine"


def test_edited_unit(setup):
    app, source, host = setup
    app.install(source)
    app.unit.write_text("mine")
    with pytest.raises(RuntimeError, match="modified"):
        app.uninstall()
    assert app.unit.read_text() == "mine"
    host.stop.assert_not_called()


def test_keep_reinstall(setup):
    app, source, host = setup
    app.install(source)
    app.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = app.state / "state.sqlite"
    db = Database(path)
    bridge = db.identity()
    db.discovery(False)
    db.save(Session("test", bytes(range(32)), "dummy", []))
    db.db.close()
    app.uninstall(True)
    assert bytes(range(32)) not in path.read_bytes()
    app.install(source)
    db = Database(path)
    assert db.identity() == bridge and db.session() is None and not db.discovery()
    db.db.close()
    app.uninstall()
    assert not path.exists()


def test_failed_stop_preserves_files(setup):
    app, source, host = setup
    app.install(source)
    host.stop.side_effect = subprocess.TimeoutExpired("stop", 30)
    with pytest.raises(subprocess.TimeoutExpired):
        app.uninstall()
    assert app.record.exists() and app.unit.exists() and app.link.exists()


def test_symlink_directory(setup):
    app, source, host = setup
    app.unit.parent.parent.mkdir(parents=True)
    app.unit.parent.symlink_to(source.parent)
    with pytest.raises(RuntimeError):
        app.install(source)
    assert not (source.parent / app.unit.name).exists()
