"""Publish bounded observations from separate local systemd identities."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import argparse
import grp
import json
import os
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from debian_manager.collectors import debian
from debian_manager.integrations.codex import projects as git_projects
from debian_manager.integrations.minecraft import operations as minecraft
from debian_manager.integrations.minecraft import status as minecraft_status
from debian_manager.collectors import network
from debian_manager.collectors import security_status
from debian_manager.collectors import storage_health
from debian_manager.collectors import system

VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-+][\w.]+)?$")
TPS = re.compile(r"last 1m, 5m, 15m:\s*\*?(\d+(?:\.\d+)?),\s*\*?(\d+(?:\.\d+)?),\s*\*?(\d+(?:\.\d+)?)")
MSPT = re.compile(r"(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)")
from debian_manager.integrations.minecraft.parsers import PLAYER_LIST


def publish(path: Path, data: dict, mode: int = 0o640) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
            stream.flush()
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), 0, grp.getgrnam("dsm-mcp").gr_gid)
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def minecraft_report() -> dict:
    result = {"sampled_at": system.now(), "expires_at": time.time() + 180}
    try:
        result["events"] = minecraft_status.collect_events()
        result["event_root"] = str(minecraft_status.ROOT)
    except OSError:
        pass  # The log can be absent during startup or rotation.
    if system.service_status("minecraft").get("ActiveState") != "active":
        return result
    for command in ("list", "tps", "mspt"):
        try:
            response = re.sub(r"§.", "", minecraft.rcon_command(command)["response"]).strip()
        except (OSError, ValueError, RuntimeError):
            continue
        if command == "list" and (match := PLAYER_LIST.fullmatch(response)):
            result["player_count"] = int(match[1])
            names = match[2].split(",")
            result["players"] = [name.strip() for name in names if minecraft._NAME.fullmatch(name.strip())][:100]
        elif command == "tps" and (match := TPS.search(response)):
            result["tps"] = dict(zip(("1m", "5m", "15m"), map(float, match.groups()), strict=True))
        elif command == "mspt" and (matches := MSPT.findall(response)):
            if len(matches) == 3:
                result["mspt"] = {
                    window: {"average": float(average), "min": float(low), "max": float(high)}
                    for window, (average, low, high) in zip(("5s", "10s", "1m"), matches, strict=True)
                }
    return result


def report_due(data: dict, seconds: int) -> bool:
    try:
        age = (datetime.now(UTC) - datetime.fromisoformat(data["sampled_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return True
    return not 0 <= age < seconds


def noip_report() -> dict:
    code, raw = system.command([
        "/usr/bin/journalctl", "--unit=noip-duc.service", "--unit=dsm-noip-once.service", "--output=json", "--lines=200",
        "--quiet", "--no-pager",
    ])
    last = None
    for line in raw.splitlines() if code == 0 else ():
        try:
            item = json.loads(line)
            message = str(item.get("MESSAGE", ""))
            if re.search(r"\b(?:successfully updated|update successful|updated hostname)\b", message, re.I):
                last = datetime.fromtimestamp(int(item["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC).isoformat()
        except (KeyError, ValueError, TypeError, OSError):
            continue
    return {"last_update": last, "sampled_at": system.now()}


def codex_report() -> dict:
    command = str(Path.home() / ".local/bin/codex")
    code, raw = system.command([command, "app-server", "daemon", "version"])
    output = {"loaded_sessions": None, "active_sessions": None}
    if code == 0:
        try:
            payload = json.loads(raw)
            state = payload.get("status")
            output["daemon"] = state if state in {"running", "stopped", "unmanaged", "unavailable"} else "unknown"
            for src, dst in (
                ("cliVersion", "version"), ("appServerVersion", "app_server_version"),
                ("managedCodexVersion", "managed_version"),
            ):
                value = payload.get(src)
                if isinstance(value, str) and VERSION.fullmatch(value):
                    output[dst] = value
        except (ValueError, TypeError):
            pass
    code, raw = system.command([
        "/usr/bin/ps", "-u", str(os.getuid()), "-o", "comm=,%cpu=,rss=",
    ])
    resources = [fields for line in raw.splitlines() if len(fields := line.split()) == 3 and fields[0] == "codex"]
    return {
        "status": {
            **output, "remote_control": system.service_status("codex").get("ActiveState"),
            "sampled_at": system.now(), "processes": len(resources) if code == 0 else None,
            "rss_bytes_sum": sum(int(fields[2]) * 1024 for fields in resources) if code == 0 else None,
            "cpu_lifetime_percent_sum": round(sum(float(fields[1]) for fields in resources), 1) if code == 0 else None,
            "events": system.service_events("codex", 15).get("events", []),
        },
        "projects": git_projects.collect_projects(),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("report", choices=("host", "diagnostics", "owner"))
    args = parser.parse_args()
    if args.report == "host":
        if os.geteuid() != 0:
            parser.error("root required")
        if SETTINGS.minecraft.enabled:
            publish(system.STATE / "minecraft.json", minecraft_report())
        links = network.history_sample(
            network.links(detail=False), system.load_report("network-history.json"),
            system.read("/proc/sys/kernel/random/boot_id"),
        )
        if links is not None:
            publish(system.STATE / "network-history.json", links)
        if SETTINGS.integrations.noip:
            latest = noip_report()
            if latest["last_update"] is None:
                latest["last_update"] = system.load_report("noip.json").get("last_update")
            publish(system.STATE / "noip.json", latest)
        sample = system.snapshot()
        history = system.load_report("history.json").get("samples", [])
        history = [
            *history[-59:],
            {"sampled_at": sample["sampled_at"], "cpu_percent": sample["cpu_percent"],
             "memory_percent": sample["memory"]["percent"]},
        ]
        publish(system.STATE / "history.json", {"samples": history})
        publish(
            system.STATE / "journald.json",
            {name: system.service_events(name, 35) for name, (_, user) in system.SERVICES.items() if not user and SETTINGS.enabled(name)},
        )
        publish(system.STATE / "debian-incidents.json", debian.collect_incidents())
    elif args.report == "diagnostics":
        if os.geteuid() != 0:
            parser.error("root required")
        smart = system.load_report("smart.json")
        status = smart.get("status")
        interval = 1800 if status in {"ok", "partial"} else 300
        if (status == "ok" and "model" not in smart) or report_due(smart, interval):
            publish(system.STATE / "smart.json", storage_health.collect_smart())
        if report_due(system.load_report("security.json"), 600):
            publish(system.STATE / "security.json", security_status.host_report())
    else:
        publish(system.STATE / "owner/codex.json", codex_report(), 0o640)


if __name__ == "__main__":
    main()
