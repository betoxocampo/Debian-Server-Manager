"""The only systemd and account mutations used by the lifecycle manager."""
import grp
import http.client
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import socket
import subprocess
import tempfile
import time

from .files import safe_dir

RUNTIME = ("debian-mcp.service", "dsm-admin-broker.service", "dsm-codex.service")
BUSY = ("dsm-backup@minecraft.service", "dsm-backup@debian.service", "dsm-backup-reader.service",
        "dsm-apt-refresh.service", "dsm-suspend.timer", "dsm-backup@access.service",
        "dsm-backup@seed.service", "dsm-backup@recovery.service", "dsm-suspend.service")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": "/nonexistent",
       "PIP_CONFIG_FILE": "/dev/null", "PYTHONDONTWRITEBYTECODE": "1"}


def run(*args, timeout=60, cwd="/", check=True):
    return subprocess.run(args, env=ENV, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=timeout, check=check, cwd=cwd)


def systemctl(*args, check=True):
    return run("/usr/bin/systemctl", "--no-ask-password", *args, check=check)


def discover(minecraft_unit="minecraft.service"):
    units = {"minecraft": minecraft_unit, "tailscaled": "tailscaled.service",
             "noip-duc": "noip-duc.service", "openai-tunnel": "openai-tunnel.service"}
    return {name: (systemctl("show", unit, "-p", "LoadState", "--value",
                             check=False).stdout.strip() == "loaded" if unit else None)
            for name, unit in units.items()}


def build_environment(target):
    lock = target / "requirements.lock"
    lines = lock.read_text().splitlines()
    if not lines or not any(line.startswith("mcp==2.") for line in lines):
        raise ValueError("missing MCP dependency lock")
    for line in lines:
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+==[a-zA-Z0-9_.+-]+ --hash=sha256:[a-f0-9]{64}", line):
            raise ValueError("invalid dependency lock")
    run("/usr/bin/python3", "-I", "-m", "venv", str(target / "venv"), timeout=120)
    python = str(target / "venv/bin/python")
    pip = [python, "-I", "-m", "pip", "--disable-pip-version-check", "--no-cache-dir"]
    options = ["--require-hashes", "--only-binary=:all:", "--no-deps", "-r", str(lock)]
    with tempfile.TemporaryDirectory(prefix="dsm-wheels-") as tmp:
        # The downloader cannot write to a release or to a service account's home.
        dest = Path(tmp)
        dest.chmod(0o711)
        incoming = dest / "incoming"
        incoming.mkdir()
        shutil.chown(incoming, user="nobody", group="nogroup")
        run("/usr/bin/setpriv", "--reuid=nobody", "--regid=nogroup", "--clear-groups", "--no-new-privs",
            *pip, "download", "--dest", str(incoming), *options, timeout=300)
        wheels = dest / "verified"
        wheels.mkdir(mode=0o700)
        for item in incoming.glob("*.whl"):
            if not item.is_file() or item.is_symlink() or item.stat().st_size > 128 * 1024**2:
                raise ValueError("unexpected dependency")
            item.rename(wheels / item.name)
        run(*pip, "install", "--no-index", "--find-links", str(wheels), *options, timeout=180)
    run(*pip, "check")


