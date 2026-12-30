import os
import subprocess
from unittest.mock import Mock

import pytest

from bluadio.host import Host
from bluadio.install import Installer, repair
from bluadio.runtime import Database, Session


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / "build"
    source.write_bytes(b"local test")
    host = Mock(spec=Host)
    host.linger.return_value = True
    host.ready.return_value = False
    home = tmp_path / "test home"
    home.mkdir(mode=0o700)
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
    source.write_bytes(b"another version")
    app.install(source)
    assert app.exe.read_bytes() == b"another version"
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


def test_missing_unit_still_stops_loaded_service(setup):
    app, source, host = setup
    app.install(source)
    app.unit.unlink()
    host.bound.return_value = True
    app.uninstall()
    host.stop.assert_called_once()


def test_foreign_unit(setup):
    app, source, host = setup
    app.install(source)
    host.bound.side_effect = RuntimeError("foreign")
    with pytest.raises(RuntimeError, match="foreign"):
        app.uninstall()
    host.stop.assert_not_called()
    assert app.exe.exists() and app.unit.exists()


def test_folders_open_to_others_are_closed_after_consent(setup):
    app, source, host = setup
    folders = [app.home / ".config", app.home / ".local"]
    for folder in folders:
        folder.mkdir()
        folder.chmod(0o777)
    host.repair.return_value = False
    with pytest.raises(RuntimeError) as error:
        app.install(source)
    assert str(error.value).endswith(f"\n  chmod go-w '{folders[0]}' '{folders[1]}'")
    assert all(f.stat().st_mode & 0o777 == 0o777 for f in folders)
    host.start.assert_not_called()

    host.repair.return_value = True
    app.install(source)
    host.repair.assert_called_with(folders)
    assert all(f.stat().st_mode & 0o777 == 0o755 for f in folders)


def test_own_private_group_may_write(setup, monkeypatch):
    app, source, host = setup
    folder = app.home / ".config"
    folder.mkdir()
    folder.chmod(0o775)
    gid = folder.stat().st_gid
    me = Mock(pw_uid=os.getuid(), pw_gid=gid, pw_name="me")
    group, users = Mock(gr_mem=[], gr_gid=gid, gr_name="me"), [me]
    groups = [group]
    lists = []
    monkeypatch.setattr("bluadio.install.grp.getgrall", lambda: groups)
    monkeypatch.setattr(
        "bluadio.install.os.listxattr", lambda path, follow_symlinks: lists
    )
    monkeypatch.setattr("bluadio.install.pwd.getpwuid", lambda uid: me)
    monkeypatch.setattr("bluadio.install.pwd.getpwall", lambda: users)
    monkeypatch.setattr("bluadio.install.grp.getgrgid", lambda gid: group)
    assert app.unsafe() == []
    group.gr_mem = ["me"]
    assert app.unsafe() == []
    group.gr_mem = ["me", "guest"]
    assert app.unsafe() == [folder]
    group.gr_mem = []
    users.append(Mock(pw_uid=me.pw_uid + 1, pw_gid=gid))
    assert app.unsafe() == [folder]
    users.pop()
    me.pw_gid = gid + 1
    assert app.unsafe() == [folder]
    me.pw_gid = gid
    group.gr_name = "domain users"  # Members may exist that are not listed.
    assert app.unsafe() == [folder]
    group.gr_name = "me"
    groups.append(Mock(gr_mem=["guest"], gr_gid=gid, gr_name="me"))
    assert app.unsafe() == [folder]
    groups.pop()
    lists.append("system.posix_acl_access")
    assert app.unsafe() == [folder]
    lists.pop()
    monkeypatch.setattr("bluadio.install.grp.getgrgid", Mock(side_effect=KeyError))
    assert app.unsafe() == [folder]
    monkeypatch.setattr("bluadio.install.grp.getgrgid", lambda gid: group)
    app.install(source)
    host.repair.assert_not_called()
    assert folder.stat().st_mode & 0o777 == 0o775


def test_folder_of_another_account(setup, monkeypatch):
    app, source, host = setup
    folder = app.home / "with space"
    folder.mkdir(mode=0o755)
    monkeypatch.setattr("bluadio.install.os.getuid", lambda: folder.stat().st_uid + 1)
    text = repair([folder])
    assert f"sudo chown {folder.stat().st_uid + 1}:" in text
    assert text.endswith(f"'{folder}'") and "chmod" not in text
    with pytest.raises(RuntimeError, match="sudo chown"):
        app.install(source)
    host.start.assert_not_called()
    host.repair.assert_not_called()


def test_replaced_state_preserved(setup):
    app, source, host = setup
    app.install(source)
    app.marker.unlink()
    other = app.state / "server.pem"
    other.write_text("personal")
    with pytest.raises(RuntimeError, match="ownership"):
        app.uninstall()
    assert other.read_text() == "personal"


def test_unit_identity(monkeypatch, tmp_path):
    from bluadio import host

    unit = tmp_path / "bluadio.service"

    def show(props):
        monkeypatch.setattr(host, "command", lambda *args: props)

    show("LoadState=not-found\nActiveState=inactive")
    assert not Host().bound(unit)
    show(f"FragmentPath={unit}\nActiveState=activating")
    assert Host().bound(unit)
    show("FragmentPath=/other/bluadio.service")
    with pytest.raises(RuntimeError):
        Host().bound(unit)


@pytest.mark.parametrize("marked", [False, True])
def test_interrupted_state_creation(setup, marked):
    app, source, host = setup
    from uuid import uuid4

    owner = str(uuid4())
    folder = app.stage(owner)
    app.write(
        {
            "format": 1,
            "owner": owner,
            "unit": "",
            "binary": "",
            "retained": False,
            "linger_requested": False,
        },
        "staging",
    )
    folder.mkdir(parents=True)
    if marked:
        (folder / app.marker.name).write_text(owner)
    app.install(source)
    assert not folder.exists()
    assert app.marker.exists()
    app.uninstall()


def test_state_publish_failure(setup, monkeypatch):
    app, source, host = setup
    from pathlib import Path

    def fail(*args):
        raise OSError("publish failed")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail)
        with pytest.raises(OSError, match="publish failed"):
            app.install(source)
    assert not app.record.exists() and not app.state.exists()
    app.install(source)
    app.uninstall()


def test_refused_linger_names_the_command_that_fixes_it(monkeypatch):
    def refuse(*args):
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr("bluadio.host.command", refuse)
    with pytest.raises(RuntimeError, match="sudo loginctl enable-linger [0-9]+ once"):
        Host().enable_linger()
