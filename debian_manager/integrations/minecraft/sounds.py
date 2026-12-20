"""Read Paper's generated sound registry as data, without loading Java code."""
from debian_manager.config.runtime import SETTINGS
from debian_manager.config.settings import Minecraft

import io
import json
import re
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Literal

PAPER = Path(SETTINGS.minecraft.directory) / "paper.jar"
PROVISIONED_SERVER = Path(Minecraft().directory)
KEYS = "io/papermc/paper/registry/keys/SoundEventKeys.class"
RESOURCE = re.compile(r"(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+")
Category = Literal["master", "music", "record", "weather", "block", "hostile",
                   "neutral", "player", "ambient", "voice", "ui"]
ALIASES = {
    "bell": "block.bell.use", "level_up": "entity.player.levelup",
    "cat": "entity.cat.ambient", "chime": "block.amethyst_block.chime",
}


def identifier(value: str) -> str:
    value = ALIASES.get(value, value)
    return value if ":" in value else "minecraft:" + value


def _strings(data: bytes) -> tuple[str, ...]:
    """Resolve CONSTANT_String references in the Java class constant pool."""
    if data[:4] != b"\xca\xfe\xba\xbe":
        raise ValueError("invalid class")
    sizes = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4,
             12: 4, 15: 3, 16: 2, 17: 4, 18: 4, 19: 2, 20: 2}
    count = int.from_bytes(data[8:10])
    index, pos = 1, 10
    strings, refs = {}, []
    while index < count:
        tag = data[pos]
        pos += 1
        if tag == 1:
            size = int.from_bytes(data[pos:pos + 2])
            pos += 2
            strings[index] = data[pos:pos + size]
        else:
            size = sizes[tag]
            if tag == 8:
                refs.append(int.from_bytes(data[pos:pos + 2]))
        pos += size
        index += 2 if tag in (5, 6) else 1
    if pos > len(data) or not refs:
        raise ValueError("missing keys")
    names = {strings[ref].decode("ascii") for ref in refs}
    if any(not RESOURCE.fullmatch(name) or len(name) > 512 for name in names):
        raise ValueError("unexpected registry format")
    return tuple(sorted(name.removeprefix("minecraft:") for name in names))


def _read(archive, name, maximum):
    info = archive.getinfo(name)
    if max(info.file_size, info.compress_size) > maximum:
        raise ValueError("oversized entry")
    return archive.read(info)


@lru_cache(maxsize=1)
def _catalog(path, fingerprint):
    with zipfile.ZipFile(path) as paper:
        version = json.loads(_read(paper, "version.json", 65536))["id"]
        if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]{1,80}", version):
            raise ValueError("invalid version")
        api, = (n for n in paper.namelist() if n.startswith(
            "META-INF/libraries/io/papermc/paper/paper-api/") and n.endswith(".jar"))
        with zipfile.ZipFile(io.BytesIO(_read(paper, api, 16 << 20))) as library:
            return version, _strings(_read(library, KEYS, 4 << 20))


def list_sounds(query="", prefix="", offset=0, limit=10):
    if (any(not isinstance(s, str) or len(s) > 512 for s in (query, prefix))
            or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50):
        raise ValueError("invalid_filter")
    try:
        path = PAPER
        try:
            stat = path.stat()
        except PermissionError:
            if path.parent != PROVISIONED_SERVER:
                raise
            # The provisioner puts the public JAR outside the private server directory.
            path = PROVISIONED_SERVER.parent / "paper.jar"
            stat = path.stat()
        version, names = _catalog(path, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError, KeyError, IndexError, zipfile.BadZipFile):
        return {"status": "unavailable", "version": None, "sounds": None}
    query, prefix = (s.strip().lower().removeprefix("minecraft:") for s in (query, prefix))
    matches = [name for name in names if name.startswith(prefix) and query in name]
    end = offset + limit
    return {"status": "ok", "version": version, "total": len(matches),
            "sounds": matches[offset:end], "next_offset": end if end < len(matches) else None}
