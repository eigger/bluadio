"""Install a local single-file build. Only fixed paths can be removed."""

import fcntl
import grp
import hashlib
import json
import os
import pwd
import shlex
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from .host import UNIT, UPDATE_UNIT, Host


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def private(gid: int) -> bool:
    """Debian gives each user a group of the same name and may make it writable.

    Directory services may hide members, so a group with another name never counts.
    """
    me = pwd.getpwuid(os.getuid())
    groups = [grp.getgrgid(gid), *(g for g in grp.getgrall() if g.gr_gid == gid)]
    return (
        gid == me.pw_gid
        and all(g.gr_name == me.pw_name for g in groups)
        and all(set(g.gr_mem) <= {me.pw_name} for g in groups)
        and all(u.pw_uid == me.pw_uid for u in pwd.getpwall() if u.pw_gid == gid)
    )


def writable(folder: Path) -> bool:
    """Whether another account may change this folder. Errors count as yes.

    With an access list the group bits are its upper limit, so clearing them
    also stops the accounts it names.
    """
    info = folder.lstat()
    if not info.st_mode & 0o020:
        return bool(info.st_mode & 0o002)
    try:
        return (
            bool(info.st_mode & 0o002)
            or "system.posix_acl_access" in os.listxattr(folder, follow_symlinks=False)
            or not private(info.st_gid)
        )
    except (KeyError, OSError):
        return True


def repair(folders: list[Path]) -> str:
    """Name every folder at once, with the commands that fix them."""
    found = {folder: folder.lstat() for folder in folders}
    owned = [str(f) for f, info in found.items() if info.st_uid != os.getuid()]
    opened = [str(f) for f, info in found.items() if writable(f)]
    lines = ["Other accounts can change these folders. Run, then try again:"]
    if owned:
        lines.append(f"  sudo chown {os.getuid()}:{os.getgid()} {shlex.join(owned)}")
    if opened:
        lines.append(f"  chmod go-w {shlex.join(opened)}")
    return "\n".join(lines)


def exists(path: Path) -> bool:
    return os.path.lexists(path)


