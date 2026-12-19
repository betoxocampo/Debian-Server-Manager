"""Schedule a suspend with a systemd alarm that advances while the host sleeps."""

from __future__ import annotations

import sys

from debian_manager.collectors import system
from debian_manager.admin.policy import validate

DELAY_SECONDS = 60
SUSPEND_UNIT = "dsm-suspend"
WAKE_UNIT = "dsm-suspend-wake"
SYSTEMCTL = "/usr/bin/systemctl"
SYSTEMD_RUN = "/usr/bin/systemd-run"
PROJECT_DIR = "/opt/debian-server-manager/current"
PENDING_UNITS = (f"{SUSPEND_UNIT}.timer", f"{SUSPEND_UNIT}.service", f"{WAKE_UNIT}.timer")


def availability_error() -> str | None:
    if "[deep]" not in system.read("/sys/power/mem_sleep").split():
        return "deep_sleep_unavailable"
    if system.read("/sys/class/rtc/rtc0/device/power/wakeup") != "enabled":
        return "rtc_wakeup_unavailable"
    return None


def schedule(duration_minutes: int) -> dict:
    reason = availability_error()
    if reason is not None:
        return {"status": "rejected", "reason": reason}
    code, _ = system.command([SYSTEMCTL, "is-active", "--quiet", *PENDING_UNITS])
    if code == 0:
        return {"status": "rejected", "reason": "suspend_already_pending"}
    if code not in {3, 4}:
        return {"status": "rejected", "reason": "suspend_scheduler_unavailable"}

    code, _ = system.command([
        SYSTEMD_RUN, "--no-ask-password", "--collect", f"--unit={SUSPEND_UNIT}",
        f"--on-active={DELAY_SECONDS}s", "--timer-property=AccuracySec=1s",
        "--timer-property=RemainAfterElapse=no", f"--working-directory={PROJECT_DIR}",
        "--property=ProtectHome=yes", "--property=ProtectSystem=strict",
        f"{PROJECT_DIR}/venv/bin/python", "-s", "-m", "debian_manager.admin.suspend", str(duration_minutes),
    ], timeout=10)
    if code != 0:
        if code is None:
            system.command([SYSTEMCTL, "--no-ask-password", "stop", f"{SUSPEND_UNIT}.timer"], timeout=10)
        return {"status": "rejected", "reason": "suspend_scheduling_failed"}
    return {"status": "scheduled", "delay_seconds": DELAY_SECONDS, "duration_minutes": duration_minutes}


def suspend_with_alarm(duration_minutes: int) -> None:
    reason = availability_error()
    if reason is not None:
        raise RuntimeError(reason)
    code, _ = system.command([
        SYSTEMD_RUN, "--no-ask-password", "--collect", f"--unit={WAKE_UNIT}",
        f"--on-active={duration_minutes}min", "--timer-property=WakeSystem=yes",
        "--timer-property=AccuracySec=1s", "--timer-property=RemainAfterElapse=no", "/usr/bin/true",
    ], timeout=10)
    if code != 0:
        if code is None:
            system.command([SYSTEMCTL, "--no-ask-password", "stop", f"{WAKE_UNIT}.timer"], timeout=10)
        raise RuntimeError("wake_timer_failed")
    code, _ = system.command([SYSTEMCTL, "--no-ask-password", "--check-inhibitors=yes", "suspend"], timeout=15)
    if code is None:
        # The manager may already have accepted the request. Keep its wake timer armed.
        raise RuntimeError("suspend_outcome_unknown")
    if code != 0:
        system.command([SYSTEMCTL, "--no-ask-password", "stop", f"{WAKE_UNIT}.timer"], timeout=10)
        raise RuntimeError("suspend_failed")


def main() -> None:
    try:
        if len(sys.argv) != 2:
            raise ValueError("invalid_suspend_duration")
        request = validate("debian", "suspend", {"duration_minutes": int(sys.argv[1])})
        suspend_with_alarm(request.arguments["duration_minutes"])
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