def render(source, config, home=None, uid=None):
    units = {"debian-mcp.service", "debian-mcp.socket", "dsm-recover.service"}
    if config.server.telemetry:
        units.update({"dsm-host-telemetry.service", "dsm-host-telemetry.timer"})
    if config.server.diagnostics:
        units.update({"dsm-diagnostics-telemetry.service", "dsm-diagnostics-telemetry.timer"})
    if config.updates.check_daily and config.updates.repository:
        units.update({"dsm-update-check.service", "dsm-update-check.timer"})
    if config.server.remote_admin:
        units.update({"dsm-admin-broker.service", "dsm-admin-broker.socket", "dsm-apt-refresh.service"})
    if config.integrations.noip:
        units.add("dsm-noip-once.service")
    if config.codex.enabled:
        if home is None:
            user = pwd.getpwnam(config.server.owner)
            home, uid = user.pw_dir, user.pw_uid
        if not uid or not re.fullmatch(r"/[a-zA-Z0-9_./-]+", home) or ".." in Path(home).parts:
            raise ValueError("invalid owner home")
        units.update({"dsm-owner-telemetry.service", "dsm-owner-telemetry.timer"})
        if config.server.remote_admin:
            units.update({"dsm-codex.service", "dsm-codex.socket", "dsm-codex-start.service"})
    mc = config.minecraft
    values = {"@HOME@": home or "", "@UID@": str(uid), "@OWNER@": config.server.owner,
              "@PROJECTS@": f"{home}/{config.codex.projects}", "@GAME_ROOT@": mc.directory,
              "@MINECRAFT_PATHS@": f"{mc.backups} {mc.directory}" if mc.enabled else ""}
    result = {}
    for name in sorted(units):
        template = name
        if config.updates.github_auto and name == "dsm-update-check.service":
            template = "dsm-github-update.service"
        text = (source / "deploy/systemd" / template).read_text()
        if config.updates.github_auto and name == "dsm-update-check.timer":
            text = text.replace("check without automatic installation", "automatic GitHub update")
        for token, value in values.items():
            text = text.replace(token, value)
        if re.search(r"@[A-Z_]+@", text):
            raise ValueError("unresolved unit setting")
        result[name] = text.encode()
    for cmd in ("dsm", "dsm-admin"):
        result[cmd] = (source / "deploy/scripts" / cmd).read_bytes()
    return result


