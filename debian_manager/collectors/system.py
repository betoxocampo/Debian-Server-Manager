"""Bounded read-only Debian collectors. Values come from the running host."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

SERVICES = {
    "minecraft": (SETTINGS.minecraft.service, False),
    "noip": ("noip-duc.service", False),
    "tailscale": ("tailscaled.service", False),
    "codex": ("codex-remote-control.service", True),
    "tunnel": ("openai-tunnel.service", False),
    "manager": ("debian-mcp.service", False),
    "ssh": ("ssh.service", False),
}
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}
for key in ("HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
    if key in os.environ:
        ENV[key] = os.environ[key]


def read(path: str | Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def command(args: list[str], timeout: float = 4) -> tuple[int | None, str]:
    try:
        result = subprocess.run(
            args, env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return result.returncode, result.stdout[:262144].decode("utf-8", "replace")


def json_command(args: list[str], timeout: float = 4) -> tuple[str, dict | list | None]:
    if not Path(args[0]).exists():
        return "unavailable", None
    code, raw = command(args, timeout=timeout)
    if code == 0:
        try:
            data = json.loads(raw)
            if isinstance(data, (dict, list)):
                return "ok", data
        except ValueError:
            pass
    return "error", None


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _cpu_ticks() -> dict[str, tuple[int, int]]:
    result = {}
    for line in read("/proc/stat").splitlines():
        fields = line.split()
        if not fields or not re.fullmatch(r"cpu[0-9]*", fields[0]):
            continue
        ticks = list(map(int, fields[1:9]))
        result[fields[0]] = (sum(ticks), ticks[3] + ticks[4])
    return result


def _cpu_percent(start: tuple[int, int] | None, end: tuple[int, int]) -> float | None:
    if start is None:
        return None
    total = end[0] - start[0]
    idle = end[1] - start[1]
    if total <= 0:
        return None
    return round(100 * max(0, min(1, 1 - idle / total)), 1)


def _frequency(core: str) -> float | None:
    directory = Path("/sys/devices/system/cpu") / core / "cpufreq"
    for name in ("scaling_cur_freq", "cpuinfo_cur_freq"):
        current = read(directory / name)
        if current.isdecimal():
            return int(current) / 1000
    return None


def _network_counters() -> dict[str, tuple[int, int]]:
    devices = {}
    for line in read("/proc/net/dev").splitlines()[2:]:
        name, _, values = line.partition(":")
        fields = values.split()
        if len(fields) >= 16:
            devices[name.strip()] = (int(fields[0]), int(fields[8]))
    return devices


def _network_rates(start: dict, end: dict, elapsed: float) -> list[dict]:
    interfaces = []
    for name, (received, sent) in end.items():
        rates = (None, None)
        if name in start and elapsed > 0:
            rates = tuple(
                round((after - before) / elapsed) if after >= before else None
                for before, after in zip(start[name], (received, sent), strict=True)
            )
        interfaces.append({
            "name": name, "state": read(Path("/sys/class/net") / name / "operstate") or None,
            "rx_bytes": received, "tx_bytes": sent,
            "rx_bytes_per_second": rates[0], "tx_bytes_per_second": rates[1],
        })
    return interfaces


def _capacity(total: int, used: int, available: int) -> dict:
    return {
        "total_bytes": total, "used_bytes": used, "available_bytes": available,
        "percent": round(100 * used / total, 1) if total else None,
    }


def memory() -> dict:
    values = {}
    for line in read("/proc/meminfo").splitlines():
        key, _, value = line.partition(":")
        if value.endswith("kB"):
            values[key] = int(value.split()[0]) * 1024
    total, available = values["MemTotal"], values["MemAvailable"]
    sw_total, sw_free = values["SwapTotal"], values["SwapFree"]
    return {
        "memory": _capacity(total, total - available, available),
        "swap": _capacity(sw_total, sw_total - sw_free, sw_free),
    }


def temperatures() -> list[dict]:
    results = []
    for hardware in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        driver = read(hardware / "name") or "hwmon"
        for path in sorted(hardware.glob("temp[0-9]*_input")):
            raw = read(path)
            if not re.fullmatch(r"-?\d+", raw):
                continue
            label = read(path.with_name(path.name.replace("_input", "_label")))
            results.append({
                "name": label or driver, "source": driver,
                "sensor": hardware.name + "/" + path.name,
                "role": "cpu" if driver in {"k10temp", "coretemp", "zenpower", "cpu_thermal"} else None,
                "celsius": int(raw) / 1000,
            })
    return results


def _storage() -> list[dict]:
    records = []
    for mount in ("/", "/boot", "/boot/efi", "/home", "/var", "/opt"):
        if mount != "/" and not os.path.ismount(mount):
            continue
        stat = os.statvfs(mount)
        total = stat.f_blocks * stat.f_frsize
        used = (stat.f_blocks - stat.f_bfree) * stat.f_frsize
        available = stat.f_bavail * stat.f_frsize
        records.append({"mount": mount, **_capacity(total, used, available)})
    return records


def disks() -> dict:
    fields = "NAME,SIZE,TYPE,ROTA,FSTYPE,MOUNTPOINTS"
    code, raw = command(["/usr/bin/lsblk", "-bJ", "-o", fields])
    devices = json.loads(raw)["blockdevices"] if code == 0 else []
    smart = load_report("smart.json")
    return {
        "devices": devices, "storage": _storage(),
        "smart": smart or {
            "status": "unavailable",
            "smartctl_installed": shutil.which("smartctl", path=ENV["PATH"]) is not None,
        },
    }


def snapshot() -> dict:
    cpu_start = _cpu_ticks()
    net_start = _network_counters()
    start = time.monotonic()
    time.sleep(0.25)
    net_end = _network_counters()
    elapsed = time.monotonic() - start
    cpu_end = _cpu_ticks()
    usage = {key: _cpu_percent(cpu_start.get(key), value) for key, value in cpu_end.items()}
    boot = next(
        (int(line.split()[1]) for line in read("/proc/stat").splitlines() if line.startswith("btime ")),
        None,
    )
    old_uptime = read("/proc/uptime").split()
    return {
        "sampled_at": now(), "hostname": socket.gethostname(),
        "cpu_percent": usage.get("cpu"),
        "cores": [
            {"id": int(key[3:]), "percent": percent, "mhz": _frequency(key)}
            for key, percent in usage.items() if key != "cpu"
        ],
        **memory(),
        "temperatures": temperatures(),
        "load": list(os.getloadavg()),
        "uptime_seconds": float(old_uptime[0]) if old_uptime else None,
        "booted_at": datetime.fromtimestamp(boot, UTC).isoformat() if boot else None,
        "storage": _storage(), "network": _network_rates(net_start, net_end, elapsed),
    }


def processes(limit: int = 15) -> dict:
    if not 1 <= limit <= 40:
        raise ValueError("limit must be between 1 and 40")
    code, raw = command([
        "/usr/bin/ps", "-e", "-o", "pid=,comm=,%cpu=,%mem=,rss=,etime=",
        "--sort=-%cpu",
    ])
    rows = []
    for line in raw.splitlines()[:limit] if code == 0 else ():
        pid, rest = line.strip().split(maxsplit=1)
        name, cpu, ram, rss, age = rest.rsplit(maxsplit=4)
        rows.append({
            "pid": int(pid), "name": name, "cpu_lifetime_percent": float(cpu),
            "memory_percent": float(ram), "rss_bytes": int(rss) * 1024, "elapsed": age,
        })
    return {"status": "ok" if code == 0 else "unavailable", "processes": rows}


def _unit(service: str) -> tuple[str, bool]:
    try:
        return SERVICES[service]
    except KeyError:
        raise ValueError("unknown managed service") from None


def service_status(service: str) -> dict:
    if INSTALLED and not SETTINGS.enabled(service):
        return {"status": "disabled"}
    unit, user = _unit(service)
    cmd = ["/usr/bin/systemctl", "--no-pager"]
    if user:
        cmd.append("--user")
    fields = (
        "LoadState", "ActiveState", "SubState", "UnitFileState", "Result",
        "MainPID", "NRestarts", "ActiveEnterTimestamp", "ExecMainStatus",
    )
    code, raw = command([*cmd, "show", *(f"--property={field}" for field in fields), "--", unit])
    if code != 0 and service == "codex":
        saved = load_report("codex.json", owner=True).get("status", {})
        if saved.get("remote_control"):
            return {
                "unit": unit, "scope": "user", "status": "ok", "source": "owner_telemetry",
                "ActiveState": saved["remote_control"], "sampled_at": saved.get("sampled_at"),
            }
    return {
        "unit": unit, "scope": "user" if user else "system",
        "status": "ok" if code == 0 else "unavailable",
        **{key: value for key, sep, value in (line.partition("=") for line in raw.splitlines()) if sep and key in fields},
    }


def local_unit(unit: str, fields: tuple[str, ...]) -> dict:
    code, raw = command([
        "/usr/bin/systemctl", "--no-pager", "show", *(f"--property={field}" for field in fields), "--", unit,
    ])
    values = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line) if code == 0 else {}
    return {"status": "ok" if code == 0 else "unavailable", **{key: values.get(key) or None for key in fields}}


def continuity_units() -> dict:
    fields = ("LoadState", "ActiveState", "SubState", "NRestarts", "Result")
    return {
        "ipv4_failover": local_unit("dsm-minecraft-ipv4.service", fields),
        "minecraft_backup": local_unit("dsm-backup@minecraft.service", fields),
        "debian_backup": local_unit("dsm-backup@debian.service", fields),
    }


def _journal_event(message: str) -> str:
    msg = message.casefold()
    for marker, event in (
        ("dispatcher forwarded", "mcp_request_forwarded"),
        ("poller started", "tunnel_poller_started"),
        ("tunnel metadata fetched", "tunnel_metadata_fetched"),
        ("update successful", "dns_update_successful"),
        ("got new ip", "public_ip_changed"),
        ("accepted publickey", "ssh_public_key_accepted"),
        ("accepted password", "ssh_password_accepted"),
        ("failed password", "ssh_password_rejected"),
        ("failed publickey", "ssh_public_key_rejected"),
        ("invalid user", "ssh_unknown_user"),
        ("started", "started"), ("stopped", "stopped"), ("failed", "failure"),
        ("error", "error"), ("timeout", "timeout"),
    ):
        if marker in msg:
            return event
    return "activity"


def service_events(service: str, limit: int = 20) -> dict:
    if not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    if INSTALLED and not SETTINGS.enabled(service):
        return {"status": "disabled"}
    unit, user = _unit(service)
    args = ["/usr/bin/journalctl", "--no-pager", "--quiet", "--output=json", f"--lines={limit}"]
    args += ["--user", f"--user-unit={unit}"] if user else [f"--unit={unit}"]
    code, raw = command(args)
    rows = []
    for line in raw.splitlines() if code == 0 else ():
        try:
            row = json.loads(line)
            stamp = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC).isoformat()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        rows.append({
            "sampled_at": stamp, "priority": row.get("PRIORITY"),
            "event": _journal_event(str(row.get("MESSAGE", ""))),
        })
    if not rows and not user:
        report = load_report("journald.json").get(service, {})
        if isinstance(report, dict):
            rows = report.get("events", [])[-limit:]
    if not rows and service == "codex":
        rows = load_report("codex.json", owner=True).get("status", {}).get("events", [])[-limit:]
    status = "ok" if rows else "empty_or_unavailable"
    return {"unit": unit, "status": status, "events": rows}


def connectivity() -> dict:
    code, raw = command(["/usr/sbin/ip", "-j", "route", "show", "default"])
    routes = json.loads(raw) if code == 0 else []
    interfaces = [
        {"interface": row.get("dev"), "metric": row.get("metric"), "gateway": row.get("gateway")}
        for row in routes
    ]
    for row in interfaces:
        if row["gateway"]:
            rc, _ = command(["/usr/bin/ping", "-n", "-q", "-c", "1", "-W", "1", row["gateway"]], timeout=2)
            row["icmp_response"] = rc == 0 if rc is not None else None
    return {"default_routes": interfaces, "status": "ok" if code == 0 else "unavailable"}


def timers() -> dict:
    code, raw = command([
        "/usr/bin/systemctl", "list-timers", "--all", "--no-legend", "--no-pager", "--output=json",
    ])
    if code != 0:
        return {"status": "unavailable", "timers": []}
    return {"status": "ok", "timers": json.loads(raw)}


def updates() -> dict:
    code, raw = command(["/usr/bin/apt-get", "-s", "-q", "upgrade"], timeout=12)
    packages = []
    for line in raw.splitlines() if code == 0 else ():
        if match := re.match(r"^Inst (\S+)(?: \[([^]]+)\])? \((\S+)", line):
            packages.append({"name": match[1], "installed": match[2], "candidate": match[3]})
    stamps = []
    for path in Path("/var/lib/apt/lists").glob("*InRelease"):
        try:
            stamps.append(path.stat().st_mtime)
        except OSError:
            continue
    return {
        "status": "ok" if code == 0 else "unavailable",
        "index_newest_at": datetime.fromtimestamp(max(stamps), UTC).isoformat() if stamps else None,
        "count": len(packages) if code == 0 else None,
        "packages": packages[:100],
    }


STATE = Path("/var/lib/debian-server-manager")


def load_report(name: str, *, owner: bool = False) -> dict:
    if INSTALLED and ((owner and not SETTINGS.codex.enabled) or
                      (name == "backup-external.json" and not SETTINGS.integrations.backups) or
                      (name == "minecraft.json" and not SETTINGS.minecraft.enabled) or
                      (name == "noip.json" and not SETTINGS.integrations.noip)):
        return {}
    path = (STATE / "owner" if owner else STATE) / name
    try:
        with path.open("rb") as stream:
            raw = stream.read(262145)
        if len(raw) > 262144:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def tunnel_resource() -> str:
    code, raw = command([
        "/usr/bin/systemctl", "show", "--property=Environment", "--value", "openai-tunnel.service",
    ])
    if code == 0:
        for item in shlex.split(raw):
            key, sep, value = item.partition("=")
            if sep and key == "CONTROL_PLANE_TUNNEL_ID" and re.fullmatch(r"tunnel_[a-zA-Z0-9_-]{8,150}", value):
                return f"https://api.openai.com/v1/mcp/{value}"
    raise ValueError("La unidad del túnel no contiene un identificador válido.")
