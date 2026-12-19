"""Read Paper state without granting the MCP process access to the RCON secret."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import json
import re
import socket
import struct
import time
from pathlib import Path

from debian_manager.collectors.system import command, now, service_status

ROOT = Path(SETTINGS.minecraft.directory)
SNAPSHOT = Path("/var/lib/debian-server-manager/minecraft.json")
JAVA_PORT = SETTINGS.minecraft.java_port
LEGACY_EVENT_LINE = re.compile(r"^\[(\d{2}:\d{2}:\d{2}) (INFO|WARN|ERROR|FATAL)\]: (.*)$")
PAPER_EVENT_LINE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\] \[[^\]]+/(INFO|WARN|ERROR|FATAL)\]: (.*)$")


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


def _telemetry() -> dict:
    try:
        with SNAPSHOT.open("rb") as stream:
            info = json.loads(stream.read(32769))
        if info["expires_at"] < time.time():
            return {}
        return {key: info[key] for key in ("tps", "mspt", "players", "sampled_at") if key in info}
    except (OSError, KeyError, ValueError, TypeError):
        return {}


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


def events(lines: int = 30) -> dict:
    if not 1 <= lines <= 50:
        raise ValueError("lines must be between 1 and 50")
    try:
        with (ROOT / "logs" / "latest.log").open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 256 * 1024))
            raw = stream.read(256 * 1024).decode("utf-8", "replace").splitlines()
    except OSError:
        return {"status": "unavailable", "events": []}
    result = []
    for line in raw[-lines:]:
        match = PAPER_EVENT_LINE.match(line) or LEGACY_EVENT_LINE.match(line)
        if not match:
            continue
        logged_at, level, message = match.groups()
        event = "activity"
        for prefix, name in (
            ("Starting minecraft server version ", "server_starting"),
            ("Done (", "server_ready"),
            ("Stopping server", "server_stopping"),
            ("Saving worlds", "saving_worlds"),
            ("Can't keep up!", "server_lag"),
        ):
            if message.startswith(prefix):
                event = name
                break
        result.append({"time_local": logged_at, "level": level, "event": event})
    return {"status": "ok", "events": result}
