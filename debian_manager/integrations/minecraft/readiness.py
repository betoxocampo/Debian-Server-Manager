"""Small operational snapshot. Never infer that a cloud generation is a local restore target."""

from datetime import UTC, datetime
import re

from debian_manager.integrations.minecraft import backups as minecraft
from debian_manager.integrations.minecraft import status as minecraft_status
from debian_manager.collectors import storage_health
from debian_manager.collectors import system
from debian_manager.admin.policy import BACKUP


def _age(now: datetime, value: str | None) -> int | None:
    try:
        seconds = (now - datetime.fromisoformat(value)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    return int(seconds) if seconds >= 0 else None


def _record(value) -> dict:
    return value if isinstance(value, dict) else {}


def report() -> dict:
    live = minecraft_status.status()
    events = minecraft_status.events(30)
    smart = system.load_report("smart.json")
    observed = _record(system.load_report("security.json").get("minecraft_archives"))
    catalog = minecraft.backups()
    try:
        external = storage_health.external_backups()
    except (ValueError, TypeError, AttributeError):
        external = {}
    return summarize(datetime.now(UTC), live, events, smart, observed, catalog, external)


def summarize(now, live, events, smart, observed, catalog, external) -> dict:
    alerts = []
    count = live.get("online_players")
    if type(count) is not int or count < 0 or live.get("reachable") is not True:
        count = None
    if live.get("status") != "active" or live.get("reachable") is not True:
        alerts.append("paper_not_ready")
    if count is None:
        alerts.append("occupancy_unknown")
    elif count:
        alerts.append("players_online")

    smart_age = _age(now, smart.get("sampled_at"))
    if (smart.get("status") != "ok" or smart.get("health_passed") is not True
            or smart_age is None or smart_age > 3600):
        alerts.append("check_disk_health")
    if smart.get("warnings"):
        alerts.append("smart_warnings")

    archives = observed.get("archives")
    by_name = {row["name"]: row for row in archives[:20] if isinstance(row, dict)
               and isinstance(row.get("name"), str)} if isinstance(archives, list) else {}
    age = _age(now, observed.get("sampled_at"))
    local = None
    for entry in catalog.get("backups", [])[:100]:
        name = entry.get("name")
        if not isinstance(name, str) or not BACKUP.fullmatch(name):
            continue
        meta = by_name.get(name, {})
        if (entry.get("valid") is not True or meta.get("status") != "present"
                or meta.get("last_verification_valid") is not True or observed.get("status") != "ok"
                or meta.get("verified_at") != entry.get("verified_at")
                or _age(now, entry.get("verified_at")) is None or age is None or age > 3600
                or not entry.get("size") or entry.get("size") != meta.get("bytes")):
            continue
        try:
            captured = datetime.strptime(name[10:26], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        if captured <= now:
            local = {"name": name, "verified_at": entry["verified_at"], "captured_at": captured.isoformat(),
                     "age_seconds": int((now - captured).total_seconds())}
            break
    if not local:
        alerts.append("no_confirmed_local_archive")
    elif local["age_seconds"] > 7 * 86400:
        alerts.append("local_older_than_week")

    cloud = _record(_record(external.get("categories")).get("minecraft"))
    generation = cloud.get("last_generation")
    generations = cloud.get("verified_generations")
    if (not isinstance(generation, str) or not re.fullmatch(r"minecraft-\d{8}T\d{6}Z-[a-f0-9]{8}", generation)
            or not isinstance(generations, list) or generation not in generations):
        generation = None
    evidence = _record(_record(_record(external.get("restoration_evidence")).get("minecraft")).get(generation))
    tested = bool(generation and evidence.get("status") == "isolated_restore_verified"
                  and evidence.get("method") == "isolated_extraction"
                  and evidence.get("generation") == generation and evidence.get("category") == "minecraft"
                  and _age(now, evidence.get("verified_at")) is not None)
    age_cloud = _age(now, cloud.get("latest_verified_at"))
    timer = _record(cloud.get("timer")).get("ActiveState")
    if (not generation or external.get("status") != "ok" or cloud.get("status") != "verified"
            or age_cloud is None or age_cloud > 36 * 3600 or timer != "active"
            or type(cloud.get("verified_copies")) is not int or cloud["verified_copies"] < 2):
        alerts.append("check_external_backups")
    if generation and not tested:
        alerts.append("no_restore_evidence_for_latest_external")
    return {
        "status": "attention" if alerts else "ok", "sampled_at": now.isoformat(timespec="seconds"),
        "alerts": alerts,
        "paper": {"state": live.get("status"), "reachable": live.get("reachable"), "online_players": count,
                  "tps_1m": _record(live.get("tps")).get("1m"), "telemetry_at": live.get("sampled_at")},
        "paper_events": {"status": events.get("status"), "recent": events.get("events", [])[-5:]},
        "disk": {key: smart.get(key) for key in ("sampled_at", "health_passed", "warnings")},
        "local": {"observed_at": observed.get("sampled_at"), "last_verified_present": local,
                  "next_check": "test_restore" if local else "system_storage_health"},
        "external": {"status": cloud.get("status", "unknown"), "verified_copies": cloud.get("verified_copies"),
                     "generation": generation, "latest_verified_at": cloud.get("latest_verified_at"),
                     "age_seconds": age_cloud, "timer": timer, "isolated_restore_evidence": tested if generation else None,
                     "restore_channel": "owner_console"},
    }
