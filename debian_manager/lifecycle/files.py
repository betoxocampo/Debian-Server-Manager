"""Durable DSM-owned files and reversible snapshots, independent of the MCP SDK."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, data, mode=0o600, group=None):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if group is not None:
                os.fchown(fd, -1, group)
            os.fchmod(fd, mode)
            os.fsync(fd)
        os.replace(tmp, path)
        sync(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def record(path, data):
    write(path, json.dumps(data, sort_keys=True).encode())


def point(path, target):
    if not target:
        if path.is_symlink():
            path.unlink()
    else:
        temp = path.with_name("." + path.name + ".next")
        temp.unlink(missing_ok=True)
        temp.symlink_to(target)
        os.replace(temp, path)
    sync(path.parent)


@contextmanager
def exclusive(path):
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def safe_dir(path, mode=0o755):
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError(f"untrusted directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or path.resolve() != path
            or info.st_uid != os.geteuid() or info.st_mode & (0o077 if mode == 0o700 else 0o022)):
        raise ValueError(f"untrusted directory: {path}")


class Layout:
    def __init__(self, root=Path("/")):
        self.root = root
        self.base = root / "opt/debian-server-manager"
        self.current = self.base / "current"
        self.releases = self.base / "releases"
        self.etc = root / "etc/debian-server-manager"
        self.config = self.etc / "config.toml"
        self.units = root / "etc/systemd/system"
        self.commands = root / "usr/local/sbin"
        self.state = root / "var/lib/debian-server-manager"
        self.control = self.state / "installation"
        self.pending = self.control / "pending.json"
        self.installed = self.control / "active.json"
        self.highest = self.control / "highest.json"
        self.snapshots = root / "var/backups/debian-server-manager/updates"
        self.run = root / "run/debian-server-manager"

    def prepare(self):
        for directory in (self.base, self.releases, self.etc, self.units, self.commands, self.state, self.run):
            safe_dir(directory)
        safe_dir(self.snapshots.parent)
        for directory in (self.control, self.snapshots, self.etc / "trust"):
            safe_dir(directory, 0o700)

    def active(self):
        return json.loads(self.installed.read_bytes()) if self.installed.exists() else {}

    def target(self, name):
        if Path(name).name != name or not name or name.startswith("."):
            raise ValueError("bad managed name")
        if name == "config.toml":
            return self.config
        if name == "active.json":
            return self.installed
        if name in {"dsm", "dsm-admin"}:
            return self.commands / name
        if name.startswith(("dsm-", "debian-mcp.")) and name.endswith((".service", ".socket", ".timer")):
            return self.units / name
        raise ValueError("unmanaged file")

    def snapshot(self, names, services):
        directory = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=self.snapshots))
        files = {}
        for name in sorted(set(names) | {"active.json", "config.toml"}):
            path = self.target(name)
            if not os.path.lexists(path):
                files[name] = None
                continue
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                    or info.st_size > 2**20 or info.st_mode & 0o022):
                raise ValueError(f"refusing unmanaged file: {name}")
            data = path.read_bytes()
            write(directory / name, data)
            files[name] = [digest(data), stat.S_IMODE(info.st_mode), info.st_gid]
        state = {"files": files, "services": services,
                 "version": self.active().get("version")}
        record(directory / "snapshot.json", state)
        write(directory / "snapshot.sha256", digest((directory / "snapshot.json").read_bytes()).encode())
        sync(self.snapshots)
        self.verify(directory)
        return directory

    def verify(self, directory):
        if directory.parent != self.snapshots or directory.resolve() != directory:
            raise ValueError("invalid snapshot")
        raw = (directory / "snapshot.json").read_bytes()
        if digest(raw) != (directory / "snapshot.sha256").read_text():
            raise ValueError("damaged snapshot metadata")
        data = json.loads(raw)
        if (not {"active.json", "config.toml"}.issubset(data["files"])
                or not set(data["services"]).issubset(data["files"])):
            raise ValueError("invalid snapshot metadata")
        for name, meta in data["files"].items():
            self.target(name)
            if meta and ((directory / name).is_symlink() or digest((directory / name).read_bytes()) != meta[0]):
                raise ValueError("damaged backup")
        return data

    def restore(self, directory):
        state = self.verify(directory)
        for name, meta in state["files"].items():
            path = self.target(name)
            if meta is None:
                path.unlink(missing_ok=True)
                sync(path.parent)
            else:
                write(path, (directory / name).read_bytes(), meta[1], meta[2])
        point(self.current, self.releases / state["version"] if state["version"] else None)
        return state
