"""Prepare inactive trees, snapshot affected files, then switch or compensate."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import tempfile

from debian_manager.config.settings import load, parse
from .files import digest, exclusive, point, record, sync, write
from .host import RUNTIME, render
from .migrations import legacy, migrate_state
from .releases import files, number, source_version


def source_hashes(root):
    return {name: digest((root / name).read_bytes()) for name in files(root)}


def verify_file(path, expected):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o022 or info.st_size > 2**20
            or digest(path.read_bytes()) != expected):
        raise ValueError(f"managed file changed locally: {path.name}")


class Manager:
    def __init__(self, layout, host):
        self.fs = layout
        self.host = host

    @contextmanager
    def deployment_lock(self):
        self.fs.prepare()
        with exclusive(self.fs.run / "update.lock"):
            yield

    def administrative_lock(self):
        return exclusive(self.fs.run / "admin.lock")

    @contextmanager
    def lock(self):
        with self.deployment_lock(), self.administrative_lock():
            yield

    def highest(self):
        active = self.fs.active().get("version", "0.0.0")
        if not self.fs.highest.exists():
            return active
        retained = json.loads(self.fs.highest.read_bytes())["version"]
        return max(active, retained, key=number)

    def verify_release(self, installed):
        version = installed["version"]
        number(version)
        root = self.fs.releases / version
        if root.resolve() != root or not root.is_dir() or source_version(root) != version:
            raise ValueError("missing or invalid release")
        expected = installed["source"]
        if not expected or set(files(root)) != set(expected):
            raise ValueError("release inventory changed")
        for name, checksum in expected.items():
            verify_file(root / name, checksum)

    def verify_restore(self, directory):
        state = self.fs.verify(directory)
        if state["version"]:
            previous = json.loads((directory / "active.json").read_bytes())
            if state["version"] != previous["version"]:
                raise ValueError("inconsistent rollback version")
            self.verify_release(previous)
            self.host.verify_environment(self.fs.releases / previous["version"])
            verify_file(directory / "config.toml", previous["settings"])
            for name, checksum in previous["managed"].items():
                verify_file(directory / name, checksum)
        return state

    def require_idle_transaction(self):
        if self.fs.pending.exists():
            command = "sudo dsm recover"
            if not os.access(self.fs.target("dsm"), os.X_OK):
                command = f"sudo /usr/bin/python3 -I -B {self.fs.base}/rescue/dsm.py recover"
            raise ValueError(f"interrupted transaction: use {command}")

    def check(self):
        self.require_idle_transaction()
        old = self.fs.active()
        if old:
            number(old["version"])
            if not self.fs.current.is_symlink() or self.fs.current.resolve() != self.fs.releases / old["version"]:
                raise ValueError("active version mismatch")
            self.verify_release(old)
            for name, expected in old["managed"].items():
                verify_file(self.fs.target(name), expected)
            verify_file(self.fs.config, old["settings"])
        return old

    def backup(self):
        active = self.check()
        if not active:
            raise ValueError("no managed installation")
        names = active["managed"]
        return self.fs.snapshot(names, self.host.services(names))

    def stage(self, source, version):
        target = self.fs.releases / version
        if os.path.lexists(target):
            if (not target.is_dir() or target.is_symlink() or self.fs.current.resolve() == target
                    or target.stat().st_uid != os.geteuid() or target.stat().st_mode & 0o022):
                raise ValueError("unsafe release directory")
            marker = target / ".dsm-stage"
            incomplete = (marker.is_file() and not marker.is_symlink() and marker.read_bytes() == b"preparing")
            readopting = (not self.fs.installed.exists() and self.highest() == version
                          and source_hashes(target) == source_hashes(source))
            if not incomplete and not readopting:
                raise ValueError("release already exists; inspect it before retrying")
            # Never recursively erase an existing tree during an automatic retry.
            saved = Path(tempfile.mkdtemp(dir=self.fs.releases, prefix=".retained-"))
            target.rename(saved / version)
            sync(saved)
            sync(self.fs.releases)
        # Publish only marked directories. Build the venv at its final path so
        # generated scripts never point at the temporary directory.
        staging = Path(tempfile.mkdtemp(dir=self.fs.releases, prefix=".preparing-"))
        staging.chmod(0o755)
        write(staging / ".dsm-stage", b"preparing")
        staging.rename(target)
        sync(self.fs.releases)
        for name in files(source):
            src = source / name
            dst = target / name
            if src.is_symlink() or not src.is_file() or src.stat().st_size > 2**20:
                raise ValueError("unexpected release file")
            dst.parent.mkdir(parents=True, exist_ok=True)
            write(dst, src.read_bytes(), 0o644)
        self.host.build(target)
        sync(target)
        sync(self.fs.releases)
        return target

    def apply(self, source, cfg, raw, *, adopting=False, configure=False):
        old = self.check()
        if parse(raw.decode()) != cfg:
            raise ValueError("configuration differs from validated input")
        version = source_version(source)
        if not old and number(version) < number(self.highest()):
            raise ValueError("refusing old release")
        if legacy(self.fs) != adopting:
            raise ValueError("legacy DSM requires explicit adoption")
        if not old and os.path.lexists(self.fs.current):
            raise ValueError("unexpected current pointer")
        if old and not configure and number(version) <= number(self.highest()):
            if version == old["version"]:
                return "already installed"
            raise ValueError("refusing old release")
        if configure and (not old or version != old["version"]):
            raise ValueError("configure requires the active version")
        self.host.preflight(cfg)
        units = render(source, cfg)
        owned = old.get("managed", {})
        names = set(owned) | set(units)
        for name in names - set(owned):
            if os.path.lexists(self.fs.target(name)) and (not adopting or name in {"dsm", "dsm-recover.service"}):
                raise ValueError(f"unmanaged file conflict: {name}")
        if not old and self.fs.config.exists():
            raise ValueError("existing configuration requires review")
        if old and not configure and digest(raw) != old["settings"]:
            raise ValueError("an update cannot replace local settings")
        if old and old["settings"] == digest(raw) and configure:
            return "unchanged"
        expected = source_hashes(source)
        if configure and expected != old["source"]:
            raise ValueError("configure must use the installed source")
        active_cfg = load(self.fs.config, uid=os.geteuid()) if old else cfg
        self.host.idle(active_cfg)
        target = self.fs.current.resolve() if configure else self.stage(source, version)
        if source_hashes(target) != expected or render(target, cfg) != units:
            raise ValueError("release changed during preparation")
        if self.check() != old:
            raise ValueError("installation changed during preparation")
        if not configure:
            self.host.idle(active_cfg)
        before = self.host.services(names)
        if old and not before.get("debian-mcp.socket", [True, True])[1]:
            raise ValueError("review inactive MCP socket before updating")
        data_schema = migrate_state(self.fs)
        snapshot = self.fs.snapshot(names, before)
        group = self.host.provision(cfg)
        managed = {name: digest(data) for name, data in units.items()}
        changed = {name for name in names if managed.get(name) != owned.get(name)}
        if not configure:
            changed.update(RUNTIME)
        else:
            original = load(self.fs.config, uid=os.geteuid())
            if (original.server, original.minecraft, original.integrations, original.codex) != (
                    cfg.server, cfg.minecraft, cfg.integrations, cfg.codex):
                changed.update(RUNTIME)
        # The rescue interpreter and previous tree stay available if activation fails.
        rescue = self.fs.base / "rescue"
        point(rescue, self.fs.current.resolve() if old else target)
        record(self.fs.pending, {"snapshot": snapshot.name, "target": version})
        try:
            self.host.deactivate(names - set(units), before)
            for name in names - set(units):
                self.fs.target(name).unlink()
                sync(self.fs.target(name).parent)
            for name, data in units.items():
                if managed[name] != owned.get(name):
                    write(self.fs.target(name), data, 0o755 if name in {"dsm", "dsm-admin"} else 0o644)
            if digest(raw) != old.get("settings"):
                write(self.fs.config, raw, 0o640, group)
            point(self.fs.current, target)
            record(self.fs.installed, {"version": version, "settings": digest(raw),
                                       "data_schema": data_schema, "managed": managed, "source": expected,
                                       "rollback": snapshot.name if old or adopting else None})
            self.host.activate(units, before, changed.intersection(units), set(units) - set(owned))
            # Removing pending commits both the version and its implicit downgrade floor.
            self.fs.pending.unlink()
            sync(self.fs.control)
        except BaseException:
            self.recover()
            raise
        (target / ".dsm-stage").unlink(missing_ok=True)
        sync(target)
        return "activated " + version

    def recover(self, boot=False):
        if not self.fs.pending.exists():
            return "no interrupted transaction"
        plan = json.loads(self.fs.pending.read_bytes())
        directory = self.fs.snapshots / plan["snapshot"]
        self.verify_restore(directory)
        state = self.fs.restore(directory)
        self.host.recover(state["services"], boot)
        if state["version"] and not boot:
            self.host.health()
        self.fs.pending.unlink()
        sync(self.fs.control)
        return "restored " + (state["version"] or "previous installation")

    def rollback(self):
        old = self.check()
        if not old.get("rollback"):
            raise ValueError("no previous release or configuration")
        previous = self.verify_restore(self.fs.snapshots / old["rollback"])
        for name in previous["files"]:
            if name not in old["managed"] and name not in {"active.json", "config.toml"}:
                if os.path.lexists(self.fs.target(name)):
                    raise ValueError("rollback conflicts with an unmanaged file: " + name)
        self.host.idle(load(self.fs.config, uid=os.geteuid()))
        self.backup()
        record(self.fs.highest, {"version": self.highest()})
        point(self.fs.base / "rescue", self.fs.current.resolve())
        record(self.fs.pending, {"snapshot": old["rollback"]})
        return self.recover()
