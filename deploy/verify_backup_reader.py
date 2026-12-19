"""Local verification only. Never contact OneDrive, start a server or run archive contents."""
import argparse
from collections import Counter
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile

from . import dsm_backup_reader as reader
from .dsm_backup_reader import backup, require


def stamp(name):
    return datetime.strptime(backup.generation_order(name)[0], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def cycle_status(sampled, latest, due):
    if sampled < due:
        return "pending_refresh"
    return "behind_cycle" if latest < due else "current_at_sample"


def check_snapshot(now):
    status = reader.ROOT / "reader-status.json"
    raw = status.read_bytes()
    state = json.loads(raw)
    if state["status"] != "verified":
        return {"status": "incomplete", "sampled_at": state["sampled_at"]}
    sampled = datetime.fromisoformat(state["sampled_at"])
    require(sampled <= now)
    result = dict(status="verified", sampled_at=state["sampled_at"], categories={})
    for kind, folder in backup.PUBLIC_TARGETS.items():
        names = state["generations"][kind]
        require(not os.access(reader.ROOT / folder, os.W_OK))
        require(0 < len(names) <= backup.MAX_GENERATIONS and all(
            name.isascii() and backup.allowed_generation(kind, name) for name in names))
        require(names == sorted(set(names), key=backup.generation_order, reverse=True))
        require(stamp(names[0]) <= sampled)
        result["categories"][kind] = dict(count=len(names), latest=names[0])
        for name in names:
            directory = reader.ROOT / folder / name
            require(not os.access(directory, os.W_OK))
            require(not os.access(directory / backup.MANIFEST, os.W_OK))
            record = json.loads((directory / backup.MANIFEST).read_bytes())
            require(backup.valid_manifest(kind, name, record))
            for item in record["files"]:
                require(not os.access(directory / item["name"], os.W_OK))
                require(backup.asset(directory / item["name"]) == item)
                if kind == "recovery":
                    require(item["sha256"] == hashlib.sha256(reader.GUIDE.read_bytes()).hexdigest())
                if kind == "minecraft" and name == names[0] and item["name"].endswith(".tar.gz"):
                    result["world_sha256"] = item["sha256"]
    require(status.read_bytes() == raw)
    # Match the installed weekly inventory timer (Sunday, 06:45 UTC).
    local = now.astimezone(backup.LOCAL_ZONE)
    sunday = local.replace(hour=6, minute=45, second=0, microsecond=0) - timedelta(days=local.isoweekday() % 7)
    if sunday > local:
        sunday -= timedelta(days=7)
    for kind, due in (("minecraft", backup.backup_cycle(now)), ("debian", sunday)):
        latest = stamp(result["categories"][kind]["latest"])
        result[kind + "_cycle"] = cycle_status(sampled, latest, due)
    result["recovery_cycle"] = "matches_reviewed_guide"
    return result


def extract_world(path, digest, scratch):
    # Complete preflight before creating any archive member. Source is root-owned.
    require(backup.asset(path)["sha256"] == digest)
    require(path.with_name(path.name + ".sha256").read_bytes() == f"{digest}  {path.name}\n".encode())
    budget = min(20 * backup.GIB, shutil.disk_usage(scratch).free - reader.RESERVE)
    count = 0

    def preflight(entry):
        nonlocal budget, count
        reader.check_member(entry)
        count += 1
        budget -= entry.size + 4096
        require(entry.size >= 0 and count <= 500000 and budget >= 0)

    backup.verify_archive(path, "minecraft", entry_check=preflight)
    regions = Counter()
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
            parts = Path(member.name).parts
            if len(parts) == 3 and parts[2] == "level.dat":
                require(member.size > 0)
                levels += 1
            if target.parent.name == "region" and target.suffix == ".mca":
                require(member.size > 0)
                dimension = ("nether" if "DIM-1" in parts or "the_nether" in parts or parts[1].endswith("_nether")
                             else "end" if "DIM1" in parts or "the_end" in parts or parts[1].endswith("_the_end")
                             else "custom" if "dimensions" in parts and "overworld" not in parts else "overworld")
                regions[dimension] += 1
        require(not count and levels and regions["overworld"])
    return dict(files=files, bytes=size, level_dat=levels, regions=dict(regions))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--extract-world", action="store_true")
    args = parser.parse_args()
    require(os.geteuid() != 0)
    result = check_snapshot(datetime.now(UTC))
    if result["status"] != "verified":
        print(json.dumps(result))
        raise SystemExit(1)
    if args.extract_world:
        name = result["categories"]["minecraft"]["latest"]
        path = reader.ROOT / "Minecraft" / name / (name + ".tar.gz")
        result["extracted"] = extract_world(path, result["world_sha256"], Path("/var/tmp"))
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("local_verification_failed") from None
