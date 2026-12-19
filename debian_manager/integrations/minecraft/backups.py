"""Bounded world archives, staged replacement and recovery."""
from __future__ import annotations

import fcntl
import grp
import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path


from debian_manager.config.runtime import INSTALLED, SETTINGS
from .operations import Config, DEFAULT, status, _run

_ARCHIVE = re.compile(r'^minecraft-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}\.tar\.gz$')


def _archive_path(name: str, config: Config) -> Path:
    if not isinstance(name, str) or not _ARCHIVE.fullmatch(name):
        raise ValueError('invalid backup name')
    return config.backup_dir / name


def backup_verification(name: str, config: Config = DEFAULT) -> dict:
    _archive_path(name, config)
    try:
        with (config.metadata_dir / f'{name}.json').open('rb') as stream:
            entry = json.loads(stream.read(8192))
        return {key: entry[key] for key in ('name', 'size', 'valid', 'verified_at') if key in entry}
    except (OSError, ValueError, TypeError):
        return {'name': name, 'status': 'verification_unavailable'}


def backups(config: Config = DEFAULT) -> dict:
    if INSTALLED and not SETTINGS.minecraft.enabled:
        return {"status": "disabled", "backups": []}
    try:
        paths = sorted(config.metadata_dir.glob('minecraft-*.tar.gz.json'), reverse=True)[:100]
        entries = [backup_verification(path.name[:-5], config) for path in paths if _ARCHIVE.fullmatch(path.name[:-5])]
        return {'backups': entries, 'status': 'ok' if config.metadata_dir.is_dir() else 'catalog_unavailable'}
    except OSError:
        return {'backups': [], 'status': 'catalog_unavailable'}


