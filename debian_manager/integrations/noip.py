"""No-IP DUC observations."""
from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import concurrent.futures
import ipaddress
import os
import re
from urllib.error import URLError
from urllib.request import Request, urlopen

from debian_manager.collectors.system import load_report

from debian_manager.core.process import _run, _service, _version, _TIMEOUT
from debian_manager.core.validation import valid_host


def _public_ip() -> str | None:
    try:
        request = Request("https://api.ipify.org", headers={"User-Agent": "debian-server-manager/1"})
        with urlopen(request, timeout=_TIMEOUT) as response:
            value = response.read(128).decode("ascii").strip()
        address = ipaddress.ip_address(value)
        return str(address) if address.is_global else None
    except (OSError, URLError, ValueError, UnicodeError):
        return None


def noip_status() -> dict:
    hosts = [item.strip().lower().rstrip(".") for item in (SETTINGS.integrations.noip_hosts if INSTALLED else os.environ.get("DSM_NOIP_HOSTNAMES", "")).split(",") if item.strip()]
    hosts = list(dict.fromkeys(hosts))
    result = {"service": _service("noip-duc.service"), "version": _version("noip-duc"), "hostnames_configured": bool(hosts), "hostnames": [], "public_ip": None, "last_update": None}
    if not hosts:
        return result
    result["public_ip"] = _public_ip()
    def resolve(host: str) -> dict:
        if not valid_host(host) or "." not in host:
            return {"hostname": host[:253], "error": "invalid hostname"}
        rc, output = _run(["getent", "ahosts", host], timeout=2)
        addresses = set()
        if rc == 0:
            for line in output.splitlines():
                try:
                    addresses.add(str(ipaddress.ip_address(line.split()[0])))
                except (ValueError, IndexError):
                    continue
        return {
            "hostname": host, "addresses": sorted(addresses),
            "matches_public_ip": result["public_ip"] in addresses if result["public_ip"] else None,
        }
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        result["hostnames"] = list(pool.map(resolve, hosts[:10]))
    result["last_update"] = load_report("noip.json").get("last_update")
    if len(hosts) > 10:
        result["hostnames_truncated"] = True
    return result


