"""Read-only discovery and conversion of the legacy 0.11 deployment."""
import ast
from dataclasses import replace
from pathlib import Path
from debian_manager.config.settings import Settings, parse
from .releases import source_version


def assignment(module, name):
    for item in ast.parse(module.read_text()).body:
        if isinstance(item, ast.Assign) and any(getattr(t, "id", "") == name for t in item.targets):
            node = item.value
            if (name == "DEVICE" and isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "Path" and len(node.args) == 1 and not node.keywords):
                node = node.args[0]
            value = ast.literal_eval(node)
            if isinstance(value, str):
                return value
    raise ValueError("cannot infer " + name)


def legacy(layout):
    return (layout.base / "debian_manager/__init__.py").is_file() and not layout.installed.exists()


def adopt(layout):
    if not legacy(layout) or source_version(layout.base) != "0.11.0":
        raise ValueError("expected legacy DSM 0.11.0")
    if layout.config.exists():
        raise ValueError("existing config.toml requires review")
    folder = layout.base / "debian_manager"
    owner = assignment(folder / "admin.py", "OWNER")
    profile = assignment(folder / "codex_client.py", "PROFILE")
    env = {}
    for name, keys in (("mcp.env", {"DSM_MCP_VISIBILITY", "DSM_NOIP_HOSTNAMES"}),
                       ("admin.env", {"DSM_REMOTE_ADMIN"})):
        path = layout.etc / name
        if path.is_symlink():
            raise ValueError("review linked legacy configuration")
        if path.exists():
            lines = path.read_text().splitlines()
            if name == "admin.env" and lines not in ([], ["DSM_REMOTE_ADMIN=enabled"], ["DSM_REMOTE_ADMIN=disabled"]):
                raise ValueError("review ambiguous legacy administration switch")
            for line in lines:
                key, sep, value = line.partition("=")
                if key in keys:
                    if not sep or key in env:
                        raise ValueError("ambiguous legacy setting: " + key)
                    env[key] = value
    if "DSM_MCP_VISIBILITY" not in env:
        raise ValueError("review missing legacy MCP visibility")
    if env.get("DSM_REMOTE_ADMIN", "disabled") not in {"enabled", "disabled"}:
        raise ValueError("review legacy administration policy")
    cfg = Settings()
    storage = folder / "storage_health.py"
    device = assignment(storage, "DEVICE") if storage.is_file() else ""
    server = replace(cfg.server, owner=owner, smart_device=device, visibility=env["DSM_MCP_VISIBILITY"],
                     remote_admin=env.get("DSM_REMOTE_ADMIN") == "enabled",
                     diagnostics=(layout.units / "dsm-diagnostics-telemetry.timer").exists())
    # The delegation switch is independent of the owner's read-only telemetry.
    codex = replace(cfg.codex, enabled=((layout.etc / "codex.enabled").is_file()
                    or (layout.units / "dsm-owner-telemetry.timer").is_file()), profile=profile)
    mc = replace(cfg.minecraft, enabled=(layout.units / "minecraft.service").exists())
    integrations = replace(cfg.integrations, noip=(layout.root / "etc/default/noip-duc").exists(),
                           tailscale=(layout.root / "usr/bin/tailscale").exists(),
                           tunnel=(layout.units / "openai-tunnel.service").exists(),
                           backups=(layout.root / "etc/dsm-backup/rclone.conf").exists(),
                           noip_hosts=env.get("DSM_NOIP_HOSTNAMES", ""))
    return parse(Settings(server=server, minecraft=mc, codex=codex, integrations=integrations).dump())


def migrate_state(layout):
    # Schema 1 retains both legacy SQLite stores and every existing report in place.
    # Future changes must be additive and readable by the retained rollback release.
    previous = layout.active().get("data_schema", 1)
    if previous != 1:
        raise ValueError("unsupported data schema")
    return 1