def publish_backup_verification(name: str, config: Config = DEFAULT) -> dict:
    result = verify_backup(name, config)
    source = _archive_path(name, config)
    info = {
        'name': name, 'valid': result['valid'],
        'verified_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }
    if source.is_file():
        info['size'] = source.stat().st_size
    config.metadata_dir.mkdir(parents=True, mode=0o755, exist_ok=True)
    fd, pending = tempfile.mkstemp(dir=config.metadata_dir)
    try:
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            json.dump(info, stream)
            stream.flush()
            if os.geteuid() == 0 and config == DEFAULT:
                os.fchown(stream.fileno(), 0, grp.getgrnam('dsm-mcp').gr_gid)
                os.fchmod(stream.fileno(), 0o640)
            else:
                os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.replace(pending, config.metadata_dir / f'{name}.json')
    finally:
        Path(pending).unlink(missing_ok=True)
    return result

MAX_WORLD_BYTES = 12 * 1024**3
MIN_FREE_BYTES = 2 * 1024**3
MAX_ENTRIES = 100_000


def _safe_members(archive: tarfile.TarFile, *, deadline: float | None = None):
    seen = set()
    size = 0
    for member in archive:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("archive_timeout")
        size += member.size
        if (size > MAX_WORLD_BYTES or member.size < 0 or len(seen) >= MAX_ENTRIES
                or len(member.name) > 512 or member.issparse()):
            raise ValueError("archive limits exceeded")
        path = Path(member.name)
        if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != 'server':
            raise ValueError('unsafe archive path')
        if path in seen or len(path.parts) > 40:
            raise ValueError("duplicate or nested archive path")
        seen.add(path)
        if not (member.isfile() or member.isdir()):
            raise ValueError('archive contains unsupported entry')
        yield member


def verify_backup(name: str, config: Config = DEFAULT) -> dict:
    deadline = time.monotonic() + 300
    path = _archive_path(name, config)
    try:
        if path.is_symlink() or path.with_suffix(path.suffix + '.sha256').is_symlink():
            raise ValueError('backup or checksum is a symlink')
        checksum = Path(str(path) + '.sha256')
        if not path.is_file() or path.stat().st_size > MAX_WORLD_BYTES or not checksum.is_file() or checksum.stat().st_size > 128:
            raise ValueError('invalid backup files')
        expected = checksum.read_text(encoding='ascii').strip()
        if not re.fullmatch(r'[0-9a-f]{64}', expected):
            raise ValueError('invalid checksum file')
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                if time.monotonic() > deadline:
                    raise TimeoutError("checksum_timeout")
                digest.update(block)
        if digest.hexdigest() != expected:
            raise ValueError('checksum mismatch')
        with tarfile.open(path, 'r:gz') as archive:
            count = sum(1 for _ in _safe_members(archive, deadline=deadline))
        if not count:
            raise ValueError('empty archive')
        return {'name': name, 'valid': True, 'sha256': expected, 'entries': count}
    except (OSError, ValueError, tarfile.TarError, EOFError) as exc:
        return {'name': name, 'valid': False, 'error': str(exc)}


def _level_name(config: Config) -> str:
    props = config.server_dir / "server.properties"
    with os.fdopen(os.open(props, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("invalid server properties")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("invalid server properties")
    levels = [line.partition("=")[2].strip() for line in raw.decode().splitlines()
              if line.startswith("level-name=")]
    if len(levels) > 1:
        raise ValueError("ambiguous level-name")
    world = levels[0] if levels else "world"
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}', world):
        raise ValueError('unsupported level-name')
    return world


def create_backup(config: Config = DEFAULT) -> dict:
    """Archive world data after a validated clean service stop."""
    config.backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (config.backup_dir / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = status(config)
        if (current.get('active_state') != 'inactive' or current.get('main_pid') != 0
                or current.get("error") or current.get("result", "success") != "success" or restore_marker(config).exists()):
            raise RuntimeError('stop Minecraft cleanly before making a world backup')
        world = _level_name(config)
        _check_live_worlds(config.server_dir, (world, f'{world}_nether', f'{world}_the_end'))
        worlds = [
            config.server_dir / name
            for name in (world, f'{world}_nether', f'{world}_the_end')
            if (config.server_dir / name).is_dir()
        ]
        if not worlds or worlds[0].name != world or not (worlds[0] / 'level.dat').is_file():
            raise ValueError('world directory or level.dat is missing')

        size = entries = 0
        budget = min(MAX_WORLD_BYTES, shutil.disk_usage(config.backup_dir).free - MIN_FREE_BYTES)
        deadline = time.monotonic() + 600

        def check(info):
            nonlocal size, entries
            size += info.size + 1024
            entries += 1
            if size > budget or entries > MAX_ENTRIES or time.monotonic() > deadline:
                raise ValueError("backup limits exceeded")
            if not (info.isfile() or info.isdir()):
                raise ValueError('world contains a symlink or unsupported file')
            if info.name.endswith('/session.lock'):
                return None
            return info

        name = 'minecraft-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + os.urandom(4).hex() + '.tar.gz'
        path = _archive_path(name, config)
        checksum = Path(str(path) + '.sha256')
        created = []
        try:
            if (config.metadata_dir / f'{name}.json').exists():
                raise FileExistsError("catalog collision")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created.append(path)
            with os.fdopen(fd, 'wb') as stream:
                with tarfile.open(fileobj=stream, mode='w:gz', compresslevel=3) as archive:
                    for directory in worlds:
                        archive.add(directory, arcname=f'server/{directory.name}', recursive=True, filter=check)
                stream.flush()
                os.fsync(stream.fileno())
            after = status(config)
            if (
                after.get('active_state') != 'inactive' or after.get('main_pid') != 0
                or after.get('invocation') != current.get('invocation') or after.get('start') != current.get('start')
            ):
                raise RuntimeError('Minecraft started during backup')
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            fd = os.open(checksum, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created.append(checksum)
            with os.fdopen(fd, 'w', encoding='ascii') as stream:
                stream.write(digest + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(config.backup_dir)
            created.append(config.metadata_dir / f'{name}.json')
            result = publish_backup_verification(name, config)
            if not result['valid']:
                raise RuntimeError('backup verification failed')
            return result
        except Exception:
            for item in reversed(created):
                item.unlink(missing_ok=True)
            raise

def _extract_verified_backup(name: str, target: Path, config: Config, *, worlds: tuple[str, ...] = ()) -> dict:
    verification = verify_backup(name, config)
    if not verification["valid"]:
        raise ValueError("backup verification failed")
    target.mkdir(mode=0o700, exist_ok=False)
    try:
        with tarfile.open(_archive_path(name, config), "r:gz") as archive:
            deadline = time.monotonic() + 300
            budget = shutil.disk_usage(target).free - MIN_FREE_BYTES

            def bounded_members():
                nonlocal budget
                for member in _safe_members(archive, deadline=deadline):
                    parts = Path(member.name).parts
                    # GNU tar includes the enclosing directory in OneDrive archives.
                    if worlds and parts == ("server",) and member.isdir():
                        continue
                    if worlds and (len(parts) < 2 or parts[1] not in worlds):
                        raise ValueError("unexpected world")
                    budget -= member.size + 4096
                    if budget < 0:
                        raise ValueError("insufficient storage")
                    yield member

            archive.extractall(target, members=bounded_members(), filter="data")
        return verification
    except Exception:
        shutil.rmtree(target)
        raise


def prepare_restore(name: str, destination: str, config: Config = DEFAULT) -> dict:
    target = Path(destination).absolute()
    for protected in (config.server_dir.resolve(), config.backup_dir.resolve()):
        resolved = target.resolve()
        if resolved == protected or resolved in protected.parents or protected in resolved.parents:
            raise ValueError("restore destination overlaps live server or backup directory")
    _extract_verified_backup(name, target, config)
    return {"name": name, "prepared_at": str(target / "server"), "active_server_changed": False}


def _check_live_worlds(server_dir: Path, names: tuple[str, ...]) -> None:
    for name in names:
        path = server_dir / name
        if path.is_symlink() or path.exists() and not path.is_dir():
            raise ValueError("live world path is not an ordinary directory")


def _replace_worlds(config: Config, staged: Path, previous: Path, names: tuple[str, ...]) -> None:
    _check_live_worlds(config.server_dir, names)
    moved = []
    installed = []
    try:
        for name in names:
            live = config.server_dir / name
            if live.exists():
                live.rename(previous / name)
                moved.append(name)
        for source in staged.iterdir():
            source.rename(config.server_dir / source.name)
            installed.append(source.name)
    except BaseException:
        for name in reversed(installed):
            (config.server_dir / name).rename(staged / name)
        for name in reversed(moved):
            (previous / name).rename(config.server_dir / name)
        raise


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def restore_marker(config: Config = DEFAULT) -> Path:
    return config.backup_dir / ".restore-in-progress"


def _stage_worlds(name: str, target: Path, config: Config) -> tuple[tuple[str, ...], dict]:
    world = _level_name(config)
    names = (world, f"{world}_nether", f"{world}_the_end")
    _check_live_worlds(config.server_dir, names)
    verified = _extract_verified_backup(name, target, config, worlds=names)
    staged = target / "server"
    if (not (staged / world / "level.dat").is_file()
            or not (staged / world / "level.dat").stat().st_size
            or any(not item.is_dir() for item in staged.iterdir())
            or any((config.server_dir / item).exists() and not (staged / item).is_dir() for item in names)):
        raise ValueError("incomplete world layout")
    return names, verified


def test_restore(name: str, config: Config = DEFAULT) -> dict:
    """Disposable extraction using the same validation as the live swap."""
    _archive_path(name, config)
    with tempfile.TemporaryDirectory(prefix="drill-", dir=config.backup_dir) as temp:
        _, verified = _stage_worlds(name, Path(temp) / "incoming", config)
        return {"status": "isolated_restore_verified", "name": name, "entries": verified["entries"],
                "active_server_changed": False, "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


class RestoreBlocked(RuntimeError):
    """Preflight failure before the service is touched."""


def _mount_id(path: Path) -> str | None:
    # Separate systemd bind mounts can report the same st_dev but reject rename(2).
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
            if line.startswith("mnt_id:"):
                return line.partition(":")[2].strip()
        return None
    finally:
        os.close(fd)


def restore_world(name: str, service_action: Callable[[str], None], config: Config = DEFAULT,
                  *, before_stop: Callable[[], None] | None = None,
                  progress: Callable = lambda phase, checkpoint=None: None) -> dict:
    """A durable marker prevents Paper from booting into a partially replaced world."""
    _archive_path(name, config)
    marker = restore_marker(config)
    if marker.exists():
        raise RuntimeError("restore_recovery_required")
    if config == DEFAULT:
        guard = Path(f"/etc/systemd/system/{config.service}.d/70-dsm-restore-guard.conf")
        loaded = _run("/usr/bin/systemctl", "show", config.service, "-p", "DropInPaths", "--value")
        if (loaded.returncode or str(guard) not in loaded.stdout.split()
                or f"ConditionPathExists=!{marker}" not in guard.read_text().splitlines()):
            raise RestoreBlocked("restore_guard_unavailable")
    mount = _mount_id(config.backup_dir)
    if not mount or mount != _mount_id(config.server_dir):
        raise RestoreBlocked("separate_mounts_use_owner_console")
    if config.backup_dir.stat().st_dev != config.server_dir.stat().st_dev:
        raise ValueError("backup and world paths must share a filesystem for atomic renames")
    recovery = Path(tempfile.mkdtemp(prefix="restore-", dir=config.backup_dir))
    staged = recovery / "incoming" / "server"
    previous = recovery / "previous"
    try:
        progress("staging")
        names, _ = _stage_worlds(name, staged.parent, config)
        owner = config.server_dir.stat()
        for world_directory in staged.iterdir():
            world_directory.chmod(0o700)
        for directory, folders, files in os.walk(staged, topdown=False):
            for folder in folders:
                os.chown(Path(directory) / folder, owner.st_uid, owner.st_gid, follow_symlinks=False)
            for child in files:
                item = Path(directory) / child
                os.chown(item, owner.st_uid, owner.st_gid, follow_symlinks=False)
                with item.open("rb") as stream:
                    os.fsync(stream.fileno())
            _sync_directory(Path(directory))
        previous.mkdir(0o700)
        before = status(config)
        if before.get("active_state") not in {"active", "inactive"} or before.get("error"):
            raise RuntimeError("Paper must be active or cleanly stopped")
        was_running = before["active_state"] == "active"
        if before_stop:
            before_stop()
        progress("prepared", {"previous_world": str(previous), "initial_paper": before["active_state"]})
    except BaseException:
        shutil.rmtree(recovery)
        raise

    # Keep both trees and the manifest on every ambiguous exit, including a failed rollback.
    manifest = recovery / "manifest.json"
    with manifest.open("x", encoding="ascii") as stream:
        json.dump({"recovery": recovery.name, "archive": name, "worlds": names,
                   "original": _world_ids(config.server_dir, names), "incoming": _world_ids(staged, names),
                   "was_running": was_running}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    _sync_directory(staged.parent)
    _sync_directory(recovery)
    os.link(manifest, marker)
    _sync_directory(config.backup_dir)
    if was_running:
        progress("stopping")
        service_action("stop")
    stopped = status(config)
    if (stopped.get("active_state") != "inactive" or stopped.get("main_pid") != 0
            or stopped.get("error") or stopped.get("result", "success") != "success"
            or _level_name(config) != names[0]):
        raise RuntimeError("Paper is not cleanly stopped")
    progress("swapping")
    _replace_worlds(config, staged, previous, names)
    for directory in (previous, staged, config.server_dir):
        _sync_directory(directory)
    progress("swapped")
    marker.unlink()
    _sync_directory(config.backup_dir)
    if was_running:
        progress("starting")
        service_action("start")
    return {
        "status": "restored", "name": name, "previous_world": str(previous),
        "paper_start_requested": was_running,
    }


def _world_ids(root: Path, names: tuple[str, ...]) -> dict:
    _check_live_worlds(root, names)
    return {name: (root / name).lstat().st_ino for name in names if (root / name).exists()}


def recover_previous(config: Config = DEFAULT, *, apply: bool = False) -> dict:
    """Console only. Move known trees back without deleting or overwriting either generation."""
    marker = restore_marker(config)
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 4096:
        raise ValueError("no_valid_recovery_marker")
    record = json.loads(marker.read_bytes())
    world = _level_name(config)
    names = (world, f"{world}_nether", f"{world}_the_end")
    if (not isinstance(record, dict) or not isinstance(record.get("recovery"), str)
            or not re.fullmatch(r"restore-[a-z0-9_]{8}", record["recovery"])
            or record.get("worlds") != list(names)):
        raise ValueError("invalid_recovery_manifest")
    recovery = config.backup_dir / record["recovery"]
    previous, withdrawn = recovery / "previous", recovery / "withdrawn"
    if (recovery.is_symlink() or previous.is_symlink() or withdrawn.is_symlink()
            or not marker.samefile(recovery / "manifest.json")):
        raise ValueError("invalid_recovery_directory")
    old, incoming = record.get("original"), record.get("incoming")
    if not all(isinstance(ids, dict) and world in ids and set(ids) <= set(names)
               and all(type(i) is int and i > 0 for i in ids.values()) for ids in (old, incoming)):
        raise ValueError("invalid_world_identity")
    live = _world_ids(config.server_dir, names)
    saved = _world_ids(previous, names)
    parked = _world_ids(withdrawn, names)
    moves = []
    for name in names:
        if name in live and live[name] == incoming.get(name):
            if name in parked:
                raise ValueError("duplicate_incoming_world")
            moves.append((config.server_dir / name, withdrawn / name))
        elif name in live and live[name] != old.get(name):
            raise ValueError("unknown_live_world")
        if name in saved and saved[name] != old.get(name):
            raise ValueError("unknown_previous_world")
        if name in old:
            if name in saved:
                if live.get(name) == old[name]:
                    raise ValueError("duplicate_previous_world")
                moves.append((previous / name, config.server_dir / name))
            elif live.get(name) != old[name]:
                raise ValueError("missing_previous_world")
    original = (previous if world in saved else config.server_dir) / world / "level.dat"
    if original.is_symlink() or not original.is_file() or not original.stat().st_size:
        raise ValueError("missing_previous_level")
    current = status(config)
    if current.get("error") or current.get("active_state") != "inactive" or current.get("main_pid") != 0:
        raise RuntimeError("stop_paper_before_recovery")
    if apply:
        withdrawn.mkdir(mode=0o700, exist_ok=True)
        _sync_directory(recovery)
        for source, destination in moves:
            if destination.exists() or destination.is_symlink():
                raise ValueError("refusing_to_overwrite")
            source.rename(destination)
            _sync_directory(source.parent)
            _sync_directory(destination.parent)
        if _world_ids(config.server_dir, names) != old:
            raise RuntimeError("recovery_incomplete")
        marker.unlink()
        _sync_directory(config.backup_dir)
    return {"status": "rolled_back" if apply else "preview", "moves": len(moves),
            "recovery": recovery.name, "paper": "inactive", "was_running": record.get("was_running")}


