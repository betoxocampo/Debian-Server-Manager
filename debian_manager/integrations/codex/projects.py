"""Local project inventory without reading Git diffs or remote URLs."""
import os
import time
from pathlib import Path

from debian_manager.integrations.codex import client
from debian_manager.collectors.system import command, load_report


def _manager(path: Path) -> dict:
    if not (path / ".git").exists():
        return {"git": False}
    metadata = path / ".git"
    if not client.owned_directory(metadata):
        repo = client.linked_repository(path)
        if not repo:
            return {"git": True, "status": "metadata_unverified"}
        metadata = repo / ".git"
    if ((metadata / "commondir").exists()
            or any((metadata / key).is_symlink() for key in ("config", "config.worktree", "HEAD", "index"))):
        return {"git": True, "status": "metadata_unverified"}
    git = "/usr/bin/git"
    if not os.access(git, os.X_OK):
        return {"git": True, "status": "git_not_installed"}
    cmd = [git, "--no-optional-locks", "--no-lazy-fetch", "-c", "core.fsmonitor=false",
           "-c", "core.hooksPath=/dev/null", "-c", "log.showSignature=false", "-C", str(path)]
    # Even a read-only git status can run repository-defined clean/process filters.
    checked, _ = command([*cmd, "config", "--name-only", "--get-regexp",
                          r"^(filter\..*\.(clean|process)|core\.worktree|extensions\.partialclone)$"])
    if checked != 1:
        return {"git": True, "status": "configuration_requires_review"}
    code, head = command([*cmd, "rev-parse", "--verify", "HEAD"])
    branch_code, branch = command([*cmd, "symbolic-ref", "--quiet", "--short", "HEAD"])
    if code != 0:
        return {"git": True, "branch": client.clean(branch.strip(), 120) if branch_code == 0 else None, "head": None}
    status_code, status = command([*cmd, "status", "--porcelain=v1", "-z", "--no-renames", "--ignore-submodules=all", "--untracked-files=normal"])
    commit_code, commits = command([*cmd, "log", "-8", "--format=%h%x09%cI"])
    return {
        "git": True, "branch": client.clean(branch.strip(), 120) if branch_code == 0 else None, "head": head.strip(),
        "changes": len(status.strip("\0").split("\0")) if status_code == 0 and status else (0 if status_code == 0 else None),
        "commits": [
            {"id": item.split("\t")[0], "committed_at": item.split("\t")[1]}
            for item in commits.splitlines() if item.count("\t") == 1
        ] if commit_code == 0 else [],
    }


def collect_projects() -> dict:
    partial = set()
    items = []
    deadline = time.monotonic() + 18
    try:
        names = client.projects(truncated=partial)
    except OSError:
        return {"status": "projects_unavailable", "projects": []}
    for name in names:
        if time.monotonic() > deadline:
            partial.add("deadline")
            break
        try:
            path = client.project_path(name)
            items.append({"project": name, "path": str(path), **_manager(path)})
        except (client.Refused, OSError, RuntimeError):
            partial.add("unavailable")
    return {"projects": items, "partial": bool(partial)}


def projects() -> dict:
    return load_report("codex.json", owner=True).get("projects") or {
        "status": "telemetry_unavailable", "projects": [],
    }
