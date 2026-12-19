"""Read-only host networking observations and sampled link transitions."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import ipaddress
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from debian_manager.integrations import tunnel
from debian_manager.integrations.minecraft import status as minecraft_status
from debian_manager.collectors import system

NET = Path("/sys/class/net")
ROUTE_TARGETS = {"ipv4": "1.1.1.1", "ipv6": "2606:4700:4700::1111"}
COUNTERS = (
    "rx_bytes", "rx_packets", "rx_errors", "rx_dropped",
    "tx_bytes", "tx_packets", "tx_errors", "tx_dropped",
)
GAME_PORTS = {("tcp", SETTINGS.minecraft.java_port): "java", ("tcp", SETTINGS.minecraft.bedrock_port): "nethernet_signaling", ("udp", SETTINGS.minecraft.bedrock_port): "bedrock_udp"}
MAX_HISTORY = 120


def _number(path: Path) -> int | None:
    raw = system.read(path)
    return int(raw) if raw.isdecimal() else None


def _ip(family: str, *args: str) -> list | None:
    flag = ("-" + family[-1],) if family else ()
    status, rows = system.json_command(["/usr/sbin/ip", "-j", *flag, *args])
    return rows if status == "ok" and isinstance(rows, list) else None


def _route(row: dict) -> dict:
    return {
        "interface": row.get("dev"), "gateway": row.get("gateway"),
        "source": row.get("prefsrc"), "metric": row.get("metric"),
        "protocol": row.get("protocol"), "flags": row.get("flags", []),
    }


def _wifi(interface: str) -> dict:
    fields = {"ssid": None, "signal_dbm": None, "frequency_mhz": None, "tx_mbps": None}
    if not Path("/usr/sbin/iw").exists():
        return {"status": "unavailable", "associated": None, **fields}
    code, output = system.command(["/usr/sbin/iw", "dev", interface, "link"], timeout=2)
    if code != 0:
        return {"status": "error", "associated": None, **fields}
    if "Not connected." in output.splitlines():
        return {"status": "disconnected", "associated": False, **fields}
    if not output.startswith("Connected to "):
        return {"status": "unknown", "associated": None, **fields}
    for line in output.splitlines()[1:]:
        key, _, value = line.strip().partition(": ")
        if key == "SSID":
            fields["ssid"] = value[:128]
        elif key in ("freq", "signal", "tx bitrate") and (match := re.match(r"^-?\d+(?:\.\d+)?", value)):
            field = {"freq": "frequency_mhz", "signal": "signal_dbm", "tx bitrate": "tx_mbps"}[key]
            fields[field] = float(match[0])
    return {"status": "ok", "associated": True, **fields}


def _interface(row: dict, detail: bool) -> dict:
    name = row["ifname"]
    path = NET / name
    kind = ("wifi" if (path / "wireless").exists() or (path / "phy80211").exists() else
            "ethernet" if (path / "device").exists() and system.read(path / "type") == "1" else "virtual")
    carrier = _number(path / "carrier")
    result = {
        "name": name, "kind": kind, "state": row.get("operstate", "UNKNOWN").lower(),
        "carrier": carrier == 1 if carrier in (0, 1) else None,
        "carrier_up_count": _number(path / "carrier_up_count"),
        "carrier_down_count": _number(path / "carrier_down_count"),
    }
    if detail:
        result["addresses"] = [
            {"address": address.get("local"), "prefix_length": address.get("prefixlen"),
             "family": address["family"], "scope": address.get("scope")}
            for address in row.get("addr_info", [])[:32] if address.get("family") in ("inet", "inet6")
        ]
        result["counters"] = {key: _number(path / "statistics" / key) for key in COUNTERS}
        if kind == "ethernet":
            result["ethernet"] = {"speed_mbps": _number(path / "speed"),
                                  "duplex": (system.read(path / "duplex").lower() or None) if carrier == 1 else None}
        elif kind == "wifi":
            result["wifi"] = _wifi(name)
    return result


def links(*, detail: bool = True) -> dict:
    interfaces = _ip("", "address", "show")
    routes = {}
    for family, target in ROUTE_TARGETS.items():
        defaults = _ip(family, "route", "show", "default") if detail else []
        selected = _ip(family, "route", "get", target)
        effective = _route(selected[0]) if selected else None
        if effective is not None and effective["metric"] is None:
            for row in defaults or []:
                if (row.get("dev"), row.get("gateway")) == (effective["interface"], effective["gateway"]):
                    effective["metric"] = row.get("metric")
                    break
        routes[family] = {
            "defaults": [_route(row) for row in defaults[:24]] if defaults is not None else None,
            "effective": effective,
            "status": "ok" if selected else "unavailable",
        }
    managed = [
        {"address": addr.get("local"), "prefix_length": addr.get("prefixlen"), "interface": row["ifname"]}
        for row in interfaces or [] for addr in row.get("addr_info", [])
        if addr.get("family") == "inet" and addr.get("label") == row["ifname"] + ":dsm"
    ]
    return {
        "status": "ok" if interfaces is not None else "unavailable", "sampled_at": system.now(),
        "service_ipv4": {
            "status": "active" if len(managed) == 1 else "conflict" if managed else (
                "unavailable" if interfaces is None else "not_observed"
            ),
            "addresses": managed,
        },
        "routes": routes,
        "interfaces": [
            _interface(row, detail) for row in (interfaces or [])[:48]
            if re.fullmatch(r"[a-zA-Z0-9_.:-]{1,15}", row.get("ifname", ""))
        ],
    }


def failover(sample: dict) -> dict:
    unit = system.local_unit("dsm-minecraft-ipv4.service", ("ActiveState", "SubState", "NRestarts"))
    interfaces = {row["name"]: row for row in sample["interfaces"]}
    wired = next((n for n, row in interfaces.items() if row.get("kind") == "ethernet"), None)
    wifi = next((n for n, row in interfaces.items() if row.get("kind") == "wifi"), None)
    addresses = sample["service_ipv4"]["addresses"]
    owner = addresses[0]["interface"] if len(addresses) == 1 else None
    route = sample["routes"]["ipv4"]["effective"] or {}
    effective = route.get("interface")
    status = "inactive"
    if unit.get("ActiveState") == "active":
        if len(addresses) > 1:
            status = "address_conflict"
        elif owner is None:
            status = "no_service_address"
        elif owner != effective:
            status = "route_mismatch"
        else:
            status = {wired: "on_ethernet", wifi: "on_wifi"}.get(owner, "unexpected_interface")
    elif unit.get("ActiveState") in (None, "unknown", "unavailable"):
        status = "unavailable"
    elif unit.get("ActiveState") == "failed":
        status = "failed"
    return {
        "status": status, "supervisor": unit,
        "preferred_interface": wired,
        "backup_interface": wifi,
        "effective_ipv4_interface": effective, "service_address_owner": owner,
    }


def listeners() -> dict:
    """Read the kernel's listening socket tables, including IPv4-mapped IPv6 binds."""
    result = []
    complete = True
    for family in ROUTE_TARGETS:
        code, output = system.command(["/usr/bin/ss", "-H", "-lntue", "-" + family[-1]])
        complete &= code == 0
        for line in output.splitlines()[:256] if code == 0 else ():
            columns = line.split(maxsplit=6)
            if len(columns) < 6 or columns[0] not in {"tcp", "udp"}:
                continue
            address, _, raw_port = columns[4].rpartition(":")
            if not raw_port.isdecimal():
                continue
            unit = re.search(r"\bcgroup:[^\s]*/([a-zA-Z0-9_.@-]+\.(?:service|socket))\b", line)
            result.append({
                "protocol": columns[0], "address": address.strip("[]"), "port": int(raw_port),
                "family": family, "ipv4_mapped": "v6only:0" in line if family == "ipv6" else None,
                "unit": unit[1] if unit else None,
            })
    return {"status": "ok" if complete else "partial" if result else "unavailable", "sockets": result}


