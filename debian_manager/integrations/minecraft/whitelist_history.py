"""Build the first Paper whitelist from confirmed local login history."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
import gzip
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import UUID


SERVER = Path("/opt/minecraft/server")
NAME = r"(?:[A-Za-z0-9_]{1,16}|\.[A-Za-z0-9_]{1,32})"
LOG = re.compile(r"(?P<day>\d{4}-\d{2}-\d{2})-(?P<rotation>\d{1,6})\.log\.gz")
LOGIN = re.compile(
    rf"\[\d{{2}}:\d{{2}}:\d{{2}}\] \[Server thread/INFO\]: ({NAME})"
    r"\[/[^\s]+\] logged in with entity id \d+ at .+"
)
AUTH = re.compile(
    rf"\[\d{{2}}:\d{{2}}:\d{{2}}\] \[User Authenticator[^\]]*/INFO\]: "
    rf"UUID of player ({NAME}) is ([0-9a-fA-F-]{{36}})"
)
MAX_LOG_BYTES = 256 * 1024 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 10000


def _profiles(path: Path) -> dict[UUID, str]:
    with path.open("rb") as stream:
        contents = stream.read(MAX_JSON_BYTES + 1)
    if len(contents) > MAX_JSON_BYTES:
        raise ValueError("profile file exceeds size limit")
    profiles = json.loads(contents)
    if not isinstance(profiles, list) or len(profiles) > MAX_ENTRIES:
        raise ValueError("invalid profile list")
    result = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ValueError("invalid profile entry")
        name = profile.get("name")
        uid = profile.get("uuid")
        if not isinstance(name, str) or not re.fullmatch(NAME, name) or not isinstance(uid, str):
            raise ValueError("invalid local profile")
        result[UUID(uid)] = name
    return result


def _history(log_dir: Path):
    rotations = []
    for path in log_dir.iterdir():
        if match := LOG.fullmatch(path.name):
            rotations.append((match["day"], int(match["rotation"]), path))
    if len(rotations) > 1024:
        raise ValueError("too many Paper log rotations")
    paths = [item[2] for item in sorted(rotations)] + [log_dir / "latest.log"]
    remaining = MAX_LOG_BYTES
    last_names = {}
    authenticated = defaultdict(set)
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else Path.open
        with opener(path, "rb") as stream:
            while chunk := stream.readline(65537):
                remaining -= len(chunk)
                if remaining < 0 or len(chunk) > 65536:
                    raise ValueError("Paper history exceeds scan limit")
                line = chunk.decode("utf-8", errors="replace").rstrip("\r\n")
                if match := LOGIN.fullmatch(line):
                    last_names[match[1].casefold()] = match[1]
                elif match := AUTH.fullmatch(line):
                    authenticated[match[1].casefold()].add(UUID(match[2]))
                if max(len(last_names), len(authenticated)) > MAX_ENTRIES:
                    raise ValueError("too many historical profiles")
    return last_names, authenticated, len(paths)


def historical_profiles(server: Path) -> tuple[dict[UUID, str], dict[str, int]]:
    names, authenticated, log_count = _history(server / "logs")
    known = _profiles(server / "usercache.json")
    for uid, name in known.items():
        authenticated[name.casefold()].add(uid)
    # Paper 26.3 uses players/data. Also check the earlier layout after world upgrades.
    world_ids = set()
    for pattern in ("*/players/data/*.dat", "*/playerdata/*.dat"):
        for path in server.glob(pattern):
            try:
                world_ids.add(UUID(path.stem))
            except ValueError:
                continue
            if len(world_ids) > MAX_ENTRIES:
                raise ValueError("too many player data files")
    result = {}
    unresolved = 0
    for key, name in names.items():
        candidates = authenticated[key]
        if len(candidates) == 1:
            uid = next(iter(candidates))
            result[uid] = known.get(uid, name)
        else:
            unresolved += 1
    for uid in world_ids - result.keys():
        if uid in known and authenticated[known[uid].casefold()] == {uid}:
            result[uid] = known[uid]
    unresolved += len(world_ids - result.keys())
    bedrock = sum(uid.int >> 64 == 0 for uid in result)
    return result, {
        "historical_profiles": len(result), "java": len(result) - bedrock,
        "bedrock": bedrock, "log_files": log_count, "unresolved": unresolved,
    }


@contextmanager
def _staged_file(path: Path, contents: str):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        yield staged
    finally:
        staged.unlink(missing_ok=True)


def bootstrap(server: Path = SERVER, *, apply: bool = False) -> dict:
    history, report = historical_profiles(server)
    whitelist = server / "whitelist.json"
    combined = _profiles(whitelist) if whitelist.exists() else {}
    combined.update(history)
    report["whitelisted_profiles"] = len(combined)
    if not history or report["unresolved"]:
        return {"status": "unresolved", **report}
    if not apply:
        return {"status": "preview", **report}

    properties = server / "server.properties"
    with properties.open("r", encoding="utf-8") as stream:
        previous = stream.read(65537)
    if len(previous) > 65536:
        raise ValueError("server.properties exceeds size limit")
    lines = [
        line for line in previous.splitlines()
        if not re.match(r"\s*(?:white-list|enforce-whitelist)(?:[:=\s]|$)", line)
    ]
    lines.extend(("white-list=true", "enforce-whitelist=true"))
    entries = [{"uuid": str(uid), "name": name} for uid, name in sorted(combined.items())]
    with _staged_file(properties, "\n".join(lines) + "\n") as settings:
        with _staged_file(whitelist, json.dumps(entries, indent=2) + "\n") as profiles:
            os.replace(profiles, whitelist)
            os.replace(settings, properties)
    return {"status": "enabled", **report}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--server", type=Path, default=SERVER)
    args = parser.parse_args()
    try:
        report = bootstrap(server=args.server, apply=args.apply)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Could not process local Paper history ({type(exc).__name__})") from None
    print(json.dumps(report))
