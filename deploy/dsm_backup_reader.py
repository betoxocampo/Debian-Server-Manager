"""Manual, append-only publication of public DSM v2 generations."""
from datetime import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dsm_backup as backup
else:
    from . import dsm_backup as backup

ROOT = Path("/srv/dsm-backup-reader")
GUIDE = backup.GUIDE
MAX_BYTES = 20 * backup.GIB
RESERVE = 5 * backup.GIB


def require(condition):
    if not condition:
        raise backup.BackupError("reader_validation_failed")


def check_dir(path, gid):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o750)


def listing_at(path, *flags):
    listing = backup.remote("lsjson", path, *flags,
                            "--max-depth", "1", "--no-modtime", "--no-mimetype", stage="reader_list")
    require(len(listing) <= 256 * 1024)
    rows = json.loads(listing)
    require(isinstance(rows, list) and 0 < len(rows) <= backup.MAX_GENERATIONS)
    return rows


def generations(category):
    require(category in backup.PUBLIC_TARGETS)
    rows = listing_at(backup.destination(category), "--dirs-only")
    seen = set()
    for row in rows:
        name = row["Path"]
        require(row["IsDir"] is True and isinstance(name, str)
                and name.isascii() and backup.allowed_generation(category, name) and name not in seen)
        datetime.strptime(backup.generation_order(name)[0], "%Y%m%dT%H%M%SZ")
        seen.add(name)
        # rclone cat on a directory would concatenate its descendants.
        files = listing_at(backup.destination(category, name))
        endings = (".md",) if category == "recovery" else (".tar.gz", ".tar.gz.sha256")
        expected = {backup.MANIFEST, *(name + suffix for suffix in endings)}
        require(len(files) == len(expected) and all(f["IsDir"] is False for f in files)
                and {f["Path"] for f in files} == expected)
        record = backup.load_manifest(category, name)
        require(record is not None)
        # Never publish arbitrary remote metadata.
        yield name, [{key: item[key] for key in ("name", "size", "sha256")} for item in record["files"]]


def check_member(entry):
    require(len(entry.name) <= 1024 and "\\" not in entry.name
            and Path(entry.name).as_posix() == entry.name and not entry.issparse()
            and not re.search(r"(?i)(?:api[-_]?key|private[-_]?key|passwd|id_rsa|id_ed25519|"
                              r"private|privado|encrypted|cifrado|\.(?:gpg|pgp|age|enc|crypt|aes|hc|p8|der|jceks)(?:$|[./])|"
                              r"server\.properties|rclone\.conf|\.kdbx|\.jks|\.ppk|\.pass$)", entry.name))


def generation_bytes(directory, gid):
    check_dir(directory, gid)
    total = 0
    for path in directory.iterdir():
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
                and info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o640)
        total += info.st_size
    return total


def interrupted_bytes(path, depth=0):
    # A private temporary directory can contain a status file or one staged generation.
    info = path.lstat()
    require(info.st_uid == os.geteuid() and info.st_dev == ROOT.stat().st_dev)
    if stat.S_ISREG(info.st_mode):
        require(depth > 0 and info.st_nlink == 1)
        return info.st_size
    require(stat.S_ISDIR(info.st_mode) and depth < 2)
    return sum(interrupted_bytes(child, depth + 1) for child in path.iterdir())


def retained_bytes(gid):
    # Local generations survive remote rotation, even after a partially completed refresh.
    total = 0
    for path in ROOT.iterdir():
        if path.name in backup.PUBLIC_TARGETS.values() or path.name == "reader-status.json":
            continue
        require(path.name.startswith("tmp"))
        total += interrupted_bytes(path)
    for folder in backup.PUBLIC_TARGETS.values():
        parent = ROOT / folder
        check_dir(parent, gid)
        for directory in parent.iterdir():
            total += generation_bytes(directory, gid)
    return total


def publish(parent, category, name, items, remaining, gid):
    target = parent / name
    total = sum(item["size"] for item in items)
    for item in items:
        if item["name"].endswith(".md"):
            require(item["size"] <= backup.LIMIT and
                    item["sha256"] == hashlib.sha256(GUIDE.read_bytes()).hexdigest())
        elif item["name"].endswith(".sha256"):
            require(item["size"] <= 256)
    manifest = json.dumps(dict(format=backup.NAMESPACE, category=category, generation=name,
                               verified=True, files=items), sort_keys=True).encode()
    if os.path.lexists(target):
        check_dir(target, gid)
        require({p.name for p in target.iterdir()} == {backup.MANIFEST, *(i["name"] for i in items)})
        require((target / backup.MANIFEST).read_bytes() == manifest)
        require(all(backup.asset(target / item["name"]) == item for item in items))
        return 0, 0

    cost = total + len(manifest)
    require(cost <= remaining and shutil.disk_usage(parent).free >= cost + RESERVE)
    with tempfile.TemporaryDirectory(dir=ROOT) as private:
        stage = Path(private) / name
        stage.mkdir()
        for item in items:
            with (stage / item["name"]).open("xb") as sink:
                backup.stream_remote(category, name, item, sink)
        if category != "recovery":
            archive = stage / (name + ".tar.gz")
            digest = next(i["sha256"] for i in items if i["name"] == archive.name)
            require((stage / (archive.name + ".sha256")).read_bytes()
                    == f"{digest}  {archive.name}\n".encode())
            backup.verify_archive(archive, category, entry_check=check_member)
        (stage / backup.MANIFEST).write_bytes(manifest)
        for path in stage.iterdir():
            os.chown(path, -1, gid)
            path.chmod(0o640)
        os.chown(stage, -1, gid)
        stage.chmod(0o750)
        stage.rename(target)
    return total, cost


def write_status(gid, state, generations_seen=None):
    # A crash must never leave an earlier success looking like the latest attempt.
    with tempfile.TemporaryDirectory(dir=ROOT) as private:
        path = Path(private) / "reader-status.json"
        path.write_text(json.dumps(dict(status=state, sampled_at=backup.time_now(),
                                        generations=generations_seen), sort_keys=True))
        os.chown(path, -1, gid)
        path.chmod(0o640)
        path.replace(ROOT / path.name)


def run():
    require(ROOT.resolve(strict=True) == ROOT)
    gid = ROOT.stat().st_gid
    check_dir(ROOT, gid)
    fd = os.open(ROOT, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        write_status(gid, "incomplete")
        observed = {}
        remaining = MAX_BYTES - retained_bytes(gid)
        require(remaining >= 0)
        published = 0
        for category, folder in backup.PUBLIC_TARGETS.items():
            parent = ROOT / folder
            check_dir(parent, gid)
            observed[category] = []
            for name, items in generations(category):
                transferred, cost = publish(parent, category, name, items, remaining, gid)
                remaining -= cost
                published += transferred
                observed[category].append(name)
            observed[category].sort(key=backup.generation_order, reverse=True)
        write_status(gid, "verified", observed)
        return published
    finally:
        os.close(fd)


if __name__ == "__main__":
    if Path(__file__).resolve().parent != Path("/opt/dsm-backup-reader"):
        sys.exit("install and review the external reader separately")
    os.umask(0o077)
    try:
        print("published_bytes", run())
    except Exception:
        sys.exit("reader_failed")
