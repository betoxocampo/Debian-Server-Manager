"""Helpers for integration status commands."""
from __future__ import annotations

import re
import subprocess


_TIMEOUT = 4
def _run(args: list[str], timeout: int = _TIMEOUT) -> tuple[int | None, str]:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        return result.returncode, result.stdout[:1_000_000]
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None, ""


def _service(name: str, user: bool = False) -> dict:
    cmd = ["systemctl"] + (["--user"] if user else []) + ["show", name, "--property=LoadState,ActiveState,SubState"]
    rc, output = _run(cmd)
    if rc != 0:
        return {"available": False}
    fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    allowed = {"LoadState", "ActiveState", "SubState"}
    if not all(fields.get(k, "").replace("-", "").isalnum() for k in allowed):
        return {"available": False}
    return {"available": True, "loaded": fields["LoadState"], "active": fields["ActiveState"], "substate": fields["SubState"]}


def _version(command: str) -> str | None:
    rc, output = _run([command, "--version"])
    first = output.splitlines()[0] if rc == 0 and output.splitlines() else ""
    match = re.search(r"\b\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.]+)?\b", first)
    return match.group() if match else None


