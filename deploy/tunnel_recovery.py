"""Check the tunnel's local control-plane diagnostics and coordinate recovery."""

import json
import math
import re
import subprocess
import time
from datetime import datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path


TUNNEL = "openai-tunnel.service"
PORT = 18765
RESTART_STAMP = Path("/run/dsm-tunnel-recovery/last-restart")
MAX_RESPONSE = 128 * 1024
MIN_STALL = 180
RESTART_INTERVAL = 600


def systemctl(*args: str) -> str:
    return subprocess.check_output(
        ["/usr/bin/systemctl", *args], text=True, timeout=4,
    )


def active_invocation() -> str | None:
    state = systemctl("show", "-p", "ActiveState", "-p", "InvocationID", TUNNEL)
    properties = dict(line.split("=", 1) for line in state.splitlines())
    invocation = properties["InvocationID"]
    if properties["ActiveState"] == "active" and re.fullmatch(r"[0-9a-f]{32}", invocation):
        return invocation
    return None


def read_health() -> dict:
    # An explicit loopback connection avoids inherited HTTP proxies and redirects.
    connection = HTTPConnection("127.0.0.1", PORT, timeout=3)
    try:
        connection.request("GET", "/health?details=true")
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("unexpected health status")
        data = response.read(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE:
            raise ValueError("health response too large")
        return json.loads(data)
    finally:
        connection.close()


def seconds(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("invalid duration")
    return float(value)


def recovery_reason(health: dict) -> str | None:
    if health["schema_version"] != 1:
        raise ValueError("unknown health schema")
    control = health["components"]["control-plane"]
    if control["state"] not in ("polling", "backoff"):
        return None
    details = control["details"]
    limit = max(MIN_STALL, 4 * seconds(details["deadline_seconds"]))
    if seconds(health["runtime"]["uptime_seconds"]) < limit:
        return None
    if control["state"] == "polling" and seconds(details["current_poll_age_seconds"]) >= limit:
        return "control-plane poll exceeded its deadline"
    failures = details["consecutive_failures"]
    if type(failures) is not int or failures < 0:
        raise ValueError("invalid consecutive failure count")
    if failures < 3 or details.get("http_status") in (401, 403, 429):
        return None
    last_success = details.get("last_success")
    if last_success:
        snapshot = datetime.fromisoformat(health["snapshot_at"])
        if (snapshot - datetime.fromisoformat(last_success)).total_seconds() < limit:
            return None
    return "repeated control-plane poll failures without a recent success"


def check() -> None:
    invocation = active_invocation()
    if invocation is None:
        return
    try:
        reason = recovery_reason(read_health())
    except (HTTPException, OSError, KeyError, TypeError, ValueError, OverflowError):
        print("Control-plane diagnostics unavailable", flush=True)
        return
    if reason is None:
        return
    now = int(time.monotonic())
    try:
        last_restart = int(RESTART_STAMP.read_text())
    except FileNotFoundError:
        last_restart = None
    if last_restart is not None and now - last_restart < RESTART_INTERVAL:
        print("Control-plane failure persists during restart cooldown", flush=True)
        return
    if active_invocation() != invocation:
        return
    # Record the attempt before enqueuing it, including when systemd rejects the job.
    temporary = RESTART_STAMP.with_suffix(".tmp")
    temporary.write_text(str(now))
    temporary.replace(RESTART_STAMP)
    print(f"Requesting tunnel restart: {reason}", flush=True)
    systemctl("try-restart", "--no-block", TUNNEL)


if __name__ == "__main__":
    check()
