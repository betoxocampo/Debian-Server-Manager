"""Bounded tailnet observations."""
from __future__ import annotations

import ipaddress
import json
import re


from debian_manager.core.process import _run, _service, _version
from debian_manager.core.validation import valid_host


def _tailnet() -> dict:
    rc, output = _run(["tailscale", "status", "--json"])
    if rc != 0:
        return {}
    try:
        data = json.loads(output)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _device(device: dict) -> dict:
    return {
        "hostname": device.get("HostName"), "dns_name": device.get("DNSName"),
        "ips": device.get("TailscaleIPs") or [], "online": device.get("Online") is True,
        "active": device.get("Active") is True,
        "connection": (
            "direct" if device.get("CurAddr") else
            "peer_relay" if device.get("PeerRelay") else
            "relay" if device.get("Relay") and device.get("Active") else None
        ),
    }


def _devices(state: dict) -> list[dict]:
    peers = state.get("Peer") or {}
    return [_device(peer) for peer in peers.values() if isinstance(peer, dict)]


def tailscale_status() -> dict:
    result = {"service": _service("tailscaled.service"), "version": _version("tailscale"), "available": False}
    state = _tailnet()
    if not state:
        return result
    peers = _devices(state)
    return {
        **result, "available": True, "backend_state": state.get("BackendState"),
        "authenticated": state.get("BackendState") == "Running" and state.get("HaveNodeKey") is True,
        "self": _device(state.get("Self") or {}), "peers": peers[:100],
        "peer_count": len(peers), "online_peer_count": sum(peer["online"] for peer in peers),
    }


def tailscale_ping(peer: str) -> dict:
    if not isinstance(peer, str):
        return {"success": False, "error": "invalid peer"}
    try:
        ipaddress.ip_address(peer)
        valid = True
    except ValueError:
        valid = valid_host(peer)
    if not valid:
        return {"success": False, "error": "invalid peer"}
    normalized = peer.casefold().rstrip(".")
    matches = []
    for device in _devices(_tailnet()):
        labels = [device["hostname"], device["dns_name"], *device["ips"]]
        if normalized in {val.casefold().rstrip(".") for val in labels if isinstance(val, str)} and device["ips"]:
            matches.append(device["ips"][0])
    if len(matches) != 1:
        return {"success": False, "error": "peer missing or ambiguous in this tailnet"}
    rc, output = _run(["tailscale", "ping", "--c", "1", "--timeout", "3s", "--until-direct=false", matches[0]], timeout=6)
    if rc is None:
        return {"success": False, "error": "ping unavailable or timed out"}
    if rc != 0:
        return {"success": False, "error": "ping failed"}
    match = re.search(r"\bin ([0-9]+(?:\.[0-9]+)?)(ms|s)\b", output)
    result = {"success": True, "connection": None}
    if match:
        result["latency_ms"] = float(match.group(1)) * (1000 if match.group(2) == "s" else 1)
    if "via DERP(" in output:
        result["connection"] = "relay"
    elif "via peer-relay" in output.casefold():
        result["connection"] = "peer_relay"
    elif re.search(r"\bvia [0-9.:\[\]]+", output):
        result["connection"] = "direct"
    return result


