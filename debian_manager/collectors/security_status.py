"""Privileged security snapshot and read-only service and patch inventory."""

from __future__ import annotations
from debian_manager.config.runtime import SETTINGS

import re
import zipfile
from pathlib import Path

from debian_manager import __version__
from debian_manager.integrations import tunnel
from debian_manager.integrations.codex import status as codex_info
from debian_manager.integrations.minecraft import status as minecraft_status
from debian_manager.collectors import network
from debian_manager.collectors import storage_health
from debian_manager.collectors import system

SSH_FIELDS = {
    "allowagentforwarding", "allowstreamlocalforwarding", "allowtcpforwarding", "authenticationmethods",
    "authorizedkeysfile", "disableforwarding", "gatewayports", "kbdinteractiveauthentication", "maxauthtries",
    "maxstartups", "passwordauthentication", "permitrootlogin", "pubkeyauthentication", "x11forwarding",
}
NFT_KEYS = {
    "accept", "drop", "reject", "return", "jump", "goto", "counter", "packets", "bytes", "target",
    "match", "left", "right", "op", "meta", "ct", "payload", "key", "protocol", "field", "set", "prefix",
    "addr", "len", "range", "limit", "rate", "per", "burst", "inv", "mangle", "value", "masquerade",
    "snat", "dnat", "redirect", "port", "family", "type", "flags", "queue", "num", "log", "xt",
    "name", "&", "|", "^", ">>", "<<", "concat",
}
PACKAGES = ("openssh-server", "tailscale", "noip-duc", "nftables", "sudo", "openjdk-25-jre-headless")


def _nft_expression(value, depth: int = 0):
    if depth > 12:
        return {"truncated": True}
    if isinstance(value, dict):
        # Rule comments and log prefixes are free text and are never published.
        if isinstance(value.get("log"), dict):
            value = {**value, "log": {key: data for key, data in value["log"].items() if key != "prefix"}}
        return {key: _nft_expression(data, depth + 1) for key, data in value.items()
                if key in NFT_KEYS} or ({"unrepresented": True} if value else {})
    if isinstance(value, list):
        return [_nft_expression(item, depth + 1) for item in value[:32]]
    return value[:160] if isinstance(value, str) else value


def _firewall() -> dict:
    status, data = system.json_command(["/usr/sbin/nft", "-j", "-n", "list", "ruleset"], timeout=5)
    entries = data.get("nftables") if isinstance(data, dict) else None
    result = {"status": status if status != "ok" or isinstance(entries, list) else "error",
              "tables": [], "chains": [], "rules": [], "sets": [], "legacy": {}}
    if isinstance(entries, list):
        result["truncated"] = len(entries) > 160
        for entry in entries[:160]:
            for src, dst, fields in (
                ("table", "tables", ("family", "name")),
                ("chain", "chains", ("family", "table", "name", "type", "hook", "prio", "policy")),
                ("rule", "rules", ("family", "table", "chain", "expr")),
                ("set", "sets", ("family", "table", "name", "type", "elem")),
            ):
                if isinstance(node := entry.get(src), dict):
                    row = {k: node[k] for k in fields if k in node}
                    if "expr" in row:
                        row["expr"] = _nft_expression(row["expr"])
                    if "elem" in row:
                        row["elem"] = _nft_expression(row["elem"])
                    result[dst].append(row)
    for family, command in (("ipv4", "iptables-legacy-save"), ("ipv6", "ip6tables-legacy-save")):
        path = "/usr/sbin/" + command
        code, output = system.command([path], timeout=3) if Path(path).exists() else (None, "")
        tables = [line[1:] for line in output.splitlines() if line.startswith("*")]
        result["legacy"][family] = {
            "status": "ok" if code == 0 else "unavailable" if not Path(path).exists() else "error",
            "tables": tables[:16],
            "rule_count": sum(line.startswith("-A ") for line in output.splitlines()) if code == 0 else None,
        }
    return result


def _ssh() -> dict:
    code, output = system.command(["/usr/sbin/sshd", "-T"])
    fields = dict(line.split(maxsplit=1) for line in output.splitlines() if len(line.split(maxsplit=1)) == 2)
    return {"status": "ok" if code == 0 else "error", "scope": "global_settings",
            "settings": {key: fields.get(key) if code == 0 else None for key in sorted(SSH_FIELDS)}}


