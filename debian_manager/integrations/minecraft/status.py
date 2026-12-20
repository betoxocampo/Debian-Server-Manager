"""Read Paper state without granting the MCP process access to the RCON secret."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import json
import os
import re
import socket
import stat
import struct
import time
from pathlib import Path

from debian_manager.collectors.system import command, now, service_status

ROOT = Path(SETTINGS.minecraft.directory)
SNAPSHOT = Path("/var/lib/debian-server-manager/minecraft.json")
JAVA_PORT = SETTINGS.minecraft.java_port
LEGACY_EVENT_LINE = re.compile(r"^\[(\d{2}:\d{2}:\d{2}) (INFO|WARN|ERROR|FATAL)\]: (.*)$")
PAPER_EVENT_LINE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\] \[[^\]]+/(INFO|WARN|ERROR|FATAL)\]: (.*)$")
EVENT_PREFIXES = {
    "Starting minecraft server version ": "server_starting",
    "Done (": "server_ready",
    "Stopping server": "server_stopping",
    "Saving worlds": "saving_worlds",
    "Can't keep up!": "server_lag",
}


def _varint(number: int) -> bytes:
    data = bytearray()
    while number > 0x7f:
        data.append((number & 0x7f) | 0x80)
        number >>= 7
    data.append(number)
    return bytes(data)


def _read_varint(stream) -> int:
    value = 0
    for offset in range(0, 35, 7):
        byte = stream.read(1)
        if not byte:
            raise EOFError("incomplete Minecraft packet")
        value |= (byte[0] & 0x7f) << offset
        if byte[0] < 0x80:
            return value
    raise ValueError("invalid Minecraft VarInt")


def _ping() -> dict:
    endpoint = b"127.0.0.1"
    handshake = b"\0" + _varint(0) + _varint(len(endpoint)) + endpoint + struct.pack(">H", JAVA_PORT) + b"\1"
    started = time.monotonic()
    with socket.create_connection((endpoint.decode("ascii"), JAVA_PORT), timeout=2) as connection:
        connection.sendall(_varint(len(handshake)) + handshake + b"\1\0")
        with connection.makefile("rb") as stream:
            frame_size = _read_varint(stream)
            if not 2 <= frame_size <= 65536 or _read_varint(stream) != 0:
                raise ValueError("invalid Minecraft status reply")
            nbytes = _read_varint(stream)
            if not 0 < nbytes < frame_size:
                raise ValueError("invalid Minecraft status length")
            result = json.loads(stream.read(nbytes))
    version = result.get("version", {})
    players = result.get("players", {})
    return {
        "reachable": True, "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "version": str(version.get("name", ""))[:100] or None,
        "protocol": version.get("protocol"), "online_players": players.get("online"),
        "max_players": players.get("max"),
        "player_sample": [
            str(player["name"])[:64] for player in players.get("sample", [])[:40]
            if isinstance(player, dict) and isinstance(player.get("name"), str)
        ],
    }


def _snapshot() -> dict:
    try:
        with SNAPSHOT.open("rb") as stream:
            info = json.loads(stream.read(32769))
        now = time.time()
        if not now < info["expires_at"] <= now + 180:
            return {}
        return info
    except (OSError, KeyError, ValueError, TypeError):
        return {}


def _telemetry() -> dict:
    info = _snapshot()
    return {key: info[key] for key in ("tps", "mspt", "players", "sampled_at") if key in info}


def _process(pid: int) -> dict:
    if pid <= 0:
        return {}
    code, raw = command(["/usr/bin/ps", "-p", str(pid), "-o", "%cpu=,rss="])
    if code != 0:
        return {}
    cpu, rss = raw.split()
    return {"cpu_lifetime_percent": float(cpu), "rss_bytes": int(rss) * 1024}


def status() -> dict:
    if INSTALLED and not SETTINGS.minecraft.enabled:
        return {"status": "disabled"}
    unit = service_status("minecraft")
    try:
        ping = _ping()
    except (OSError, EOFError, ValueError, TypeError, AttributeError):
        ping = {"reachable": False}
    return {
        "sampled_at": now(), "status": unit.get("ActiveState", "unknown"), "unit": unit,
        **ping, **_process(int(unit.get("MainPID") or "0")), **_telemetry(),
    }


def _log_tail() -> list[str]:
    """Read a bounded tail without following log links or waiting on a FIFO."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
    root = os.open(ROOT, flags)
    try:
        logs = os.open("logs", flags, dir_fd=root)
    finally:
        os.close(root)
    try:
        fd = os.open("latest.log", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=logs)
    finally:
        os.close(logs)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("not a regular Paper log")
        limit = 256 * 1024
        raw = os.pread(fd, limit, max(0, info.st_size - limit))
        return raw.decode("utf-8", "replace").splitlines()[-50:]
    finally:
        os.close(fd)


def collect_events(lines: int = 50) -> list[dict]:
    """Keep only classified data, even when called by host telemetry."""
    result = []
    for line in _log_tail()[-lines:]:
        match = PAPER_EVENT_LINE.match(line) or LEGACY_EVENT_LINE.match(line)
        if not match:
            continue
        logged_at, level, message = match.groups()
        event = "activity"
        for prefix, name in EVENT_PREFIXES.items():
            if message.startswith(prefix):
                event = name
                break
        result.append({"time_local": logged_at, "level": level, "event": event})
    return result


def _valid_event(row) -> bool:
    return (isinstance(row, dict) and set(row) == {"time_local", "level", "event"}
            and isinstance(row["time_local"], str)
            and re.fullmatch(r"[0-9]{2}:[0-9]{2}:[0-9]{2}", row["time_local"]) is not None
            and row["level"] in ("INFO", "WARN", "ERROR", "FATAL")
            and (row["event"] == "activity" or row["event"] in EVENT_PREFIXES.values()))


def events(lines: int = 30) -> dict:
    if not 1 <= lines <= 50:
        raise ValueError("lines must be between 1 and 50")
    try:
        rows = collect_events(lines)
    except PermissionError:
        # Fresh Paper installations keep the server directory private.
        info = _snapshot() if SETTINGS.server.telemetry else {}
        rows = info.get("events") if info.get("event_root") == str(ROOT) else None
        if not isinstance(rows, list) or len(rows) > 50 or not all(map(_valid_event, rows)):
            return {"status": "unavailable", "events": []}
    except OSError:
        return {"status": "unavailable", "events": []}
    return {"status": "ok", "events": rows[-lines:]}
