"""Local lifecycle interface. Never exposed through the MCP catalog."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import syslog
import tempfile

from debian_manager.config.settings import Settings, load, read_config
from .files import Layout
from .github import latest_github
from .host import Host, discover, render
from .manager import Manager
from .provision import provision, PACKAGES
from .migrations import adopt, legacy
from .releases import keyring_status, latest, publish_source, source_version

SOURCE = Path(__file__).resolve().parents[2]


def parser():
    cli = argparse.ArgumentParser(prog="dsm")
    sub = cli.add_subparsers(dest="action", required=True)
    for action in ("version", "doctor", "status", "rollback", "backup"):
        sub.add_parser(action)
    for action in ("install", "migrate", "configure"):
        command = sub.add_parser(action)
        command.add_argument("--config", type=Path)
        command.add_argument("--dry-run", action="store_true")
        if action == "install":
            command.add_argument("--adopt", action="store_true")
    setup = sub.add_parser("provision")
    setup.add_argument("integration", choices=["minecraft", *PACKAGES])
    setup.add_argument("--apply", action="store_true")
    setup.add_argument("--jar", type=Path)
    setup.add_argument("--sha256")
    update = sub.add_parser("update")
    choice = update.add_mutually_exclusive_group()
    choice.add_argument("--automatic", action="store_true")
    update.add_argument("--github", action="store_true", help="verify the official reviewed main revision")
    choice.add_argument("--check", action="store_true")
    choice.add_argument("--dry-run", action="store_true")
    sub.add_parser("recover").add_argument("--boot", action="store_true")
    sub.add_parser("release-source").add_argument("destination", type=Path)
    return cli


def execute(args):
    fs = Layout()
    host = Host(fs)
    manager = Manager(fs, host)
    action = args.action
    if action == "version":
        return source_version(SOURCE)
    if action == "release-source":
        if os.geteuid() == 0:
            raise ValueError("use an unprivileged maintainer account")
        publish_source(SOURCE, args.destination)
        return "Sign manifest.json separately before publishing."
    if action == "status":
        try:
            unit = load(fs.config).minecraft.service
        except FileNotFoundError:
            unit = Settings().minecraft.service
        except PermissionError:
            unit = None
        return {"version": source_version(SOURCE), "services": host.services({"debian-mcp.service", "debian-mcp.socket"}),
                "detected": discover(unit)}
    if os.geteuid() != 0:
        raise ValueError("use sudo")
    if action == "provision":
        if not args.apply:
            return provision(args.integration, False)
        if not sys.stdin.isatty() or input("Confirm integration name: ") != args.integration:
            raise ValueError("cancelled")
        with manager.lock():
            manager.backup()
            return provision(args.integration, True, args.jar, args.sha256)
    if action == "doctor":
        if not manager.check():
            raise ValueError("no managed installation")
        cfg = load()
        host.preflight(cfg)
        host.health()
        key = keyring_status(fs.etc / "trust/release.pgp")
        repository = bool(cfg.updates.repository)
        return {"mcp": "ok", "detected": discover(cfg.minecraft.service),
                "updates_configured": repository and (cfg.updates.github_auto or key == "present"),
                "github_auto": cfg.updates.github_auto,
                "update_repository_configured": repository, "update_keyring": key}
    if action == "update":
        initial = manager.check()
        if not initial:
            raise ValueError("no managed installation")
        cfg, raw = read_config(fs.config)
        lock = nullcontext() if args.check or args.dry_run else manager.deployment_lock()
        with lock, tempfile.TemporaryDirectory(prefix="dsm-release-") as folder:
            directory = Path(folder)
            highest = manager.highest()
            if args.automatic and not cfg.updates.github_auto:
                raise ValueError("automatic updates disabled")
            if args.github or cfg.updates.github_auto:
                version = latest_github(cfg.updates.repository, directory, highest)
            else:
                version = latest(cfg.updates.repository, directory, fs.etc / "trust/release.pgp",
                                 highest, check=args.check)
            if args.check or version == highest:
                return {"active": fs.active()["version"], "latest": version, "new_release": version != highest}
            source = directory / "source"
            if args.dry_run:
                host.preflight(cfg)
                return {"verified": version, "managed": sorted(render(source, cfg))}
            with manager.administrative_lock():
                if manager.check() != initial or read_config(fs.config) != (cfg, raw):
                    raise ValueError("installation changed during download; retry")
                return manager.apply(source, cfg, raw)
    if action in ("install", "migrate", "configure"):
        manager.require_idle_transaction()
        adopting = action == "migrate" or getattr(args, "adopt", False)
        if legacy(fs) and not adopting:
            raise ValueError("legacy installation detected; review migrate --dry-run")
        if action == "install" and fs.installed.exists():
            manager.check()
            return "already installed; use dsm configure or dsm update"
        if action == "configure" and not args.config:
            raise ValueError("supply --config /path/to/reviewed-root-owned.toml")
        cfg = adopt(fs) if adopting else Settings()
        if args.config:
            reviewed, raw = read_config(args.config)
            if adopting and (reviewed.server.visibility != cfg.server.visibility
                             or reviewed.server.owner != cfg.server.owner
                             or reviewed.server.remote_admin != cfg.server.remote_admin):
                raise ValueError("preserve the legacy identity and OAuth policy during adoption")
            cfg = reviewed
        else:
            raw = cfg.dump().encode()
        if args.dry_run:
            return {"legacy": legacy(fs), "detected": discover(cfg.minecraft.service), "managed": sorted(render(SOURCE, cfg)),
                    "candidate": cfg.dump()}
        if adopting and not args.config:
            raise ValueError("review migrate --dry-run, then supply --config with the reviewed settings")
        with manager.lock():
            return manager.apply(SOURCE, cfg, raw, adopting=adopting, configure=action == "configure")
    with manager.lock():
        if action == "backup":
            return str(manager.backup())
        if action == "recover":
            return manager.recover(args.boot)
        if action == "rollback":
            return manager.rollback()
    raise ValueError(action)


def main():
    args = parser().parse_args()
    audit = os.geteuid() == 0 and args.action not in {"version", "status", "doctor"}
    if audit:
        os.umask(0o022)
        syslog.openlog("dsm", facility=syslog.LOG_AUTHPRIV)
        syslog.syslog(f"action={args.action} state=started")
    try:
        result = execute(args)
    except (ValueError, KeyError, OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as error:
        if audit:
            syslog.syslog(f"action={args.action} state=failed type={type(error).__name__}")
        if isinstance(error, BlockingIOError):
            message = "another update or administrative action is in progress"
        elif isinstance(error, subprocess.CalledProcessError):
            message = f"{Path(error.cmd[0]).name} failed (exit {error.returncode})"
        else:
            message = str(error) if isinstance(error, (ValueError, OSError, RuntimeError)) else type(error).__name__
        raise SystemExit("DSM: " + message) from None
    if audit:
        syslog.syslog(f"action={args.action} state=completed")
    print(json.dumps(result, indent=2, ensure_ascii=False) if isinstance(result, dict) else result)