def gateway_probes(routes: dict) -> list[dict]:
    probes = []
    for family, view in routes.items():
        for route in (view["defaults"] or [])[:2]:
            iface, gateway = route["interface"], route["gateway"]
            try:
                address = ipaddress.ip_address(gateway)
            except ValueError:
                continue
            if not iface or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,15}", iface):
                continue
            code, raw = system.command([
                "/usr/bin/ping", "-" + family[-1], "-n", "-q", "-c", "1", "-W", "1", "-I", iface, str(address),
            ], timeout=2)
            match = re.search(r"= [0-9.]+/([0-9.]+)/", raw)
            probes.append({
                "family": family, "interface": iface, "gateway": str(address), "scope": "local_gateway",
                "status": {0: "response", 1: "no_response", 2: "error"}.get(code, "unavailable"),
                "latency_ms": float(match[1]) if match and code == 0 else None,
            })
    return probes


def history_sample(sample: dict, previous: dict, boot: str) -> dict | None:
    if sample["status"] != "ok":
        return None
    routes = {family: (view["effective"] or {}).get("interface") for family, view in sample["routes"].items()}
    physical = {
        row["name"]: [row["carrier"], row["carrier_up_count"], row["carrier_down_count"]]
        for row in sample["interfaces"] if row["kind"] in {"wifi", "ethernet"}
    }
    current = {"routes": routes, "links": physical, "boot": boot}
    before = previous.get("baseline", {})
    if before == current:
        return None
    events = previous.get("events", [])[-MAX_HISTORY:]
    stamp = sample["sampled_at"]
    if before.get("boot") == boot and boot:
        for family, interface in routes.items():
            old = before["routes"].get(family)
            if old != interface:
                events.append({"sampled_at": stamp, "event": "egress_changed",
                               "family": family, "from": old, "to": interface})
        for name, (carrier, up, down) in physical.items():
            old, old_up, old_down = before["links"].get(name, [None, None, None])
            ups = up - old_up if up is not None and old_up is not None and up >= old_up else None
            downs = down - old_down if down is not None and old_down is not None and down >= old_down else None
            if ups or downs or (old is not None and carrier is not None and old != carrier):
                events.append({"sampled_at": stamp, "event": "carrier_changed", "interface": name,
                               "carrier": carrier, "observed_ups": ups, "observed_downs": downs})
    else:
        events.append({"sampled_at": stamp, "event": "baseline", "effective_interfaces": routes})
    return {"baseline": current, "events": events[-MAX_HISTORY:]}