class Host:
    def __init__(self, layout):
        self.fs = layout

    def preflight(self, cfg):
        info = platform.freedesktop_os_release()
        if (info.get("ID"), info.get("VERSION_ID"), platform.machine()) != ("debian", "13", "x86_64"):
            raise ValueError("requires Debian 13 amd64")
        if not Path("/run/systemd/system").is_dir():
            raise ValueError("systemd required")
        for name in ("curl", "sqv", "setpriv", "systemd-analyze"):
            if not shutil.which(name, path=ENV["PATH"]):
                raise ValueError(f"missing {name}")
        if not Path("/usr/lib/python3.13/ensurepip").exists():
            raise ValueError("install python3.13-venv")
        if shutil.disk_usage("/opt").free < 512 * 1024**2:
            raise ValueError("insufficient free space")
        if cfg.server.visibility == "oauth" and not (self.fs.etc / "oauth.json").is_file():
            raise ValueError("missing oauth.json")
        if cfg.server.visibility != "oauth" and ((self.fs.etc / "tunnel-oauth.env").exists() or
                (self.fs.units / "dsm-mcp-ingress.socket").exists() or
                (self.fs.units / "openai-tunnel.service.d/60-debian-server-manager.conf").exists()):
            raise ValueError("cannot remove OAuth while a tunnel is configured")
        if cfg.server.visibility == "oauth":
            oauth = self.fs.etc / "oauth.json"
            if (oauth.is_symlink() or oauth.stat().st_uid != 0 or oauth.stat().st_mode & 0o027
                    or oauth.group() != "dsm-mcp" or not oauth.stat().st_mode & 0o040):
                raise ValueError("unsafe OAuth file")
        if cfg.minecraft.enabled:
            for directory in (cfg.minecraft.directory, cfg.minecraft.backups):
                if not Path(directory).is_dir() or Path(directory).resolve() != Path(directory):
                    raise ValueError("review existing Minecraft paths")
        if cfg.codex.enabled:
            account = pwd.getpwnam(cfg.server.owner)
            projects = Path(account.pw_dir) / cfg.codex.projects
            if not account.pw_uid or not projects.is_dir() or projects.resolve() != projects:
                raise ValueError("review owner and projects directory")

    def provision(self, cfg):
        existing = self.fs.installed.exists()
        for group in ("dsm-config", "dsm-bridge", "dsm-mcp"):
            try:
                grp.getgrnam(group)
            except KeyError:
                if existing:
                    raise ValueError("missing DSM identity on an existing installation")
                run("/usr/sbin/groupadd", "--system", group)
        for user, group in (("dsm-mcp", "dsm-mcp"), ("dsm-tunnel", "dsm-bridge")):
            try:
                account = pwd.getpwnam(user)
            except KeyError:
                if existing:
                    raise ValueError("missing DSM identity on an existing installation")
                run("/usr/sbin/useradd", "--system", "--gid", group, "--no-create-home",
                    "--home-dir", "/nonexistent", "--shell", "/usr/sbin/nologin", user)
                account = pwd.getpwnam(user)
            if (not account.pw_uid or grp.getgrgid(account.pw_gid).gr_name != group
                    or account.pw_shell not in ("/usr/sbin/nologin", "/bin/false")
                    or set(os.getgrouplist(user, account.pw_gid)) != {account.pw_gid}):
                raise ValueError(f"review existing system account {user}")
        for folder, owner in (("backups", "root"), ("owner", cfg.server.owner if cfg.codex.enabled else "")):
            if not owner:
                continue
            path = self.fs.state / folder
            if not path.exists():
                path.mkdir(mode=0o700)
                shutil.chown(path, user=owner, group="dsm-mcp")
                path.chmod(0o2750)
            if path.is_symlink() or path.owner() != owner or path.group() != "dsm-mcp":
                raise ValueError(f"review ownership: {path}")
        return grp.getgrnam("dsm-config").gr_gid

    def verify_environment(self, target):
        python = target / "venv/bin/python"
        if not python.is_file() or not os.access(python, os.X_OK):
            raise ValueError("missing release interpreter")
        run("/usr/bin/setpriv", "--reuid=nobody", "--regid=nogroup", "--clear-groups", "--no-new-privs",
            str(python), "-I", "-B", "-c",
            "import mcp, pydantic, uvicorn, httpx2, jwt, websockets; "
            "from importlib.metadata import version; "
            "raise SystemExit(0 if version('mcp').startswith('2.') else 1)", timeout=30)

    def build(self, target):
        build_environment(target)
        self.verify_environment(target)

    def services(self, names):
        state = {}
        for unit in sorted(names):
            if not unit.endswith((".socket", ".timer", ".service")):
                continue
            result = systemctl("show", unit, "-p", "ActiveState,UnitFileState,LoadState", check=False)
            props = dict(x.split("=", 1) for x in result.stdout.splitlines() if "=" in x)
            if props.get("LoadState") not in {"loaded", "not-found"}:
                raise ValueError(f"unknown unit state {unit}")
            if props["LoadState"] == "loaded" and not (self.fs.units / unit).is_file():
                raise ValueError(f"unexpected external unit: {unit}")
            if props.get("UnitFileState") in {"masked", "masked-runtime", "enabled-runtime", "linked", "linked-runtime"}:
                raise ValueError(f"review custom unit state: {unit}")
            if props.get("ActiveState") not in {"inactive", "failed", "active"}:
                raise ValueError(f"unit busy: {unit}")
            state[unit] = [props.get("UnitFileState") == "enabled", props.get("ActiveState") == "active"]
        return state

    def idle(self, cfg):
        for unit in BUSY:
            state = systemctl("show", unit, "-p", "ActiveState", "--value", check=False).stdout.strip()
            if state not in {"inactive", "failed"}:
                raise ValueError(f"busy or unknown: {unit}")
        if cfg.minecraft.enabled and os.path.lexists(Path(cfg.minecraft.backups, ".restore-in-progress")):
            raise ValueError("unfinished restore")
        requests = self.fs.root / "var/lib/dsm-admin/requests.sqlite3"
        if requests.is_symlink():
            raise ValueError("review administrative database")
        if requests.exists():
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(requests.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                pending = db.execute("""SELECT 1 FROM requests WHERE state IN ('running','outcome_unknown')
                    OR (state IN ('awaiting_console','awaiting_confirmation') AND expires>unixepoch()) LIMIT 1""")
                if pending.fetchone():
                    raise ValueError("review pending administrative jobs before upgrading")
        db = self.fs.root / "var/lib/dsm-codex/jobs.db"
        if db.exists():
            owner = db.owner()
            if owner == "root" or db.is_symlink() or (cfg.codex.enabled and owner != cfg.server.owner):
                raise ValueError("review Codex database")
            run("/usr/sbin/runuser", "-u", owner, "--", "/usr/bin/python3", "-I", "-c",
                "import sqlite3,sys; db=sqlite3.connect('file:/var/lib/dsm-codex/jobs.db?mode=ro',uri=True);"
                "sys.exit(bool(db.execute(\"SELECT 1 FROM jobs WHERE state IN ('running','cancelling',"
                "'outcome_unknown') OR (state='awaiting_confirmation' AND json_extract(data,'$.expires')>unixepoch()) LIMIT 1\").fetchone()))", timeout=10)

    def deactivate(self, removed, before):
        # Stop activation sockets/timers while the matching unit files still exist.
        for name in sorted(removed, key=lambda n: n.endswith(".service")):
            enabled, active = before.get(name, (False, False))
            if enabled:
                systemctl("disable", "--now", name)
            elif active:
                systemctl("stop", name)

    def activate(self, names, before, restart, added):
        managed = [str(self.fs.units / n) for n in names if n.endswith((".service", ".socket", ".timer"))]
        run("/usr/bin/systemd-analyze", "verify", "--man=no", *managed, timeout=45)
        wanted = {name for name in names if name.endswith((".timer", ".socket"))}
        systemctl("daemon-reload")
        systemctl("enable", "dsm-recover.service")
        for unit in sorted(wanted):
            if unit in added and before.get(unit) != [True, True]:
                systemctl("enable", "--now", unit)
        for unit in reversed(RUNTIME):
            if unit in restart and before.get(unit, [False, False])[1]:
                systemctl("restart", unit)
        for unit in wanted | set(RUNTIME).intersection(names):
            if (unit in wanted and unit in added) or before[unit][1]:
                systemctl("is-active", "--quiet", unit)
        self.health()

    def recover(self, before, boot=False):
        systemctl("daemon-reload")
        for unit, (enabled, active) in before.items():
            exists = (self.fs.units / unit).exists()
            if unit.endswith((".socket", ".timer")) or unit == "dsm-recover.service":
                if exists or not enabled:
                    systemctl("enable" if enabled else "disable", unit, check=exists)
            if not boot:
                if active and exists:
                    systemctl("restart" if unit in RUNTIME else "start", unit)
                elif not active and unit != "dsm-recover.service":
                    systemctl("stop", unit, check=exists)

    def health(self):
        cfg = self.fs.config
        from debian_manager.config.settings import load
        oauth = load(cfg).server.visibility == "oauth"
        payload = json.dumps({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
            "protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"dsm-doctor","version":"1"}}})
        for _ in range(5):
            client = http.client.HTTPConnection("localhost", timeout=4)
            try:
                client.sock = socket.socket(socket.AF_UNIX)
                client.sock.settimeout(4)
                client.sock.connect(str(self.fs.run / "mcp.sock"))
                client.request("POST", "/mcp", payload, {"Accept":"application/json, text/event-stream",
                                                        "Content-Type":"application/json"})
                reply = client.getresponse()
                if oauth and reply.status == 401:
                    return
                if not oauth and reply.status == 200:
                    info = json.loads(reply.read(65536))["result"]["serverInfo"]
                    if info["name"] == "debian-server-manager" and info["version"] == self.fs.active()["version"]:
                        return
            except (OSError, KeyError, ValueError, http.client.HTTPException):
                pass
            finally:
                client.close()
            time.sleep(1)
        raise RuntimeError("MCP health check failed")
