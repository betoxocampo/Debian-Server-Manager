"""Local worker for verified OneDrive archives and read-only access to the previous layout."""

from __future__ import annotations

import argparse
import fcntl
import grp
import gzip
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zlib
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo


def recovery_guide(module: Path) -> Path:
    """Use the adjacent installed guide or the project's documentation."""
    guide = module.with_name("RECUPERACION-ONEDRIVE.md")
    if guide.parent.name == "deploy" and not guide.exists():
        return guide.parent.parent / "docs" / guide.name
    return guide


GUIDE = recovery_guide(Path(__file__))
RCLONE = "/usr/local/bin/rclone"
CONFIG = Path("/etc/dsm-backup/rclone.conf")
STATUS = Path("/var/lib/debian-server-manager/backup-external.json")
WORK = Path("/var/cache/dsm-backup")
RUN = Path("/run/dsm-backup")
LEGACY = Path("/var/backups/minecraft")
MC_CATALOG = Path("/var/lib/debian-server-manager/backups")
ADMIN_LOCK = Path("/run/debian-server-manager/admin.lock")
RESTART = RUN / "restart-minecraft"
NAMESPACE = "dsm-v2"
LEGACY_NAMESPACE = "dsm-v1"
SYSTEMCTL = "/usr/bin/systemctl"
MANIFEST = "verified.json"
PUBLIC_TARGETS = {"minecraft": "Minecraft", "debian": "Sistema Debian", "recovery": "Recuperación"}
CATEGORIES = (*PUBLIC_TARGETS, "access")
LEGACY_TARGETS = {"minecraft": "dsm-minecraft", "debian": "dsm-debian", "recovery": "dsm-recovery"}
MINECRAFT = Path("/opt/minecraft/server")
LOCAL_ZONE = ZoneInfo("UTC")
DAILY_START = time(4, 20)
MAX_OCCUPANCY_DELAY = timedelta(hours=6)
NAME = re.compile(r"(?P<kind>minecraft|minecraft-full|debian|recovery|access)-(?P<stamp>\d{8}T\d{6}Z)-[a-f0-9]{8}")
FILE = re.compile(r"(?:minecraft(?:-full)?|debian|recovery|access)-\d{8}T\d{6}Z-[a-f0-9]{8}\.(?:tar\.gz(?:\.sha256)?|md)")
HASH = re.compile(r"[a-f0-9]{64}")
LIMIT = 65536
MIN_REMOTE_COPIES = 2
MAX_GENERATIONS = 100
GIB = 1024**3


def local_settings(path, owner=0):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_mode & 0o022 or meta.st_uid != owner
                or meta.st_size > 8192):
            raise ValueError("unsafe backup settings")
        values = tomllib.load(stream)
    keys = {"namespace", "legacy_namespace", "timezone", "remote", "minecraft", "backups", "rclone"}
    values.setdefault("remote_folder", "DSM Backups")
    keys.add("remote_folder")
    if set(values) != keys or not all(type(v) is str for v in values.values()):
        raise ValueError("review settings for the external worker")
    for name in ("namespace", "legacy_namespace", "remote"):
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}", values[name]):
            raise ValueError(name)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,79}", values["remote_folder"]) or (
            values["remote_folder"].endswith((" ", "."))):
        raise ValueError("remote_folder")
    if values["namespace"] == values["legacy_namespace"]:
        raise ValueError("overlapping namespaces")
    if values["rclone"] not in ("/usr/bin/rclone", "/usr/local/bin/rclone"):
        raise ValueError("unexpected rclone")
    for name in ("minecraft", "backups"):
        directory = Path(values[name])
        if (len(directory.parts) < 3 or directory.parts[1] not in {"opt", "srv", "var", "mnt"}
                or directory.resolve() != directory):
            raise ValueError(name)
    ZoneInfo(values["timezone"])
    return values


REMOTE = "onedrive"
REMOTE_FOLDER = "DSM Backups"
if Path(__file__).resolve().parent in (Path("/opt/dsm-backup"), Path("/opt/dsm-backup-reader")):
    options = local_settings(Path("/etc/dsm-backup/settings.toml"))
    NAMESPACE, LEGACY_NAMESPACE = options["namespace"], options["legacy_namespace"]
    REMOTE_FOLDER = options["remote_folder"]
    REMOTE, RCLONE = options["remote"], options["rclone"]
    LOCAL_ZONE = ZoneInfo(options["timezone"])
    MINECRAFT, LEGACY = Path(options["minecraft"]), Path(options["backups"])


