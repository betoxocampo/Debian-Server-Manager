"""Power observations from the kernel. Units describe the reported sensor only."""

from __future__ import annotations

import re
import time
from pathlib import Path

from debian_manager.collectors import system

SYS = Path("/sys")


def _value(path: Path, divisor: int = 1) -> float | None:
    raw = system.read(path)
    return int(raw) / divisor if re.fullmatch(r"-?\d+", raw) else None


def _battery(path: Path) -> dict:
    health = None
    for stem in ("energy", "charge"):
        full = _value(path / f"{stem}_full")
        design = _value(path / f"{stem}_full_design")
        if full is not None and design and design > 0:
            health = round(100 * full / design, 1)
            break
    return {
        "name": path.name, "state": system.read(path / "status").lower() or None,
        "percent": _value(path / "capacity"), "health_percent_reported": health,
        "health_status": "ok" if health is not None else "unavailable",
        "cycle_count": _value(path / "cycle_count"),
        "energy_full_wh": _value(path / "energy_full", 1_000_000),
        "energy_design_wh": _value(path / "energy_full_design", 1_000_000),
        "charge_full_mah": _value(path / "charge_full", 1000),
        "charge_design_mah": _value(path / "charge_full_design", 1000),
        "power_watts": _value(path / "power_now", 1_000_000),
        "charge_end_threshold_percent": _value(path / "charge_control_end_threshold"),
        "charge_start_threshold_percent": _value(path / "charge_control_start_threshold"),
        "charge_limit_status": "ok" if (path / "charge_control_end_threshold").exists() else "unsupported",
    }


def report(*, include_activity: bool = True) -> dict:
    activity = None
    if include_activity:
        start = system._cpu_ticks()
        time.sleep(0.25)
        activity = {name: system._cpu_percent(start.get(name), end) for name, end in system._cpu_ticks().items()}
    mains, batteries, fans, gpu, displays = [], [], [], [], []
    for device in sorted((SYS / "class/power_supply").iterdir()) if (SYS / "class/power_supply").exists() else ():
        kind = system.read(device / "type")
        if kind in ("Mains", "USB", "USB_C", "USB_PD"):
            online = _value(device / "online")
            mains.append({"name": device.name, "online": bool(online) if online is not None else None})
        elif kind == "Battery":
            batteries.append(_battery(device))
    state = "mains" if any(row["online"] is True for row in mains) else (
        "battery" if any(row["state"] == "discharging" for row in batteries) else "unknown"
    )
    for hwmon in sorted((SYS / "class/hwmon").glob("hwmon*")):
        for fan in sorted(hwmon.glob("fan[0-9]*_input")):
            fans.append({"sensor": hwmon.name + "/" + fan.name, "name": system.read(hwmon / "name") or None,
                         "rpm": _value(fan)})
    for card in sorted((SYS / "class/drm").glob("card[0-9]*")):
        if not card.name[4:].isdecimal():
            continue
        path = card / "device"
        gpu.append({
            "name": card.name, "pci_device": path.resolve().name if path.exists() else None,
            "runtime_status": system.read(path / "power/runtime_status") or None,
            "policy": system.read(path / "power/control") or None,
        })
    for display in sorted((SYS / "class/backlight").glob("*")):
        displays.append({
            "name": display.name, "brightness": _value(display / "actual_brightness"),
            "max_brightness": _value(display / "max_brightness"),
            "blanking_mode": _value(display / "bl_power"),
        })
    cpus = SYS / "devices/system/cpu"
    policies = [
        {"policy": row.name, "driver": system.read(row / "scaling_driver") or None,
         "governor": system.read(row / "scaling_governor") or None, "mhz": _value(row / "scaling_cur_freq", 1000),
         "min_mhz": _value(row / "scaling_min_freq", 1000), "max_mhz": _value(row / "scaling_max_freq", 1000)}
        for row in sorted((cpus / "cpufreq").glob("policy*"))[:256]
    ]
    idle_states = [
        {"name": system.read(row / "name") or None, "disabled": _value(row / "disable"),
         "time_microseconds_on_cpu0": _value(row / "time")}
        for row in sorted((cpus / "cpu0/cpuidle").glob("state*"))
    ]
    return {
        "sampled_at": system.now(), "source": state, "mains": mains, "batteries": batteries,
        "cpu": {"policies": policies, "idle_driver": system.read(cpus / "cpuidle/current_driver") or None,
                "idle_states": idle_states, "activity_percent": activity},
        "temperatures": system.temperatures(),
        "fans": {"status": "ok" if fans else "unsupported", "sensors": fans},
        "gpu": gpu, "backlight": displays,
        "console_blank_after_seconds": _value(SYS / "module/kernel/parameters/consoleblank"),
        "wall_power": {"status": "unavailable", "watts": None},
    }