def public_observations(saved: dict) -> dict:
    """Accept only structured operator observations from an independently tested network."""
    observations = []
    rows = saved.get("observations")
    for row in rows[-24:] if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("vantage") != "independent_network":
            continue
        family, endpoint = row.get("family"), row.get("endpoint")
        interface, result = row.get("interface"), row.get("result")
        if family not in ROUTE_TARGETS or endpoint not in (*GAME_PORTS.values(), "bedrock_session"):
            continue
        if interface not in ("ethernet", "wifi", "both", "unknown") or result not in ("reachable", "unreachable", "inconclusive"):
            continue
        try:
            stamp = datetime.fromisoformat(row["sampled_at"])
            if stamp.tzinfo is None or stamp > datetime.now(UTC):
                continue
        except (ValueError, TypeError, KeyError):
            continue
        observations.append({"sampled_at": stamp.isoformat(), "family": family, "endpoint": endpoint,
                             "interface": interface, "result": result, "vantage": "independent_network"})
    return {"status": "recorded_observations" if observations else "not_verified", "observations": observations}


def link_journal() -> dict:
    fields = {f"ifup@{p.name}.service": p.name for p in NET.iterdir()
              if re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", p.name) and (p / "device").exists()}
    if not fields:
        return {"status": "unavailable", "events": []}
    code, raw = system.command([
        "/usr/bin/journalctl", "--no-pager", "--quiet", "--output=json", "--lines=40",
        "--grep=carrier (lost|acquired)", *(f"--unit={unit}" for unit in fields),
    ])
    rows = []
    for line in raw.splitlines() if code == 0 else ():
        try:
            entry = json.loads(line)
            interface = fields[entry["_SYSTEMD_UNIT"]]
            stamp = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000, UTC)
            match = re.search(r"\bcarrier (lost|acquired)\b", entry["MESSAGE"], re.I)
            if match:
                rows.append({"sampled_at": stamp.isoformat(), "interface": interface,
                             "event": "carrier_" + match[1].lower(), "source": "journald"})
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            continue
    return {"status": "ok" if code == 0 else "unavailable", "events": rows}


def report() -> dict:
    sample = links()
    sample["failover"] = failover(sample)
    all_listeners = listeners()
    sample["gateway_probes"] = gateway_probes(sample["routes"])
    sample["history"] = system.load_report("network-history.json").get("events", [])[-MAX_HISTORY:]
    sample["journal_history"] = system.load_report("security.json").get("link_journal", {"status": "unavailable"})
    sample["public"] = public_observations(system.load_report("network-public.json"))
    java = minecraft_status.status()
    sample["local_services"] = {
        "minecraft": {
            name: {"status": "listening" if any(
                (row["protocol"], row["port"]) == key for row in all_listeners["sockets"]
            ) else "not_listening" if all_listeners["status"] == "ok" else "unknown"}
            for key, name in GAME_PORTS.items()
        },
        "openai_tunnel": tunnel.tunnel_status(),
        "manager": system.service_status("manager"),
        "noip": ({"unit": system.service_status("noip"), **system.load_report("noip.json")}
                 if not INSTALLED or SETTINGS.integrations.noip else {"status": "disabled"}),
        "supervisor": sample["failover"]["supervisor"],
    }
    if INSTALLED and not SETTINGS.minecraft.enabled:
        sample["local_services"]["minecraft"] = {"status": "disabled"}
        return sample
    sample["local_services"]["minecraft"]["java"]["loopback_status"] = {
        "reachable": java.get("reachable"), "latency_ms": java.get("latency_ms"),
    }
    return sample
