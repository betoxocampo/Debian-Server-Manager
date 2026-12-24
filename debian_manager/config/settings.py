"""Strict, non-secret installation settings. No environment interpolation."""
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
import json
import os
import re
import stat
import tomllib

from debian_manager.core.validation import valid_host

CONFIG = Path("/etc/debian-server-manager/config.toml")


@dataclass(frozen=True)
class Server:
    visibility: str = "limited"
    remote_admin: bool = False
    owner: str = ""
    smart_device: str = ""
    telemetry: bool = True
    diagnostics: bool = False


@dataclass(frozen=True)
class Minecraft:
    enabled: bool = False
    directory: str = "/opt/minecraft/server"
    backups: str = "/var/backups/minecraft"
    java_port: int = 25565
    bedrock_port: int = 19132
    rcon_port: int = 25575
    service: str = "minecraft.service"


@dataclass(frozen=True)
class Codex:
    enabled: bool = False
    allow_workspace_write: bool = False
    allow_host_admin: bool = False
    allow_chat_history: bool = False
    backup_reader_project: str = ""
    projects: str = "projects"
    profile: str = "dsm_local"

    def modes(self):
        modes = ["read_only"]
        if self.allow_workspace_write:
            modes.append("workspace_write")
        if self.allow_host_admin:
            modes.append("host_admin")
        return modes


@dataclass(frozen=True)
class Integrations:
    noip: bool = False
    tailscale: bool = False
    tunnel: bool = False
    backups: bool = False
    suspend: bool = False
    noip_hosts: str = ""


@dataclass(frozen=True)
class Updates:
    repository: str = ""
    check_daily: bool = True
    github_auto: bool = False


@dataclass(frozen=True)
class Settings:
    schema_version: int = 1
    server: Server = field(default_factory=Server)
    minecraft: Minecraft = field(default_factory=Minecraft)
    codex: Codex = field(default_factory=Codex)
    integrations: Integrations = field(default_factory=Integrations)
    updates: Updates = field(default_factory=Updates)

    def enabled(self, service):
        if service in ("minecraft", "codex"):
            return getattr(self, service).enabled
        return getattr(self.integrations, service, service in ("debian", "manager", "ssh"))

    def dump(self):
        data = asdict(self)
        lines = [f"schema_version = {data.pop('schema_version')}"]
        for section, values in data.items():
            lines.extend(["", f"[{section}]"])
            lines.extend(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in values.items())
        return "\n".join(lines) + "\n"


def parse(raw: str) -> Settings:
    data = tomllib.loads(raw)
    if type(data.get("schema_version")) is not int or data.pop("schema_version") != 1:
        raise ValueError("unsupported configuration schema")
    sections = {}
    for item in fields(Settings)[1:]:
        values = data.pop(item.name, {})
        if not isinstance(values, dict):
            raise ValueError(item.name)
        defaults = asdict(item.type())
        for key, value in values.items():
            if key not in defaults or type(value) is not type(defaults[key]):
                raise ValueError(f"invalid setting in {item.name}")
        sections[item.name] = item.type(**values)
    if data:
        raise ValueError("unknown configuration section")
    cfg = Settings(**sections)
    server, mc, codex = cfg.server, cfg.minecraft, cfg.codex
    if server.visibility not in {"limited", "oauth", "private"}:
        raise ValueError("visibility")
    if (server.remote_admin or cfg.integrations.tunnel) and server.visibility != "oauth":
        raise ValueError("OAuth required")
    if server.owner and not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", server.owner):
        raise ValueError("owner")
    if server.smart_device and not re.fullmatch(r"/dev/[a-zA-Z0-9_-]+", server.smart_device):
        raise ValueError("smart_device")
    if codex.enabled and (not server.owner or server.owner == "root"):
        raise ValueError("non-root Codex owner required")
    for value in (codex.projects, codex.profile, codex.backup_reader_project or "none"):
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", value):
            raise ValueError("codex path or profile")
    for value in (mc.directory, mc.backups):
        if (not re.fullmatch(r"/(?:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/)+[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", value)
                or Path(value).parts[1] not in {"opt", "srv", "mnt", "var", "media"}):
            raise ValueError("unsafe Minecraft directory")
    if any(Path(a).is_relative_to(b) for a,b in ((mc.directory, mc.backups), (mc.backups, mc.directory))):
        raise ValueError("overlapping Minecraft paths")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]{0,100}\.service", mc.service):
        raise ValueError("minecraft.service")
    if len({mc.java_port, mc.bedrock_port, mc.rcon_port}) != 3:
        raise ValueError("Minecraft ports must be distinct")
    if not all(1 <= p <= 65535 for p in (mc.java_port, mc.bedrock_port, mc.rcon_port)):
        raise ValueError("port")
    if cfg.updates.github_auto:
        from debian_manager.lifecycle.github import REPO
        if cfg.updates.repository != REPO or not cfg.updates.check_daily:
            raise ValueError("GitHub automation requires the official repository and daily timer")
    if cfg.updates.repository and not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", cfg.updates.repository):
        raise ValueError("expected owner/repository")
    hosts = cfg.integrations.noip_hosts
    if hosts and (len(hosts.split(",")) > 10 or any("." not in h or not valid_host(h) for h in hosts.split(","))):
        raise ValueError("noip_hosts")
    return cfg


def read_config(path=CONFIG, *, uid=0) -> tuple[Settings, bytes]:
    """Return exactly the bytes validated on this open file descriptor."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022
                or info.st_size > 65536 or info.st_nlink != 1):
            raise ValueError("unsafe configuration")
        raw = stream.read(65537)
        if len(raw) != info.st_size:
            raise ValueError("configuration changed while loading")
        return parse(raw.decode()), raw


def load(path=CONFIG, *, uid=0) -> Settings:
    return read_config(path, uid=uid)[0]
