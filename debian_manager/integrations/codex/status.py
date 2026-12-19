"""Owner telemetry and project metadata."""
from __future__ import annotations

from pathlib import Path
import tomllib

from debian_manager.config.runtime import INSTALLED, SETTINGS
from debian_manager.collectors.system import load_report

def codex_status() -> dict:
    if INSTALLED and not SETTINGS.codex.enabled:
        return {"status": "disabled"}
    return load_report("codex.json", owner=True).get("status") or {
        "status": "telemetry_unavailable",
    }

def codex_projects() -> dict:
    path = Path.home() / ".codex" / "config.toml"
    try:
        with path.open("rb") as stream:
            contents = stream.read(1_000_001)
        if len(contents) > 1_000_000:
            return {"available": False, "projects": []}
        projects = tomllib.loads(contents.decode("utf-8")).get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError("invalid projects")
        return {"available": True, "projects": [{"path": path, "trust_level": value.get("trust_level") if isinstance(value, dict) and value.get("trust_level") in ("trusted", "untrusted") else None} for path, value in projects.items() if isinstance(path, str)]}
    except (OSError, ValueError, UnicodeError):
        return {"available": False, "projects": []}


