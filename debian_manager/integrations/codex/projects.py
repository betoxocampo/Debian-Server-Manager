"""Local project inventory without reading Git diffs or remote URLs."""
from debian_manager.config.runtime import INSTALLED, SETTINGS

import os
from pathlib import Path

from debian_manager.integrations.codex.status import codex_projects
from debian_manager.collectors.system import command, load_report


def _manager(path: Path) -> dict:
    if not (path / ".git").exists():
        return {"git": False}
    git = "/usr/bin/git"
    if not os.access(git, os.X_OK):
        return {"git": True, "status": "git_not_installed"}
    cmd = [git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(path)]
    code, head = command([*cmd, "rev-parse", "--verify", "HEAD"])
    branch_code, branch = command([*cmd, "symbolic-ref", "--quiet", "--short", "HEAD"])
    if code != 0:
        return {"git": True, "branch": branch.strip() if branch_code == 0 else None, "head": None}
    status_code, status = command([*cmd, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=normal"])
    commit_code, commits = command([*cmd, "log", "-8", "--format=%h%x09%cI"])
    return {
        "git": True, "branch": branch.strip() if branch_code == 0 else None, "head": head.strip(),
        "changes": len(status.strip("\0").split("\0")) if status_code == 0 and status else (0 if status_code == 0 else None),
        "commits": [
            {"id": item.split("\t")[0], "committed_at": item.split("\t")[1]}
            for item in commits.splitlines()
        ] if commit_code == 0 else [],
    }


def collect_projects() -> dict:
    root = Path.home() / SETTINGS.codex.projects
    configured = {Path(item["path"]) for item in codex_projects()["projects"]}
    try:
        roots = configured | {item for item in root.iterdir() if item.is_dir() and not item.is_symlink()}
    except OSError:
        roots = configured
    selected = sorted(
        path for path in roots
        if path.is_absolute() and path not in {Path.home(), Path("/")} and path.is_dir()
    )[:25]
    return {"projects": [{"path": str(path), **_manager(path)} for path in selected]}


def projects() -> dict:
    return load_report("codex.json", owner=True).get("projects") or {
        "status": "telemetry_unavailable", "projects": [],
    }