def sync(folder: Path) -> None:
    fd = os.open(folder, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def quote(path: Path) -> str:
    value = str(path)
    if not path.is_absolute() or any(ord(c) < 32 for c in value):
        raise RuntimeError("Use an absolute home directory without control characters.")
    return (
        '"'
        + value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("%", "%%")
        .replace("$", "$$")
        + '"'
    )


def unit_text(exe: Path, state: Path) -> str:
    return f"""[Unit]
Description=Bluadio Bluetooth audio service
After=pipewire.service wireplumber.service

[Service]
Type=exec
ExecStart={quote(exe)} serve --data-dir {quote(state)} --host 0.0.0.0
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
KillMode=control-group
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=default.target
"""


def helper_text(program: Path) -> str:
    return f"""[Unit]
Description=Bluadio version switch
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=oneshot
ExecStart={quote(program)} apply-update
Restart=on-failure
RestartSec=5
TimeoutStartSec=900
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=default.target
"""


NEW = os.O_CREAT | os.O_EXCL | os.O_WRONLY


def part(path: Path) -> Path:
    """A fixed name, so a copy cut short by a power loss can be found again."""
    return path.with_name(f".{path.name}.bluadio-part")


def publish(path: Path, source: bytes | Path, replace: bool = False) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = part(path)
    temp.unlink(missing_ok=True)
    with os.fdopen(os.open(temp, NEW, 0o600), "wb") as file:
        try:
            if isinstance(source, bytes):
                file.write(source)
            else:
                with source.open("rb") as src:
                    shutil.copyfileobj(src, file)
                os.fchmod(file.fileno(), 0o700)
            file.flush()
            os.fsync(file.fileno())
            if replace:
                os.replace(temp, path)
            else:
                os.link(temp, path)
            sync(path.parent)
        finally:
            temp.unlink(missing_ok=True)


class Installer:
    def __init__(self, home: Path, host: Host):
        self.home = home
        self.host = host
        self.root = home / ".local/share/bluadio"
        self.exe = self.root / "bluadio"
        self.record = self.root / "install.json"
        self.link = home / ".local/bin/bluadio"
        self.unit = home / ".config/systemd/user" / UNIT
        self.boot = self.unit.parent / "default.target.wants" / UNIT
        self.state = home / ".local/state/bluadio"
        self.marker = self.state / ".installation"
        self.links = ((self.link, self.exe), (self.boot, self.unit))
        # An update prepares and journals here. Nothing else may use these names.
        self.journal = self.root / "update.json"
        self.archive = self.root / "bluadio.download"
        self.next = self.root / "bluadio.next"
        self.previous = self.root / "bluadio.previous"
        self.backup = self.state / "state.previous.sqlite"
        self.helper = self.unit.with_name(UPDATE_UNIT)
        self.helper_boot = self.boot.with_name(UPDATE_UNIT)
        self.content = unit_text(self.exe, self.state).encode()

    def unsafe(self) -> list[Path]:
        """Folders that another account owns or may change."""
        found = set()
        for folder in (
            self.root,
            self.state,
            self.unit.parent,
            self.boot.parent,
            self.link.parent,
        ):
            if folder.resolve() != folder:
                raise RuntimeError(
                    "Linked installation directory. Check paths before retrying."
                )
            while True:
                if exists(folder):
                    info = folder.lstat()
                    if info.st_uid != os.getuid() or writable(folder):
                        found.add(folder)
                if folder == self.home:
                    break
                folder = folder.parent
        return sorted(found)

    def close(self) -> None:
        """Offer to take write access from others. Ownership needs sudo, so not here."""
        folders = self.unsafe()
        if any(folder.lstat().st_uid != os.getuid() for folder in folders):
            return
        if folders and self.host.repair(folders):
            for folder in folders:
                fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fchmod(fd, os.fstat(fd).st_mode & 0o7755)
                finally:
                    os.close(fd)

    @contextmanager
    def locked(self) -> Iterator[None]:
        # The home directory remains available across install and removal.
        fd = os.open(self.home, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            unsafe = self.unsafe()
            if unsafe:
                raise RuntimeError(repair(unsafe))
            yield
        finally:
            os.close(fd)

    def start(self) -> None:
        if not self.host.bound(self.unit):
            raise RuntimeError(
                "Unit unavailable. Check systemctl --user status bluadio.service."
            )
        self.host.start()

    def read(self) -> dict:
        if self.record.is_symlink() or not self.record.is_file():
            raise RuntimeError(
                "Missing installation record. Preserve existing files and restore install.json."
            )
        data = json.loads(self.record.read_text())
        if data.get("format") != 1 or data.get("phase") not in (
            "staging",
            "starting",
            "installed",
            "removing",
            "kept",
        ):
            raise RuntimeError("Unknown installation record. Restore install.json.")
        return data

    def write(self, data: dict, phase: str) -> None:
        data["phase"] = phase
        publish(self.record, json.dumps(data).encode(), replace=exists(self.record))

    def verify(self, data: dict) -> None:
        if exists(self.state):
            if (
                self.marker.is_symlink()
                or not self.marker.is_file()
                or self.marker.read_text() != data["owner"]
            ):
                raise RuntimeError(
                    "State directory ownership changed. Restore the original directory before removal."
                )
        programs = (data["binary"], data.get("pending"))
        for path, accepted in ((self.exe, programs), (self.unit, (data["unit"],))):
            if exists(path) and (
                path.is_symlink() or not path.is_file() or digest(path) not in accepted
            ):
                raise RuntimeError(
                    f"Preserved modified file {path}. Back it up and restore the installed version first."
                )
        for link, target in self.links:
            if exists(link) and (not link.is_symlink() or link.readlink() != target):
                raise RuntimeError(
                    f"Preserved conflicting path {link}. Check the installation first."
                )

        self.verify_helper()

    def verify_helper(self) -> None:
        texts = [helper_text(p).encode() for p in (self.previous, self.next)]
        if (
            exists(self.helper)
            and (self.helper.is_symlink() or self.helper.read_bytes() not in texts)
            or exists(self.helper_boot)
            and (
                not self.helper_boot.is_symlink()
                or self.helper_boot.readlink() != self.helper
            )
        ):
            raise RuntimeError(
                f"Preserved modified file {self.helper}. Remove your changes before retrying."
            )

    def updating(self) -> bool:
        return exists(self.helper) or exists(self.helper_boot)

    def discard_update(self) -> None:
        self.helper_boot.unlink(missing_ok=True)
        self.helper.unlink(missing_ok=True)
        for path in (self.archive, self.next, self.previous, self.journal):
            path.unlink(missing_ok=True)
        self.discard_parts()

    def discard_parts(self) -> None:
        """Unfinished copies. Those in the state folder may hold a registration."""
        for path in (
            self.exe,
            self.unit,
            self.record,
            self.journal,
            self.next,
            self.previous,
            self.helper,
        ):
            part(path).unlink(missing_ok=True)
        for path in (self.backup, self.state / "state.sqlite"):
            for temp in (part(path), part(part(path))):
                temp.unlink(missing_ok=True)
                temp.with_name(temp.name + "-journal").unlink(missing_ok=True)

    def stage(self, owner: str) -> Path:
        return self.state.with_name(".bluadio-" + str(UUID(owner)))

    def discard_stage(self, owner: str) -> None:
        folder = self.stage(owner)
        if folder.is_symlink() or not folder.is_dir():
            return
        marker = folder / self.marker.name
        if marker.is_file() and not marker.is_symlink() and marker.read_text() == owner:
            marker.unlink()
        if not any(folder.iterdir()):
            folder.rmdir()

    def prepare_state(self, owner: str) -> None:
        folder = self.stage(owner)
        folder.mkdir(mode=0o700, parents=True)
        with (folder / self.marker.name).open("x") as out:
            out.write(owner)
            out.flush()
            os.fsync(out.fileno())
        if exists(self.state):
            raise RuntimeError(
                "State directory already exists. Check for another installation."
            )
        folder.rename(self.state)

    def install(self, source: Path, approved: bool = False) -> bool:
        self.close()
        with self.locked():
            retained = False
            owner = str(uuid4())
            if exists(self.record):
                data = self.read()
                self.verify(data)
                if data["phase"] == "installed":
                    if self.updating():
                        raise RuntimeError(
                            "Update in progress. Check bluadio status and retry later."
                        )
                    if digest(source) != data["binary"]:
                        raise RuntimeError(
                            "Different version installed. Run bluadio update. For a beta, "
                            "uninstall with --keep-data and install again."
                        )
                    if not all(
                        exists(p) for p in (self.unit, self.exe, self.boot, self.link)
                    ):
                        raise RuntimeError(
                            "Incomplete install. Uninstall with --keep-data and reinstall."
                        )
                    need = not self.host.linger()
                    if need:
                        self.host.consent(approved)
                    self.start()
                    registered = self.host.ready(self.exe, self.state)
                    if need:
                        self.host.enable_linger()
                        data["linger_requested"] = True
                        self.write(data, "installed")
                    return registered
                if data["phase"] != "kept":
                    self.cleanup(data, data["retained"])
                retained = exists(self.record)
                if retained:
                    owner = data["owner"]
            for path in [
                self.unit,
                self.exe,
                self.boot,
                self.link,
                self.helper,
                self.helper_boot,
            ] + ([] if retained else [self.state, self.root]):
                if exists(path):
                    raise RuntimeError(
                        f"Existing path {path} preserved. Check for an earlier installation."
                    )
            self.host.check()
            need = not self.host.linger()
            if need:
                self.host.consent(approved)
            print("Installing", self.exe, self.unit, self.link, self.boot, self.state)
            data = {
                "format": 1,
                "owner": owner,
                "binary": digest(source),
                "unit": hashlib.sha256(self.content).hexdigest(),
                "retained": retained,
                "linger_requested": need,
            }
            self.write(data, "staging")
            try:
                if not retained:
                    self.prepare_state(owner)
                publish(self.exe, source)
                publish(self.unit, self.content)
                for link, target in self.links:
                    link.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
                    link.symlink_to(target)
                self.verify(data)
                self.host.reload()
                self.write(data, "starting")
                self.start()
                registered = self.host.ready(self.exe, self.state)
                if need:
                    self.host.enable_linger()
                self.write(data, "installed")
                return registered
            except BaseException:
                self.cleanup(data, retained)
                raise

    def uninstall(self, keep: bool = False) -> None:
        with self.locked():
            if not exists(self.record):
                print("No managed installation found. No files changed.")
                return
            data = self.read()
            self.cleanup(data, keep)
            print("Bluadio removed. OS pairings and shared packages preserved.")
            if data["linger_requested"]:
                print(
                    "Shared user startup preserved because other user services may depend on it."
                )

    def cleanup(self, data: dict, keep: bool) -> None:
        self.verify(data)
        if data["phase"] != "kept" and self.host.bound(self.unit):
            self.host.stop()
        self.discard_stage(data["owner"])
        data["retained"] = keep
        self.write(data, "removing")
        if self.state.exists():
            self.clear_state(keep)
        for link, _ in self.links:
            link.unlink(missing_ok=True)
        self.unit.unlink(missing_ok=True)
        self.discard_update()
        self.host.reload()
        self.exe.unlink(missing_ok=True)
        if keep and self.state.exists():
            self.write(data, "kept")
        else:
            self.record.unlink()
            try:
                self.root.rmdir()
            except OSError:
                pass

    def clear_state(self, keep: bool) -> None:
        state = self.state
        dbfile = state / "state.sqlite"
        for item in (
            state / "service.lock",
            state / "server.pem",
            dbfile,
            self.backup,
        ):
            if exists(item) and (
                item.is_symlink()
                or not item.is_file()
                or item.stat().st_nlink != 1
                or item.stat().st_uid != os.getuid()
            ):
                raise RuntimeError(
                    "Unsafe state file. Restore regular private files before removal."
                )
        with (state / "service.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if dbfile.exists():
                self.forget(dbfile, keep)
                if not keep:
                    for suffix in ("", "-journal", "-wal", "-shm"):
                        dbfile.with_name(dbfile.name + suffix).unlink(missing_ok=True)
            (state / "server.pem").unlink(missing_ok=True)
            # These may hold the registration made before an update.
            self.backup.unlink(missing_ok=True)
            self.discard_parts()
            sock = state / "control.sock"
            if sock.is_socket():
                sock.unlink()
        (state / "service.lock").unlink()
        if not keep:
            try:
                self.marker.unlink()
                state.rmdir()
            except OSError:
                print("Other files preserved in", state)

    @staticmethod
    def forget(path: Path, keep: bool) -> None:
        """Works for any schema version, such as after an unfinished update."""
        db = sqlite3.connect(path)
        try:
            with db:
                if db.execute("PRAGMA user_version").fetchone()[0] >= 2:
                    db.execute("PRAGMA secure_delete=ON")
                    db.execute("DELETE FROM session")
                    db.execute("UPDATE identity SET fingerprint=NULL")
        except sqlite3.Error:
            if keep:
                raise
        finally:
            db.close()
