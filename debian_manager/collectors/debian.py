"""Debian boot, pressure and maintenance collectors with a fixed unit inventory."""
from debian_manager.config.runtime import INSTALLED, SETTINGS

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re

from debian_manager.collectors import system

MONITORS = {"host": "dsm-host-telemetry", "diagnostics": "dsm-diagnostics-telemetry"}
TIMERS = {
    **{name: f"{unit}.timer" for name, unit in MONITORS.items()},
    "minecraft_backup": "dsm-backup-minecraft.timer",
    "debian_backup": "dsm-backup-debian.timer",
    "tunnel_recovery": "dsm-tunnel-recovery.timer",
}
SERVICES = {
    **{name: unit for name, (unit, user) in system.SERVICES.items() if not user},
    "ipv4": "dsm-minecraft-ipv4.service", "firewall": "dsm-host-firewall.service",
    "broker_socket": "dsm-admin-broker.socket", "mcp_socket": "debian-mcp.socket",
    "security_updates": "unattended-upgrades.service",
}
WORKERS = {
    **{name + "_worker": f"{unit}.service" for name, unit in MONITORS.items()},
    "minecraft_snapshot": "dsm-backup@minecraft.service", "debian_snapshot": "dsm-backup@debian.service",
    "apt": "dsm-apt-refresh.service", "broker": "dsm-admin-broker.service",
    "suspend": "dsm-suspend.timer", "upgrade": "apt-daily-upgrade.service",
}
if INSTALLED:
    expected = {s for s in SERVICES if SETTINGS.enabled(s)} | {"mcp_socket"}
    if SETTINGS.server.remote_admin:
        expected.add("broker_socket")
    SERVICES = {k: v for k, v in SERVICES.items() if k in expected}
    TIMERS = {k: v for k, v in TIMERS.items() if (
        (k == "host" and SETTINGS.server.telemetry) or (k == "diagnostics" and SETTINGS.server.diagnostics)
        or (k.endswith("_backup") and SETTINGS.integrations.backups))}
UNITS = SERVICES | TIMERS | WORKERS
FIELDS = ("Id", "LoadState", "ActiveState", "SubState", "Result", "UnitFileState", "NRestarts",
          "ExecMainStatus", "ActiveEnterTimestamp", "InactiveEnterTimestamp")
RUN = Path("/run")


def units() -> dict:
    code, raw = system.command(["/usr/bin/systemctl", "--no-pager", "show", "--property=" + ",".join(FIELDS),
                                "--", *UNITS.values()], timeout=5)
    # A missing transient timer may give a nonzero exit even when the other records are complete.
    found = {}
    if code is not None:
        for group in raw.split("\n\n")[:len(UNITS)]:
            values = dict(line.split("=", 1) for line in group.splitlines() if "=" in line)
            if values.get("Id") in UNITS.values():
                found[values["Id"]] = {key: values.get(key) or None for key in FIELDS[1:]}
    return {name: found.get(unit, {}) for name, unit in UNITS.items()}


def _exists(path: Path) -> bool | None:
    try:
        path.stat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def reboot_info() -> dict:
    try:
        target = Path(os.readlink("/vmlinuz")).name.removeprefix("vmlinuz-")
        if not re.fullmatch(r"[0-9][a-zA-Z0-9.+_-]{1,100}", target):
            target = None
    except OSError:
        target = None
    current = os.uname().release
    packages = None
    try:
        with (RUN / "reboot-required.pkgs").open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) <= 8192:
            packages = sorted({name for name in raw.decode("ascii").splitlines()
                               if re.fullmatch(r"[a-z0-9][a-z0-9.+:-]{1,99}", name)})[:32]
    except (OSError, UnicodeError):
        pass
    booted = next((line.split()[1] for line in system.read("/proc/stat").splitlines()
                   if re.fullmatch(r"btime [0-9]{1,11}", line)), None)
    return {"booted_at": datetime.fromtimestamp(int(booted), UTC).isoformat() if booted else None,
            "kernel_running": current, "kernel_link": target,
            "kernel_matches_link": current == target if target else None,
            "reboot_marker": _exists(RUN / "reboot-required"), "packages": packages,
            "shutdown_scheduled": _exists(RUN / "systemd/shutdown/scheduled")}


def pressure() -> dict:
    result = {}
    for category in ("cpu", "memory", "io"):
        sample = system.read(f"/proc/pressure/{category}")
        match = re.search(r"^some avg10=[0-9.]+ avg60=(\d{1,3}\.\d+) ", sample, re.M)
        result[category] = float(match[1]) if match and float(match[1]) <= 100 else None
    return result