def _tailscale_policy() -> dict:
    status, prefs = system.json_command(["/usr/bin/tailscale", "debug", "prefs"])
    _, serve = system.json_command(["/usr/bin/tailscale", "serve", "status", "--json"])
    fields = ("RunSSH", "RunWebClient", "ShieldsUp", "CorpDNS", "RouteAll", "AdvertiseRoutes", "NetfilterMode")
    return {
        "status": status,
        "preferences": {key: prefs.get(key) for key in fields} if isinstance(prefs, dict) else {},
        "exit_node_selected": bool(prefs.get("ExitNodeID") or prefs.get("ExitNodeIP")) if isinstance(prefs, dict) else None,
        "serve_configured": bool(serve) if isinstance(serve, dict) else None,
        "funnel_configured": bool(any((serve.get("AllowFunnel") or {}).values())) if isinstance(serve, dict) else None,
        "central_access_policy": "not_observed",
    }


def _plugin_versions() -> dict:
    directory = Path(SETTINGS.minecraft.directory) / "plugins"
    versions = {}
    for key, jar in (("geyser", "Geyser-Spigot.jar"), ("floodgate", "floodgate-spigot.jar")):
        version = build = None
        try:
            with zipfile.ZipFile(directory / jar) as archive:
                for file, field in (("plugin.yml", "version"), ("git.properties", "git.build.number")):
                    if file not in archive.NameToInfo or archive.getinfo(file).file_size > 65_536:
                        continue
                    raw = archive.read(file).decode("utf-8", "replace")
                    if field == "version":
                        match = re.search(r"(?m)^version:\s*([a-zA-Z0-9.+() _-]{1,80})\s*$", raw)
                        version = match[1].strip() if match else None
                        if version and (number := re.search(r"\(b(\d+)-", version)):
                            build = int(number[1])
                    elif number := re.search(r"(?m)^git\.build\.number=(\d+)$", raw):
                        build = int(number[1])
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
            pass
        versions[key] = {"status": "ok" if version or build is not None else "unavailable",
                         "version": version, "build": build}
    return versions


def host_report() -> dict:
    code, output = system.command(["/usr/bin/dpkg-query", "-W", "-f=${Package}\t${Version}\n", *PACKAGES])
    versions = {
        name: version for line in output.splitlines()
        if (fields := line.split("\t")) and len(fields) == 2
        and (name := fields[0]) in PACKAGES and (version := fields[1])
    } if code is not None else {}
    return {
        "sampled_at": system.now(), "firewall": _firewall(), "ssh": _ssh(), "tailscale": _tailscale_policy() if SETTINGS.integrations.tailscale else {"status": "disabled"},
        "versions": {"packages": versions, **(_plugin_versions() if SETTINGS.minecraft.enabled else {})}, "updates": system.updates(),
        "link_journal": network.link_journal(), "minecraft_archives": storage_health.backup_archive_observations(),
    }


def incidences() -> dict:
    journal = system.load_report("journald.json")
    return {
        name: {"status": details.get("status", "unavailable"), "events": details.get("events", [])[-8:]}
        for name, details in journal.items() if name in system.SERVICES and isinstance(details, dict)
    }


def report() -> dict:
    host = system.load_report("security.json")
    return {
        "sampled_at": system.now(), "privileged_sampled_at": host.get("sampled_at"),
        "firewall": host.get("firewall", {"status": "unavailable"}), "listeners": network.listeners(),
        "ssh": host.get("ssh", {"status": "unavailable"}), "tailscale_policy": host.get("tailscale", {"status": "unavailable"}),
        "versions": versions(host), "updates": host.get("updates") or system.updates(),
        "services": {**{name: system.service_status(name) for name in system.SERVICES}, **system.continuity_units()},
        "isolation": {
            unit: system.local_unit(unit, ("User", "Group", "NoNewPrivileges", "ProtectHome", "ProtectSystem", "PrivateTmp"))
            for unit in ("debian-mcp.service", "openai-tunnel.service", "dsm-admin-broker.service")
        },
        "incidents": incidences(),
    }


def versions(host: dict) -> dict:
    return {
        **host.get("versions", {}), "manager": __version__,
        "paper": minecraft_status.status().get("version"), "codex": codex_info.codex_status().get("version"),
        "tunnel": tunnel.tunnel_status().get("version"),
    }
