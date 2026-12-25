"""SMART and backup observations. Device and account identifiers are omitted."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import json
import re
import stat
from datetime import UTC, datetime
from pathlib import Path

from debian_manager.integrations.minecraft import backups as minecraft
from debian_manager.collectors import system

DEVICE = Path(SETTINGS.server.smart_device) if SETTINGS.server.smart_device else None
SMARTD = Path("/var/lib/smartmontools")
TREND_IDS = (5, 9, 169, 175, 181, 187, 194, 196, 197, 198, 199, 232)
TREND_LIMIT = 168


def smartd_history(serial: str | None) -> list[dict]:
    if not serial:
        return []
    csv = next((path for path in SMARTD.glob("*.csv") if serial in path.name), None)
    if csv is None:
        return []
    try:
        with csv.open("rb") as stream:
            offset = max(0, stream.seek(0, 2) - 256_000)
            stream.seek(offset)
            if offset:
                stream.readline()
            raw = stream.read(256_000).decode("ascii", "replace")
    except OSError:
        return []
    samples = []
    for line in raw.splitlines():
        date, _, fields = line.partition(";")
        try:
            stamp = datetime.strptime(date, "%Y-%m-%d %H:%M:%S").astimezone(UTC)
        except ValueError:
            continue
        counters = {
            str(int(match[1])): int(match[2]) for match in re.finditer(r"\t(\d+);\d+;(\d+);?", fields)
            if int(match[1]) in TREND_IDS
        }
        if counters:
            samples.append({"sampled_at": stamp.isoformat(), "attributes_raw": counters})
    if len(samples) <= TREND_LIMIT:
        return samples
    stride = (len(samples) - 2) // (TREND_LIMIT - 2) + 1
    return [*samples[:-1:stride], samples[-1]]


def _temperature(reading: dict, entries: list) -> int | None:
    # Some drives report an SCT current of zero below their own power-cycle minimum.
    current = reading.get("current")
    minimum = reading.get("power_cycle_min")
    if type(current) is int and (type(minimum) is not int or current >= minimum):
        return current
    for item in entries:
        if item.get("id") == 194 and item.get("name") == "Temperature_Celsius":
            value = item.get("raw", {}).get("value")
            # Do not interpret packed vendor counters as degrees.
            if type(value) is int and -40 <= value <= 125:
                return value
    return None


def smart_details(data: dict, exit_code: int) -> dict:
    entries = data.get("ata_smart_attributes", {}).get("table", [])
    error = data.get("ata_smart_error_log", {}).get("extended", {})
    self_test = data.get("ata_smart_self_test_log", {}).get("extended", {})
    rows = []
    for item in error.get("table", [])[:16]:
        description = item.get("error_description") or ""
        classes = re.findall(r"\b(?:UNC|ICRC|ABRT|IDNF|AMNF|TK0NF|WP)\b", description)
        rows.append({"number": item.get("error_number"), "lifetime_hours": item.get("lifetime_hours"),
                     "classes": classes, "state": item.get("device_state", {}).get("string")})
    statistics = [
        {"page": page.get("number"), "name": item.get("name"), "value": item.get("value")}
        for page in data.get("ata_device_statistics", {}).get("pages", [])[:16]
        for item in page.get("table", [])[:48]
    ]
    self_tests = [
        {"type": row.get("type", {}).get("string"), "status": row.get("status", {}).get("string"),
         "passed": row.get("status", {}).get("passed"), "lifetime_hours": row.get("lifetime_hours")}
        for row in self_test.get("table", [])[:16]
    ]
    warnings = []
    if data.get("smart_status", {}).get("passed") is False:
        warnings.append("smart_threshold_failed")
    if any("UNC" in row["classes"] for row in rows):
        warnings.append("uncorrectable_read_in_ata_log")
    if isinstance(error.get("count"), int) and error["count"] >= 65535:
        warnings.append("ata_error_counter_at_or_above_65535")
    for identifier, indicator in ((5, "firmware_reallocation_reported"), (187, "firmware_uncorrectable_reported")):
        if any(item.get("id") == identifier and isinstance(raw := item.get("raw", {}).get("value"), int) and raw > 0
               for item in entries):
            warnings.append(indicator)
    return {
        "status": "ok" if data else "error", "sampled_at": system.now(), "device": str(DEVICE) if DEVICE else None,
        "model": data.get("model_name"), "family": data.get("model_family"), "firmware": data.get("firmware_version"),
        "capacity_bytes": data.get("user_capacity", {}).get("bytes"), "exit_flags": exit_code,
        "health_passed": data.get("smart_status", {}).get("passed"),
        "warnings": warnings,
        "temperature_celsius": _temperature(data.get("temperature", {}), entries),
        "power_on_hours": data.get("power_on_time", {}).get("hours"), "power_cycles": data.get("power_cycle_count"),
        "smart_support": {"available": data.get("smart_support", {}).get("available"),
                          "enabled": data.get("smart_support", {}).get("enabled")},
        "attributes": [
            {"id": item["id"], "name": item.get("name"), "raw": item.get("raw", {}).get("value"),
             "normalized": item.get("value"), "worst": item.get("worst"), "threshold": item.get("thresh"),
             "when_failed": item.get("when_failed") or None}
            for item in entries[:80] if isinstance(item.get("id"), int)
        ],
        "ata_error_log": {"status": "ok" if error else "unsupported", "reported_count": error.get("count"),
                          "retained_count": error.get("logged_count"), "entries": rows},
        "self_tests": {"status": "ok" if self_test else "unsupported", "entries": self_tests},
        "statistics": statistics,
        "sata_phy_counters": [
            {"name": row.get("name"), "value": row.get("value")}
            for row in data.get("sata_phy_event_counters", {}).get("table", [])[:32]
        ],
    }


def collect_smart() -> dict:
    base = {"sampled_at": system.now(), "device": str(DEVICE) if DEVICE else None}
    if not DEVICE or not DEVICE.exists() or not Path("/usr/sbin/smartctl").exists():
        return {**base, "status": "unavailable"}
    code, output = system.command(["/usr/sbin/smartctl", "-x", "-j", str(DEVICE) if DEVICE else None], timeout=12)
    if code is None:
        return {**base, "status": "error", "reason": "command_failed_or_timed_out"}
    try:
        data = json.loads(output)
        if data.get("smart_support", {}).get("available") is False:
            return {**base, "status": "unsupported", "exit_flags": code}
        if code & 0b11:
            return {**base, "status": "error", "exit_flags": code}
        result = smart_details(data, code)
        if code & 0b100:
            result["status"] = "partial"
        history = smartd_history(data.get("serial_number"))
        result["history"] = history
        result["changes"] = [
            {"id": int(key), "first_raw": before, "latest_raw": after}
            for key, before in history[0]["attributes_raw"].items()
            if (after := history[-1]["attributes_raw"].get(key)) is not None and before != after
        ] if len(history) >= 2 else []
        return result
    except (TypeError, ValueError, AttributeError, KeyError):
        return {**base, "status": "error", "reason": "invalid_smart_output"}


def report() -> dict:
    storage = system.disks()
    external = external_backups()
    debian = external["categories"].get("debian", {})
    storage["backups"] = {
        "minecraft": minecraft.backups(),
        "minecraft_archive_observations": system.load_report("security.json").get(
            "minecraft_archives", {"status": "unavailable"},
        ),
        "debian": {"status": "available_via_onedrive" if debian.get("latest_verified_at") else "not_observed"},
        "external": external,
    }
    return storage


def external_backups() -> dict:
    if INSTALLED and not SETTINGS.integrations.backups:
        return {"status": "disabled", "provider": None, "categories": {}}
    saved = system.load_report("backup-external.json")
    if not saved:
        return {"status": "not_observed", "provider": None, "categories": {}}
    for category in ("minecraft", "debian"):
        record = saved.setdefault("categories", {}).setdefault(category, {})
        unit = system.local_unit(f"dsm-backup-{category}.timer", ("ActiveState", "NextElapseUSecRealtime"))
        record["timer"] = unit
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(record["last_success_at"])).total_seconds()
        except (KeyError, ValueError, TypeError):
            age = None
        record["age_seconds"] = round(age) if age is not None and age >= 0 else None
    return {"status": "ok", "format": None, **saved}


def backup_archive_observations(config: minecraft.Config = minecraft.DEFAULT) -> dict:
    catalog = minecraft.backups(config)
    rows = []
    for entry in catalog["backups"][:20]:
        name = entry["name"]
        if not minecraft._ARCHIVE.fullmatch(name):
            continue
        status, size = "unavailable", None
        try:
            info = (config.backup_dir / name).lstat()
            if stat.S_ISREG(info.st_mode):
                size = info.st_size
                status = "present" if entry.get("size") in (None, size) else "size_mismatch"
            else:
                status = "not_regular"
        except FileNotFoundError:
            status = "missing"
        except OSError:
            pass
        rows.append({"name": name, "status": status, "bytes": size,
                     "verified_at": entry.get("verified_at"), "last_verification_valid": entry.get("valid")})
    return {"status": catalog["status"], "sampled_at": system.now(), "archives": rows}