def health() -> dict:
    boot = reboot_info()
    states = units()
    code, failed = system.json_command(["/usr/bin/systemctl", "list-units", "--failed", "--no-pager", "--output=json"])
    failed_count = len(failed) if code == "ok" and isinstance(failed, list) else None
    _, overall = system.command(["/usr/bin/systemctl", "is-system-running"], timeout=3)
    overall = overall.strip()
    if overall not in {"initializing", "starting", "running", "degraded", "maintenance", "stopping", "offline"}:
        overall = None
    checks = []
    if failed_count != 0 or overall != "running":
        checks.append("inspect_units")
    if boot["reboot_marker"] or boot["kernel_matches_link"] is False:
        checks.append("review_reboot")
    if boot["shutdown_scheduled"] or states["suspend"].get("ActiveState") == "active":
        checks.append("power_change_pending")
    inactive = [key for key in (*SERVICES, *TIMERS) if states[key].get("ActiveState") != "active"]
    if inactive:
        checks.append("check_expected_units")
    failed_workers = [key for key in WORKERS if states[key].get("Result") not in (None, "success")]
    if failed_workers:
        checks.append("inspect_worker_results")
    try:
        fs = os.statvfs("/")
        available = fs.f_bavail * fs.f_frsize
        inode_percent = round(100 * fs.f_favail / fs.f_files, 2) if fs.f_files else None
    except OSError:
        available = inode_percent = None
    if available is None or available < 4 * 1024**3 or inode_percent is None or inode_percent < 5:
        checks.append("check_root_capacity")
    psi = pressure()
    if any(value is not None and value >= 10 for value in psi.values()):
        checks.append("resource_pressure")
    smart = system.load_report("smart.json")
    if SETTINGS.server.smart_device and (smart.get("warnings") or smart.get("health_passed") is not True):
        checks.append("inspect_storage_health")
    actions = [key for key in MONITORS if key in TIMERS
               and states[key].get("ActiveState") in ("failed", "inactive")
               and states[key].get("UnitFileState") == "enabled"]
    return {"status": "attention" if checks else "ok", "sampled_at": system.now(), "boot": boot,
            "system_state": overall, "failed_unit_count": failed_count, "checks": checks,
            "inactive_or_unknown": inactive, "worker_failures": failed_workers, "resumable_monitors": actions,
            "root_available_bytes": available, "free_inodes_percent": inode_percent, "psi_some_avg60": psi,
            "units": states}


def maintenance_workers() -> dict:
    current = units()
    keys = ("apt", "upgrade", "minecraft_snapshot", "debian_snapshot")
    return {"active_workers": [name for name in keys if current[name].get("ActiveState") in
                                {"activating", "active", "deactivating", "reloading"}],
            "unknown_workers": [name for name in keys if not current[name].get("ActiveState")]}


def maintenance() -> dict:
    audit, report = system.command(["/usr/bin/dpkg", "--audit"], timeout=8)
    updates = system.updates()
    workers = maintenance_workers()
    ok = (audit == 0 and not report.strip() and updates.get("status") == "ok"
          and not workers["active_workers"] and not workers["unknown_workers"])
    return {"status": "ok" if ok else "attention",
            "sampled_at": system.now(), "dpkg": ("issues" if report.strip() else "clean") if audit == 0 else "unknown",
            "updates": updates, "boot": reboot_info(), **workers}


def collect_incidents() -> dict:
    """Privileged host telemetry only. Classify messages, never save the source journal or unit arguments."""
    categories = (
        ("out of memory", "out_of_memory"), ("oom-kill", "out_of_memory"),
        ("i/o error", "io_error"), ("ext4-fs error", "filesystem_error"),
        ("read-only file system", "read_only_filesystem"), ("no space left", "storage_full"),
        ("timed out", "timeout"), ("segfault", "process_crash"), ("failed", "failure"),
    )
    allowed = {unit: key for key, unit in UNITS.items()}
    result = {"sampled_at": system.now()}
    matches = ["_TRANSPORT=kernel", "+", *[f"_SYSTEMD_UNIT={unit}" for unit in allowed],
               "+", *[f"UNIT={unit}" for unit in allowed]]
    for label, boot in (("current", "0"), ("previous", "-1")):
        code, raw = system.command(["/usr/bin/journalctl", "--no-pager", "--quiet", "--output=json",
                                    "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,_TRANSPORT,UNIT",
                                    f"--boot={boot}", "--priority=warning", "--lines=120", *matches], timeout=4)
        events = []
        for line in raw.splitlines() if code == 0 else ():
            try:
                row = json.loads(line)
                source = "kernel" if row.get("_TRANSPORT") == "kernel" else allowed.get(
                    row.get("UNIT") or row.get("_SYSTEMD_UNIT"))
                if not source or row.get("PRIORITY") not in ("0", "1", "2", "3", "4"):
                    continue
                stamp = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC).isoformat()
                message = str(row.get("MESSAGE", "")).casefold()
                kind = next((kind for token, kind in categories if token in message), "warning_or_error")
                events.append({"at": stamp, "source": source, "priority": int(row["PRIORITY"]), "kind": kind})
            except (KeyError, TypeError, ValueError, OSError, OverflowError, AttributeError):
                continue
        result[label] = {"status": "unavailable" if code != 0 else "ok" if events else "no_matching_events",
                         "events": events[-25:]}
    return result


def incidents(boot: str, limit: int) -> dict:
    if boot not in ("current", "previous") or type(limit) is not int or not 1 <= limit <= 25:
        raise ValueError("invalid_incident_filter")
    data = system.load_report("debian-incidents.json")
    report = data.get(boot, {})
    sampled = data.get("sampled_at")
    current_boot = reboot_info()["booted_at"]
    try:
        stamp = datetime.fromisoformat(sampled)
        age = (datetime.now(UTC) - stamp).total_seconds()
        fresh = current_boot and stamp >= datetime.fromisoformat(current_boot) and 0 <= age <= 300
    except (ValueError, TypeError, OverflowError):
        fresh = False
    if not fresh:
        return {"sampled_at": sampled, "boot": boot, "status": "stale" if sampled else "unavailable", "events": []}
    return {"sampled_at": sampled, "boot": boot, "status": report.get("status", "unavailable"),
            "events": report.get("events", [])[-limit:]}