class BackupError(Exception):
    pass


def time_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def rclone_args(*args: str) -> list[str]:
    cmd = [RCLONE, "--config", str(CONFIG), "--ask-password=false"]
    passfile = CONFIG.parent / "rclone.pass"
    if passfile.exists():
        cmd += ["--password-command", "/usr/bin/cat " + str(passfile)]
    return [*cmd, "--contimeout", "15s", "--timeout", "45s", "--retries", "2", "--low-level-retries", "3",
            "--bwlimit", "3M", "--transfers", "1", "--checkers", "2", *args]


def command(argv: list[str], stage: str, timeout: int = 120, *, data: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise BackupError(stage) from None
    if result.returncode:
        raise BackupError(stage)
    return result.stdout


def remote(*args: str, stage: str, timeout: int = 120, data: bytes | None = None) -> bytes:
    return command(rclone_args(*args), stage, timeout, data=data)


def destination(category: str, generation: str = "", name: str = "", *, legacy: bool = False) -> str:
    if legacy:
        base = f"{LEGACY_TARGETS[category]}:{LEGACY_NAMESPACE}"
    elif category == "access":
        base = f"dsm-recovery:{NAMESPACE}-access"
    else:
        base = f"{REMOTE}:{REMOTE_FOLDER}/{PUBLIC_TARGETS[category]}/{NAMESPACE}"
    return "/".join(item for item in (base, generation, name) if item)


def json_file(path: Path) -> dict:
    try:
        with path.open("rb") as stream:
            data = json.loads(stream.read(LIMIT))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def status_publish(payload: dict) -> None:
    owner_group = grp.getgrnam("dsm-mcp").gr_gid
    with tempfile.NamedTemporaryFile(dir=STATUS.parent, mode="w", encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(payload, handle, ensure_ascii=False)
            handle.flush()
            os.fchown(handle.fileno(), 0, owner_group)
            os.fchmod(handle.fileno(), 0o640)
            os.fsync(handle.fileno())
            os.replace(temp, STATUS)
        finally:
            temp.unlink(missing_ok=True)


def free_space() -> int | None:
    try:
        result = json.loads(remote("about", f"{REMOTE}:", "--json", stage="onedrive_quota"))
        free = result.get("free")
        return free if type(free) is int and free >= 0 else None
    except (BackupError, ValueError, AttributeError):
        return None


@contextmanager
def exclusive(path: Path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError("another_job_running") from None
        yield


def asset(path: Path, digest: str | None = None) -> dict:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not FILE.fullmatch(path.name) or info.st_size <= 0:
        raise BackupError("invalid_local_file")
    if digest is None:
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if not HASH.fullmatch(digest):
        raise BackupError("invalid_local_checksum")
    return {"name": path.name, "size": info.st_size, "sha256": digest}


def stream_remote(category: str, generation: str, item: dict, sink=None, *, legacy: bool = False) -> None:
    path = destination(category, generation, item["name"], legacy=legacy)
    digest = hashlib.sha256()
    size = 0
    with subprocess.Popen(rclone_args("cat", path), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            for block in iter(lambda: process.stdout.read(1024 * 1024), b""):
                size += len(block)
                if size > item["size"]:
                    raise BackupError("remote_size_mismatch")
                digest.update(block)
                if sink is not None:
                    sink.write(block)
            if process.wait(timeout=20):
                raise BackupError("remote_read")
        except BaseException:
            process.kill()
            raise
    if size != item["size"] or digest.hexdigest() != item["sha256"]:
        raise BackupError("remote_checksum_mismatch")


def allowed_generation(category: str, generation: str) -> bool:
    match = NAME.fullmatch(generation)
    return bool(match and (match["kind"] == category or category == "minecraft" and match["kind"] == "minecraft-full"))


def valid_manifest(category: str, generation: str, record: dict, *, legacy: bool = False) -> bool:
    namespace = LEGACY_NAMESPACE if legacy else NAMESPACE
    if not allowed_generation(category, generation) or record.get("verified") is not True or (
        record.get("format"), record.get("category"), record.get("generation")
    ) != (namespace, category, generation):
        return False
    rows = record.get("files")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2 or not all(isinstance(row, dict) for row in rows):
        return False
    endings = (".md",) if category == "recovery" else (".tar.gz", ".tar.gz.sha256")
    if legacy and len(rows) == 1:
        endings = endings[:1]
    expected = [generation + ending for ending in endings]
    return len(rows) == len(expected) and all(
        isinstance(row.get("name"), str) and row["name"] in expected
        and type(row.get("size")) is int and 0 < row["size"] < 100 * GIB
        and isinstance(row.get("sha256"), str) and HASH.fullmatch(row["sha256"]) for row in rows
    ) and len({row["name"] for row in rows}) == len(rows)


def load_manifest(category: str, generation: str, *, legacy: bool = False) -> dict | None:
    if not allowed_generation(category, generation):
        return None
    try:
        raw = remote("cat", destination(category, generation, MANIFEST, legacy=legacy), "--count", str(LIMIT + 1), stage="remote_manifest")
        if len(raw) > LIMIT:
            return None
        record = json.loads(raw)
        return record if isinstance(record, dict) and valid_manifest(category, generation, record, legacy=legacy) else None
    except (BackupError, ValueError, TypeError):
        return None


def upload(category: str, generation: str, files: list[tuple[Path, dict]], *, world_only: bool = False) -> dict:
    manifest = {"format": NAMESPACE, "category": category, "generation": generation,
                "verified": True, "verified_at": time_now(), "world_only": world_only,
                "files": [item for _, item in files]}
    if not valid_manifest(category, generation, manifest):
        raise BackupError("invalid_manifest")
    old = load_manifest(category, generation)
    if old and old["files"] != manifest["files"]:
        raise BackupError("immutable_generation_conflict")
    if not old:
        for path, item in files:
            remote("copyto", str(path), destination(category, generation, item["name"]), "--immutable",
                   stage="remote_copy", timeout=3600)
    for _, item in files:
        stream_remote(category, generation, item)
    if not old:
        manifest["verified_at"] = time_now()
        remote("rcat", destination(category, generation, MANIFEST), stage="publish_verified_manifest",
               data=json.dumps(manifest).encode())
    stored = load_manifest(category, generation)
    if not stored or stored["files"] != manifest["files"]:
        raise BackupError("manifest_verification")
    return stored


def manifests(category: str) -> list[dict]:
    prefix = destination(category)
    raw = remote("lsf", prefix, "--dirs-only", "--max-depth", "1", stage="list_owned_generations")
    entries = [line.rstrip("/") for line in raw.decode("utf-8").splitlines() if line.endswith("/")]
    if len(entries) > MAX_GENERATIONS:
        raise BackupError("too_many_remote_generations")
    records = [record for name in entries if (record := load_manifest(category, name))]
    return sorted(records, key=lambda record: generation_order(record["generation"]), reverse=True)


def generation_order(name: str) -> tuple[str, str]:
    return NAME.fullmatch(name)["stamp"], name


def prune(category: str, latest: dict) -> tuple[list[dict], str]:
    records = manifests(category)
    if len(records) < MIN_REMOTE_COPIES or latest["generation"] not in {row["generation"] for row in records}:
        return records[:MIN_REMOTE_COPIES], "deferred"
    keep = []
    for record in records:
        try:
            if record["generation"] != latest["generation"]:
                for item in record["files"]:
                    stream_remote(category, record["generation"], item)
        except BackupError as error:
            if str(error) in {"remote_checksum_mismatch", "remote_size_mismatch"}:
                continue
            return keep, "retention_verification_failed"
        keep.append(record)
        if len(keep) == MIN_REMOTE_COPIES:
            break
    if len(keep) < MIN_REMOTE_COPIES:
        return keep, "deferred"
    for old in records:
        if old in keep:
            continue
        generation = old["generation"]
        # Remove the marker first: an interrupted cleanup never advertises a partial copy as recoverable.
        try:
            remote("deletefile", destination(category, generation, MANIFEST), stage="retire_manifest")
            for item in old["files"]:
                remote("deletefile", destination(category, generation, item["name"]), stage="retire_owned_file")
        except BackupError:
            return keep, "retention_cleanup_failed"
        try:
            remote("rmdir", destination(category, generation), stage="retire_empty_directory")
        except BackupError:
            return keep, "foreign_or_remaining_files_preserved"
    return keep, "ok"


WORLD_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}")
WORLD_ENTRIES = {
    "level.dat", "level.dat_old", "uid.dat", "paper-world.yml", "region", "entities", "poi", "data",
    "datapacks", "dimensions", "players", "playerdata", "advancements", "stats", "DIM-1", "DIM1",
}
PRIVATE_WORLD_NAME = re.compile(
    r"(?:^\.|session|password|secret|credential|token|auth\.json|\.(?:pem|key|p12|pfx|env)$)", re.I,
)
DEBIAN_FILES = {"packages.tsv", "units.txt", "kernel.txt", "recovery-inventory.json"}
ACCESS_FILES = {"whitelist.json", "ops.json", "banned-players.json", "banned-ips.json"}


def verify_archive(path: Path, category: str, *, legacy: bool = False, entry_check=None) -> int:
    markers = 0
    files = set()
    with gzip.open(path, mode="rb") as raw, tarfile.open(fileobj=raw, mode="r|") as archive:
        for entry in archive:
            if entry_check is not None:
                entry_check(entry)
            parts = Path(entry.name).parts
            if not parts or Path(entry.name).is_absolute() or ".." in parts or entry.name in files:
                raise BackupError("unsafe_archive_entry")
            files.add(entry.name)
            if legacy:
                candidate = entry.name.endswith("/level.dat") if category == "minecraft" else entry.name == "packages.tsv"
            elif category == "minecraft":
                if (parts[0] != "server" or len(parts) >= 2 and not WORLD_NAME.fullmatch(parts[1])
                    or len(parts) >= 3 and parts[2] not in WORLD_ENTRIES
                    or any(PRIVATE_WORLD_NAME.search(part) for part in parts[1:])
                    or not (entry.isfile() or entry.isdir()) or len(parts) < 3 and not entry.isdir()):
                    raise BackupError("unexpected_minecraft_archive_entry")
                candidate = len(parts) == 3 and parts[2] == "level.dat"
            elif category == "debian":
                if entry.name not in DEBIAN_FILES or not entry.isfile():
                    raise BackupError("unexpected_debian_archive_entry")
                candidate = entry.name in {"packages.tsv", "recovery-inventory.json"}
            else:
                if entry.name not in ACCESS_FILES or not entry.isfile() or not 0 < entry.size <= 1024 * 1024:
                    raise BackupError("unexpected_access_archive_entry")
                if not isinstance(json.load(archive.extractfile(entry)), list):
                    raise BackupError("invalid_minecraft_access_policy")
                markers += 1
                candidate = False
            if candidate and entry.isfile() and 0 < entry.size <= 1024 * 1024:
                if len(archive.extractfile(entry).read()) != entry.size:
                    raise BackupError("invalid_recovery_marker")
                markers += 1
        while raw.read(1024 * 1024):
            pass  # Read through the gzip trailer so gzip can validate its CRC.
    required = {"debian": DEBIAN_FILES, "access": {"whitelist.json", "ops.json"}}
    if not markers or not legacy and not required.get(category, set()) <= files:
        raise BackupError("recovery_markers_missing")
    return markers


def upload_archive(category: str, path: Path, stage: Path, *, item: dict | None = None) -> dict:
    name = path.name.removesuffix(".tar.gz")
    if item is None:
        verify_archive(path, category)
        item = asset(path)
    checksum = stage / (path.name + ".sha256")
    checksum.write_text(f"{item['sha256']}  {path.name}\n", encoding="ascii")
    return upload(category, name, [(path, item), (checksum, asset(checksum))], world_only=category == "minecraft")


def seed() -> list[dict]:
    entries = []
    for path in sorted(LEGACY.glob("minecraft-*.tar.gz"), reverse=True):
        if not allowed_generation("minecraft", path.name.removesuffix(".tar.gz")):
            continue
        metadata = json_file(MC_CATALOG / (path.name + ".json"))
        try:
            if metadata.get("valid") is not True or metadata.get("size") != path.stat().st_size:
                continue
            expected = path.with_suffix(".gz.sha256").read_text(encoding="ascii").strip()
            item = asset(path)
            if item["sha256"] != expected:
                continue
            verify_archive(path, "minecraft")
        except (BackupError, OSError, ValueError, tarfile.TarError, EOFError, zlib.error):
            continue
        entries.append((path, item))
        if len(entries) == MIN_REMOTE_COPIES:
            break
    if len(entries) != MIN_REMOTE_COPIES:
        raise BackupError("verified_local_world_pair_missing")
    with tempfile.TemporaryDirectory(dir=WORK) as stage:
        return [upload_archive("minecraft", path, Path(stage), item=item) for path, item in entries]


def start_minecraft_if_needed() -> None:
    if RESTART.is_file():
        command([SYSTEMCTL, "start", "minecraft.service"], "restart_minecraft", 80)
        RESTART.unlink()


def local_tar(path: Path, args: list[str]) -> None:
    command(["/usr/bin/tar", "--format=pax", "--sparse", "-czf", str(path), *args], "create_recovery_archive", 900)


def backup_cycle(now: datetime) -> datetime:
    local = now.astimezone(LOCAL_ZONE)
    due = datetime.combine(local.date(), DAILY_START, LOCAL_ZONE)
    return due if local >= due else due - timedelta(days=1)


def occupied_backup_due(now: datetime, cycle: datetime) -> bool:
    return now >= cycle + MAX_OCCUPANCY_DELAY and now.astimezone(LOCAL_ZONE).date() == cycle.date()


def stopped_minecraft() -> bytes:
    state = command([SYSTEMCTL, "show", "minecraft.service", "-p", "ActiveState", "-p", "MainPID", "-p", "Result",
                     "-p", "ExecMainStartTimestampMonotonic"], "minecraft_stop_status")
    if not {b"ActiveState=inactive", b"MainPID=0", b"Result=success"} <= set(state.splitlines()):
        raise BackupError("minecraft_clean_shutdown_not_confirmed")
    return state


def stage_worlds(stage: Path) -> None:
    properties = (MINECRAFT / "server.properties").read_text(encoding="utf-8")
    level = next((line.partition("=")[2].strip() for line in properties.splitlines() if line.startswith("level-name=")),
                 "world")
    if not WORLD_NAME.fullmatch(level) or not (MINECRAFT / level / "level.dat").is_file():
        raise BackupError("minecraft_level_missing")
    worlds = [MINECRAFT / name for name in (level, f"{level}_nether", f"{level}_the_end")]
    sources = [str(world) for world in worlds if world.exists() or world.is_symlink()]
    if any(not stat.S_ISDIR(Path(source).lstat().st_mode) for source in sources):
        raise BackupError("minecraft_world_not_directory")
    stage.mkdir(mode=0o700)
    command(["/usr/bin/cp", "--archive", "--reflink=auto", "--one-file-system", "--no-preserve=ownership",
             "--", *sources, str(stage)], "stage_minecraft_world", 120)


def minecraft_archive(path: Path, allow_occupied: bool) -> None:
    stage = path.parent / "server"
    with exclusive(ADMIN_LOCK):
        if (LEGACY / ".restore-in-progress").exists():
            raise BackupError("minecraft_restore_incomplete")
        state = command([SYSTEMCTL, "show", "minecraft.service", "--property=ActiveState", "--value"],
                        "minecraft_status").strip()
        if state == b"active":
            command([SYSTEMCTL, "start", "dsm-host-telemetry.service"], "refresh_minecraft_occupancy", 45)
            snapshot = json_file(STATUS.parent / "minecraft.json")
            count = snapshot.get("player_count")
            try:
                age = (datetime.now(UTC) - datetime.fromisoformat(snapshot["sampled_at"])).total_seconds()
            except (KeyError, TypeError, ValueError):
                age = None
            if type(count) is not int or count < 0 or age is None or not 0 <= age < 30:
                raise BackupError("minecraft_occupancy_unknown")
            if count and not allow_occupied:
                raise BackupError("minecraft_players_online")
            RESTART.touch(mode=0o600)
        elif state != b"inactive":
            raise BackupError("minecraft_not_in_stable_state")
        try:
            if RESTART.exists():
                command([SYSTEMCTL, "stop", "minecraft.service"], "stop_minecraft_cleanly")
            stopped = stopped_minecraft()
            stage_worlds(stage)
            if stopped_minecraft() != stopped:
                raise BackupError("minecraft_started_during_snapshot")
        finally:
            start_minecraft_if_needed()
    local_tar(path, ["--exclude=*/session.lock", "-C", str(path.parent), "server"])


def debian_archive(path: Path, directory: Path) -> None:
    for name, cmd in (
        ("packages.tsv", ["/usr/bin/dpkg-query", "-W", "-f=${binary:Package}\\t${Version}\\t${db:Status-Abbrev}\\n"]),
        ("units.txt", [SYSTEMCTL, "list-unit-files", "--no-pager", "--no-legend"]),
        ("kernel.txt", ["/usr/bin/uname", "-srmo"]),
    ):
        content = command(cmd, "collect_debian_inventory")
        if name == "units.txt":
            names = {b"minecraft.service", b"tailscaled.service", b"noip-duc.service", b"openai-tunnel.service",
                     b"debian-mcp.service", b"debian-mcp.socket", b"ssh.service", b"sshd.service"}
            content = b"".join(line for line in content.splitlines(keepends=True)
                               if line.split() and (line.split()[0] in names or line.startswith(b"dsm-")))
        (directory / name).write_bytes(content)
    layout = {"created_at": time_now(), "minecraft_source": "Restore the separate verified Minecraft generation",
              "settings": recovery_settings(), "credentials": "Reissue credentials through each provider"}
    (directory / "recovery-inventory.json").write_text(json.dumps(layout, indent=2), encoding="utf-8")
    local_tar(path, ["-C", str(directory), *sorted(DEBIAN_FILES)])


def recovery_settings() -> dict:
    failover = json_file(Path("/etc/debian-server-manager/minecraft-failover.json"))
    network = None
    try:
        address = ipaddress.IPv4Interface(failover["address"])
        gateway = ipaddress.IPv4Address(failover["gateway"])
        if address.ip.is_private and gateway in address.network:
            network = {"service_address": str(address), "gateway": str(gateway)}
    except (KeyError, TypeError, ValueError):
        pass

    booleans = {"online-mode", "white-list", "enforce-whitelist", "enforce-secure-profile"}
    integers = {"server-port", "pause-when-empty-seconds", "view-distance", "simulation-distance"}
    properties = {}
    try:
        with (MINECRAFT / "server.properties").open(encoding="utf-8") as source:
            for line in source.read(LIMIT).splitlines():
                key, _, value = line.partition("=")
                if key in booleans and value in {"true", "false"}:
                    properties[key] = value == "true"
                elif key in integers and re.fullmatch(r"-?[0-9]{1,5}", value):
                    properties[key] = int(value)
                elif key == "level-name" and WORLD_NAME.fullmatch(value):
                    properties[key] = value
    except (OSError, ValueError):
        pass
    return {"network_failover": network, "minecraft_properties": properties}


def access_archive(path: Path, directory: Path) -> None:
    remotes = remote("listremotes", "--long", stage="check_access_archive_encryption")
    if [b"dsm-recovery:", b"crypt"] not in [line.split() for line in remotes.splitlines()]:
        raise BackupError("encrypted_recovery_remote_missing")
    files = []
    for name in sorted(ACCESS_FILES):
        try:
            fd = os.open(MINECRAFT / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 1024 * 1024:
                raise BackupError("invalid_minecraft_access_policy")
            content = source.read(1024 * 1024 + 1)
            if len(content) != info.st_size or not isinstance(json.loads(content), list):
                raise BackupError("invalid_minecraft_access_policy")
        (directory / name).write_bytes(content)
        files.append(name)
    if not {"whitelist.json", "ops.json"} <= set(files):
        raise BackupError("minecraft_access_policy_missing")
    local_tar(path, ["-C", str(directory), *files])


def generation_name(category: str, now: datetime) -> str:
    return category + "-" + now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)


def minecraft_pending(now: datetime, cycle: datetime) -> tuple[Path, str]:
    pending = WORK / "minecraft-pending"
    if pending.exists():
        entries = [path for path in pending.glob("minecraft-*.tar.gz")
                   if allowed_generation("minecraft", path.name.removesuffix(".tar.gz"))]
        capture = json_file(pending / "capture.json")
        if len(entries) != 1 or not isinstance(capture.get("cycle"), str):
            raise BackupError("invalid_pending_capture")
        return entries[0], capture["cycle"]
    with tempfile.TemporaryDirectory(dir=WORK) as staging:
        directory = Path(staging)
        archive = directory / (generation_name("minecraft", now) + ".tar.gz")
        minecraft_archive(archive, occupied_backup_due(now, cycle))
        verify_archive(archive, "minecraft")
        ready = directory / "ready"
        ready.mkdir(mode=0o700)
        archive.rename(ready / archive.name)
        captured = cycle.date().isoformat()
        (ready / "capture.json").write_text(json.dumps({"cycle": captured}), encoding="utf-8")
        ready.rename(pending)
        return pending / archive.name, captured


def create_generation(category: str) -> dict:
    generation = generation_name(category, datetime.now(UTC))
    with tempfile.TemporaryDirectory(dir=WORK) as staging:
        directory = Path(staging)
        if category == "recovery":
            path = directory / (generation + ".md")
            path.write_bytes(GUIDE.read_bytes())
            return upload(category, generation, [(path, asset(path))])
        path = directory / (generation + ".tar.gz")
        if category == "access":
            access_archive(path, directory)
        else:
            debian_archive(path, directory)
        return upload_archive(category, path, directory)


def extract_isolated(path: Path, category: str, scratch: Path, reserve: int, entry_check=None) -> dict:
    """Preflight a private v2 archive, then write ordinary files without applying tar metadata."""
    def require(condition):
        if not condition:
            raise BackupError("isolated_extraction_failed")

    budget = min(20 * GIB, shutil.disk_usage(scratch).free - reserve)
    count = 0

    def preflight(entry):
        nonlocal budget, count
        require(not entry.issparse() and len(entry.name) <= 1024 and Path(entry.name).as_posix() == entry.name)
        if entry_check:
            entry_check(entry)
        count += 1
        budget -= entry.size + 4096
        require(entry.size >= 0 and count <= 500000 and budget >= 0)

    verify_archive(path, category, entry_check=preflight)
    regions = Counter()
    level_worlds = set()
    overworlds = set()
    levels = files = size = 0
    with tempfile.TemporaryDirectory(dir=scratch) as tmp, tarfile.open(path, "r|gz") as archive:
        for member in archive:
            count -= 1
            target = Path(tmp) / member.name
            require(target.resolve().is_relative_to(Path(tmp)))
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            require(member.isfile())
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            require(target.stat().st_size == member.size)
            files += 1
            size += member.size
            if category != "minecraft":
                continue
            parts = Path(member.name).parts
            if len(parts) == 3 and parts[2] == "level.dat":
                require(member.size > 0)
                levels += 1
                level_worlds.add(parts[1])
            if target.parent.name == "region" and target.suffix == ".mca":
                require(member.size > 0)
                dimension = ("nether" if "DIM-1" in parts or "the_nether" in parts or parts[1].endswith("_nether")
                             else "end" if "DIM1" in parts or "the_end" in parts or parts[1].endswith("_the_end")
                             else "custom" if "dimensions" in parts and "overworld" not in parts else "overworld")
                regions[dimension] += 1
                if dimension == "overworld" and (len(parts) == 4 or parts[2:-2] == ("dimensions", "minecraft", "overworld")):
                    overworlds.add(parts[1])
        require(not count and files)
        if category == "minecraft":
            require(level_worlds & overworlds)
    return dict(files=files, bytes=size, level_dat=levels, regions=dict(regions))


def isolated_restore(category: str, generation: str, *, legacy: bool = False) -> dict:
    if category == "recovery":
        raise BackupError("select_archive_category")
    manifest = load_manifest(category, generation, legacy=legacy)
    if not manifest:
        raise BackupError("no_verified_remote_manifest")
    archive = next(item for item in manifest["files"] if item["name"].endswith(".tar.gz"))
    reserve = 5 * GIB
    if shutil.disk_usage(WORK).free < archive["size"] + reserve:
        raise BackupError("insufficient_download_space")
    with tempfile.TemporaryDirectory(dir=WORK) as directory:
        path = Path(directory) / archive["name"]
        with path.open("wb") as target:
            stream_remote(category, generation, archive, target, legacy=legacy)
        if not legacy:
            checksum = next(item for item in manifest["files"] if item["name"].endswith(".sha256"))
            if checksum["size"] > 256:
                raise BackupError("invalid_checksum_file")
            sink = BytesIO()
            stream_remote(category, generation, checksum, sink)
            if sink.getvalue() != f"{archive['sha256']}  {path.name}\n".encode("ascii"):
                raise BackupError("invalid_checksum_file")
        if legacy:
            verify_archive(path, category, legacy=True)
            return {"status": "integrity_verified", "category": category, "generation": generation,
                    "format": manifest["format"], "verified_at": time_now()}
        extracted = extract_isolated(path, category, Path(directory), reserve)
    return {"status": "isolated_restore_verified", "category": category, "generation": generation,
            "format": manifest["format"], "verified_at": time_now(), "recovered_files": extracted["files"],
            "method": "isolated_extraction", "extracted": extracted}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("seed", *CATEGORIES, "restore-test", "restart-if-needed"))
    parser.add_argument("--category", choices=(*CATEGORIES, "seed"))
    parser.add_argument("--generation")
    parser.add_argument("--legacy", action="store_true", help="read an archive from the previous encrypted layout")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("root required")
    if Path(__file__).resolve().parent != Path("/opt/dsm-backup"):
        parser.error("external worker requires a separately reviewed installation")
    if args.legacy and (args.action != "restore-test" or args.category not in LEGACY_TARGETS):
        parser.error("legacy layout is read-only")
    os.umask(0o077)
    if args.action == "restart-if-needed":
        if args.category == "minecraft":
            start_minecraft_if_needed()
        return
    with exclusive(RUN / "backup.lock"):
        if STATUS.exists() and json_file(STATUS).get("format") not in {NAMESPACE, LEGACY_NAMESPACE}:
            parser.error("unknown existing backup format; review without overwriting it")
        if args.action == "restore-test":
            if args.category not in CATEGORIES or not args.generation:
                parser.error("category and generation required")
            state = json_file(STATUS)
            try:
                result = isolated_restore(args.category, args.generation, legacy=args.legacy)
            except (BackupError, OSError, ValueError, KeyError, tarfile.TarError, EOFError, zlib.error, subprocess.SubprocessError) as exc:
                result = {"status": "error", "category": args.category, "generation": args.generation,
                          "verified_at": time_now(), "error": str(exc) if isinstance(exc, BackupError) else "restore_error"}
            checks = "legacy_restoration_checks" if args.legacy else "restoration_checks"
            state.setdefault(checks, {})[args.category] = result
            if not args.legacy:
                evidence = state.setdefault("restoration_evidence", {})
                rows = evidence.get(args.category, {})
                rows.pop(args.generation, None)
                rows[args.generation] = result
                evidence[args.category] = dict(list(rows.items())[-6:])
            status_publish(state)
            print(json.dumps(result))
            if result["status"] == "error":
                raise SystemExit(1)
            return
        category = "minecraft" if args.action == "seed" else args.action
        state = json_file(STATUS)
        if state.get("format") != NAMESPACE:
            state.setdefault("legacy_categories", state.pop("categories", {}))
            state.setdefault("legacy_restoration_checks", state.pop("restoration_checks", {}))
            state["format"] = NAMESPACE
        state["provider"] = "OneDrive Personal"
        state["layout"] = REMOTE_FOLDER
        state["sampled_at"] = time_now()
        record = state.setdefault("categories", {}).setdefault(category, {})
        now = datetime.now(UTC)
        cycle = backup_cycle(now)
        if args.action == "minecraft" and record.get("completed_cycle") == cycle.date().isoformat():
            return
        record.update(status="running", last_attempt_at=time_now(), last_error=None)
        status_publish(state)
        captured = None
        try:
            if args.action == "seed":
                latest = seed()[0]
            elif args.action == "minecraft":
                path, captured = minecraft_pending(now, cycle)
                with tempfile.TemporaryDirectory(dir=WORK) as stage:
                    latest = upload_archive(category, path, Path(stage))
            else:
                latest = create_generation(category)
            copies, retention = prune(category, latest)
            latest = copies[0] if copies else latest
            sizes = sum(item["size"] for item in latest["files"])
            record.update(status="verified", last_success_at=time_now(), latest_verified_at=latest["verified_at"],
                          last_generation=latest["generation"],
                          local_bytes=sizes, remote_logical_bytes=sizes, verified_copies=len(copies), retention=retention,
                          verified_generations=[row["generation"] for row in copies],
                          latest_world_only=latest["world_only"])
            if captured:
                record["completed_cycle"] = captured
        except (BackupError, OSError, ValueError, KeyError, tarfile.TarError, EOFError, zlib.error, subprocess.SubprocessError) as exc:
            code = str(exc) if isinstance(exc, BackupError) else "local_or_remote_operation_error"
            status = "deferred" if code in {"minecraft_players_online", "minecraft_occupancy_unknown"} else "error"
            record.update(status=status, last_error=code)
        finally:
            state["sampled_at"] = time_now()
            if record["status"] != "deferred":
                state["onedrive_available_bytes"] = free_space()
            status_publish(state)
            print(json.dumps({"category": category, "status": record["status"], "error": record["last_error"]}))
        if captured and record["status"] == "verified":
            shutil.rmtree(WORK / "minecraft-pending")
        if record["status"] == "error":
            raise SystemExit(1)


if __name__ == "__main__":
    main()
