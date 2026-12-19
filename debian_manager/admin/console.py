"""Local administrative operations and fixed OAuth execution paths."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import argparse
import fcntl
import json
import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import syslog
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

from debian_manager.collectors import debian
from debian_manager.integrations.minecraft import backups as archives
from debian_manager.integrations.minecraft import operations as minecraft
from debian_manager.integrations.minecraft import status as minecraft_status
from debian_manager.admin import suspend
from debian_manager.collectors import system
from debian_manager.collectors import telemetry
from debian_manager.admin.jobs import JobStore
from debian_manager.admin.policy import MAX_SUSPEND_MINUTES, MIN_SUSPEND_MINUTES, EffectAction, Operation, Particle, Category, AUDIO_RANGES, validate

OWNER = SETTINGS.server.owner
STATE = Path("/etc/debian-server-manager")
PENDING = Path("/var/lib/debian-server-manager/installation/pending.json")
SERVER_MANAGED = ("minecraft", "noip", "tailscale", "codex", "tunnel", "manager")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]+(?::[a-z0-9-]+)?")
APT_JOB = Path("/var/lib/dsm-admin/apt-job.json")
APT_UNIT = "dsm-apt-refresh.service"


def operation(args: list[str], timeout: int = 90) -> None:
    subprocess.run(args, env=system.ENV, timeout=timeout, check=True)


def manage_service(name: str, action: str) -> None:
    if name == "codex":
        command = [
            "/usr/bin/systemctl", "--user", f"--machine={OWNER}@.host", "--no-ask-password",
            action, "--", "codex-remote-control.service",
        ]
    else:
        unit = system.SERVICES[name][0]
        command = ["/usr/bin/systemctl", "--no-ask-password", action, "--", unit]
    operation(command)


def _minecraft(args) -> dict:
    action = args.minecraft_action
    if action == "recover-previous":
        return archives.recover_previous(apply=args.apply)
    if action == "effect":
        options = {field: getattr(args, field) for field in ("player", "message", "sound", "particle", "category", *AUDIO_RANGES)
                   if getattr(args, field) is not None}
        return minecraft.player_effect(args.effect, options)
    if action == "access":
        return minecraft.access(args.player)
    if action == "test-restore":
        return archives.test_restore(args.name)
    if action == "backup":
        active = _paper_state()
        _guard_backup(active)
        if active == "active":
            manage_service("minecraft", "stop")
        try:
            return archives.create_backup()
        finally:
            if active == "active":
                manage_service("minecraft", "start")
    if action == "verify":
        return archives.publish_backup_verification(args.name)
    if action == "restore-stage":
        return archives.prepare_restore(args.name, args.destination)
    if action == "restore":
        initial = _paper_state()
        return archives.restore_world(args.name, lambda verb: manage_service("minecraft", verb),
                                      before_stop=lambda: _guard_paper(initial))
    if action == "whitelist":
        return minecraft.whitelist(args.change, args.player)
    if action == "whitelist-history":
        if args.apply:
            current = minecraft.status()
            if current.get("active_state") != "inactive" or current.get("main_pid") != 0:
                raise ValueError("detén Minecraft antes de activar la lista histórica")
        command = [
            "/usr/sbin/runuser", "-u", "minecraft", "--", "/usr/bin/python3", "-I",
            str(Path(minecraft.__file__).with_name("whitelist_history.py")), "--server", SETTINGS.minecraft.directory,
        ]
        if args.apply:
            command.append("--apply")
        result = subprocess.run(
            command, capture_output=True, text=True, env=system.ENV, timeout=45, check=False,
        )
        if result.returncode:
            raise RuntimeError("no se pudo leer el historial local de Paper")
        return json.loads(result.stdout)
    if action in {"kick", "ban"}:
        return getattr(minecraft, action)(args.player, args.reason)
    if action == "pardon":
        return minecraft.pardon(args.player)
    if action == "announce":
        return minecraft.announce(args.message)
    if action == "save":
        return minecraft.save()
    if action == "command":
        return minecraft.rcon_command(args.command)
    raise ValueError("unknown Minecraft action")


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description="Administración local de Debian Server Manager")
    actions = cli.add_subparsers(dest="action", required=True)
    service = actions.add_parser("service")
    service.add_argument("service", choices=SERVER_MANAGED)
    service.add_argument("verb", choices=("start", "stop", "restart"))
    actions.add_parser("status")
    actions.add_parser("approve-codex").add_argument("task_id")
    delegation = actions.add_parser("codex-jobs", help="Control local de la delegación a Codex")
    delegation.add_argument("verb", choices=("status", "enable", "disable", "resolve"))
    delegation.add_argument("task_id", nargs="?")
    monitor = actions.add_parser("monitor")
    monitor.add_argument("verb", choices=("refresh", "resume"))
    monitor.add_argument("monitor", choices=tuple(debian.MONITORS))
    review = actions.add_parser("request", help="Inspecciona, aprueba o concilia una solicitud del broker")
    review.add_argument("decision", choices=("show", "approve", "resolve"))
    review.add_argument("request_id")
    timers = actions.add_parser("power")
    timers.add_argument("verb", choices=("reboot", "poweroff", "suspend"))
    timers.add_argument(
        "duration_minutes", type=int, nargs="?", metavar="MINUTOS",
        help=f"Duración de suspend, de {MIN_SUSPEND_MINUTES} a {MAX_SUSPEND_MINUTES} minutos",
    )
    apt = actions.add_parser("apt")
    apt.add_argument("verb", choices=("refresh", "upgrade"))
    apt.add_argument("package", nargs="*")
    actions.add_parser("oauth-resource")
    actions.add_parser("noip-refresh")
    smart = actions.add_parser("smart")
    smart.set_defaults(action="smart")
    mc = actions.add_parser("minecraft").add_subparsers(dest="minecraft_action", required=True)
    for name in ("backup", "save"):
        mc.add_parser(name)
    mc.add_parser("verify").add_argument("name")
    mc.add_parser("recover-previous").add_argument("--apply", action="store_true")
    effect = mc.add_parser("effect")
    effect.add_argument("effect", choices=get_args(EffectAction))
    effect.add_argument("player")
    effect.add_argument("--sound")
    effect.add_argument("--category", choices=get_args(Category))
    for axis in AUDIO_RANGES:
        effect.add_argument("--" + axis, type=float)
    effect.add_argument("--particle", choices=get_args(Particle))
    effect.add_argument("--message")
    mc.add_parser("access").add_argument("player")
    mc.add_parser("test-restore").add_argument("name")
    mc.add_parser("restore").add_argument("name")
    restoring = mc.add_parser("restore-stage")
    restoring.add_argument("name")
    restoring.add_argument("destination")
    mod = mc.add_parser("whitelist")
    mod.add_argument("change", choices=("add", "remove"))
    mod.add_argument("player")
    mc.add_parser("whitelist-history").add_argument("--apply", action="store_true")
    for name in ("kick", "ban"):
        mod = mc.add_parser(name)
        mod.add_argument("player")
        mod.add_argument("reason", nargs="?", default="")
    mc.add_parser("pardon").add_argument("player")
    mc.add_parser("announce").add_argument("message")
    mc.add_parser("command").add_argument("command")
    return cli


def _execute(args):
    if args.action == "approve-codex":
        if not os.isatty(0) or not os.isatty(1):
            raise ValueError("usa una terminal local de confianza")
        from debian_manager.security.approval import approve
        approve(args.task_id)
        audit_remote(args.task_id, "codex", "host_admin", "approved", origin="console")
        return {"approved": args.task_id}
    if args.action == "codex-jobs":
        switch = STATE / "codex.enabled"
        if args.verb == "resolve":
            if not re.fullmatch(r"[a-zA-Z0-9_-]{24}", args.task_id or ""):
                raise ValueError("indica el ID de la tarea incierta")
            if input("Comprueba en Codex que el turno terminó y repite el ID: ").strip() != args.task_id:
                raise ValueError("cancelled")
            account = pwd.getpwnam(OWNER)
            if not account.pw_uid:
                raise ValueError("invalid Codex owner")
            # Like the worker, this process needs read access to config.toml.
            operation(["/usr/bin/setpriv", f"--reuid={account.pw_uid}", f"--regid={account.pw_gid}",
                       "--groups=dsm-config", "--no-new-privs", "--",
                       "/opt/debian-server-manager/current/venv/bin/python", "-s", "-E", "-m",
                       "debian_manager.integrations.codex.jobs", args.task_id])
            return {"reviewed": args.task_id}
        if args.task_id is not None:
            raise ValueError("ID inesperado")
        if args.verb == "enable" and not switch.exists():
            if not remote_admin_enabled():
                raise ValueError("requiere administración OAuth")
            with switch.open("x", encoding="ascii") as stream:
                stream.write("enabled\n")
                os.fchmod(stream.fileno(), 0o644)
        elif args.verb == "disable":
            switch.unlink(missing_ok=True)
        return {"enabled": switch.exists() and switch.read_bytes() == b"enabled\n"}
    if args.action == "monitor":
        return monitor_action(args.verb + "_monitor", args.monitor)
    if args.action == "request":
        store = JobStore()
        job = store.get(args.request_id)
        if not job:
            raise ValueError("not_found")
        if args.decision == "show":
            return job
        if args.decision == "resolve" and archives.restore_marker().exists():
            raise ValueError("restore_recovery_required")
        print(json.dumps(job, ensure_ascii=True, indent=2))
        if input("Tras revisar el estado real, escribe el ID para continuar: ").strip() != args.request_id:
            raise ValueError("cancelled")
        result = store.review(args.request_id, args.decision)
        audit_remote(args.request_id, job["service"], job["action"], args.decision, origin="console")
        return result
    if args.action == "service":
        manage_service(args.service, args.verb)
    elif args.action == "power":
        if args.verb == "suspend":
            request = validate("debian", "suspend", {"duration_minutes": args.duration_minutes})
            result = execute_remote(request)
            if result["status"] == "rejected":
                raise ValueError(result["reason"])
            return result
        if args.duration_minutes is not None:
            raise ValueError("indica minutos solo para power suspend")
        operation(["/usr/bin/systemctl", "--no-ask-password", args.verb])
    elif args.action == "apt":
        if args.verb == "upgrade" and args.package and all(PACKAGE.fullmatch(package) for package in args.package):
            operation([
                "/usr/bin/apt-get", "-y", "--only-upgrade", "--no-remove", "install", "--", *args.package,
            ], timeout=900)
        elif args.verb == "refresh" and not args.package:
            operation(["/usr/bin/apt-get", "update"], timeout=600)
        else:
            raise ValueError("indica paquetes instalados por nombre para apt upgrade")
    elif args.action == "noip-refresh":
        operation(["/usr/bin/systemctl", "start", "dsm-noip-once.service"])
    elif args.action == "minecraft":
        return _minecraft(args)
    return {"status": "ok"}


def remote_admin_enabled() -> bool:
    if INSTALLED:
        from debian_manager.config.settings import load
        try:
            if PENDING.exists():
                return False
            current = load()
            return (SETTINGS.server.remote_admin and current.server == SETTINGS.server
                    and current.minecraft == SETTINGS.minecraft and current.codex == SETTINGS.codex
                    and current.integrations == SETTINGS.integrations)
        except (OSError, ValueError):
            return False
    return False


@contextmanager
def admin_lock():
    flags = os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open("/run/debian-server-manager/admin.lock", flags, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def audit_remote(request_id: str, service: str, action: str, state: str, *, origin: str) -> None:
    # Inputs here have been normalized by the policy and never include a token or an operand.
    syslog.openlog("dsm-admin", facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(
        syslog.LOG_NOTICE,
        f"actor={origin} request_id={request_id} action={service}.{action} state={state}",
    )


class Refused(Exception):
    """Only fixed reason codes may cross the broker boundary."""


def _check_upgrade(packages: list[str]) -> None:
    if shutil.disk_usage("/").free < 4 * 1024**3:
        raise Refused("insufficient_storage")
    code, output = system.command(
        ["/usr/bin/apt-get", "-s", "--only-upgrade", "--no-remove", "install", "--", *packages], timeout=20,
    )
    if code != 0 or not output.strip() or len(output.encode()) >= 262144:
        raise Refused("upgrade_simulation_unavailable")
    requested = set(packages)
    found = set()
    for line in output.splitlines():
        if line.startswith(("Remv ", "Purg ")):
            raise Refused("upgrade_scope_changed")
        if line.startswith(("Inst ", "Conf ")):
            fields = line.split()
            if len(fields) < 3 or fields[1] not in requested:
                raise Refused("upgrade_scope_changed")
            if fields[0] == "Inst":
                if not fields[2].startswith("["):
                    raise Refused("upgrade_scope_changed")
                found.add(fields[1])
    if not found:
        raise Refused("nothing_to_upgrade")


def _submit_apt(request: Operation) -> dict:
    with tempfile.NamedTemporaryFile(mode="w", dir=APT_JOB.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            json.dump({
                "action": request.action, "arguments": request.arguments, "expires": int(time.time()) + 30,
            }, stream)
            stream.flush()
            pending.replace(APT_JOB)
            operation(["/usr/bin/systemctl", "--no-ask-password", "start", "--", APT_UNIT], timeout=970)
            if APT_JOB.exists():
                raise RuntimeError("apt_request_not_consumed")
        finally:
            pending.unlink(missing_ok=True)
            APT_JOB.unlink(missing_ok=True)
    return {"status": "ok"}


def run_apt_worker() -> None:
    fd = os.open(APT_JOB, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        APT_JOB.unlink()
        data = stream.read(4097)
    if len(data) > 4096:
        raise ValueError("APT request is too large")
    record = json.loads(data)
    now = int(time.time())
    if type(record["expires"]) is not int or not now < record["expires"] <= now + 30:
        raise ValueError("APT request expired")
    request = validate("debian", record["action"], record["arguments"])
    if request.action == "apt_refresh":
        operation(["/usr/bin/apt-get", "update"], timeout=600)
        return
    if request.action != "apt_upgrade":
        raise ValueError("invalid APT action")
    packages = request.arguments["packages"]
    for package in packages:
        code, current = system.command(["/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status}", "--", package])
        if code != 0 or current != "installed":
            raise ValueError("package_not_installed")
    operation([
        "/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", "/usr/bin/apt-get", "-y", "--only-upgrade", "--no-remove",
        "-o", "Dpkg::Options::=--force-confold", "install", "--", *packages,
    ], timeout=900)


def _paper_state() -> str:
    if archives.restore_marker().exists():
        raise Refused("restore_recovery_required")
    state = minecraft.status()
    if not state.get("error") and state.get("load_state") == "loaded":
        if state.get("active_state") == "inactive" and state.get("main_pid") == 0 and state.get("result") == "success":
            return "inactive"
        if state.get("active_state") == "active" and (state.get("main_pid") or 0) > 0:
            return "active"
    raise Refused("paper_state_unknown")


def _require_empty(state: str) -> None:
    if state == "inactive":
        return
    try:
        response = minecraft.rcon_command("list")["response"]
        match = telemetry.PLAYER_LIST.fullmatch(re.sub(r"§.", "", response).strip())
        if match and match[1] == "0" and not match[2].strip():
            return
        if match and match[1] != "0":
            raise Refused("players_online")
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        pass
    raise Refused("occupancy_unknown")


def _guard_paper(initial: str) -> None:
    if _paper_state() != initial:
        raise Refused("paper_state_changed")
    _require_empty(initial)


def _guard_backup(initial: str) -> None:
    if shutil.disk_usage(minecraft.DEFAULT.backup_dir).free < archives.MIN_FREE_BYTES:
        raise Refused("insufficient_storage")
    _guard_paper(initial)


def _wait_ready() -> bool:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if minecraft_status._ping().get("reachable") is True and _paper_state() == "active":
                return True
        except (Refused, OSError, EOFError, ValueError, TypeError, AttributeError):
            pass
        time.sleep(2)
    return False


def _paper_operation(request: Operation, progress) -> dict:
    action = request.action
    progress("preflight")
    initial = _paper_state()
    progress("checking_occupancy" if action != "start" else "checking_state", {"initial_paper": initial})

    def change(verb):
        progress({"stop": "stopping", "start": "starting", "restart": "restarting"}[verb])
        manage_service("minecraft", verb)

    result = {"status": "ok"}
    if action == "restore":
        result = archives.restore_world(request.arguments["name"], lambda verb: manage_service("minecraft", verb),
                                         before_stop=lambda: _guard_paper(initial), progress=progress)
    elif action == "backup":
        _guard_backup(initial)
        if initial == "active":
            change("stop")
        try:
            progress("archiving")
            backup = archives.create_backup()
            result = {key: backup[key] for key in ("name", "valid", "entries")}
            progress("archive_verified", {"initial_paper": initial, "archive": result["name"]})
        except (OSError, ValueError, RuntimeError):
            result = {"status": "rejected", "reason": "archive_failed"}
        finally:
            if initial == "active":
                # Even a full SQLite volume must not strand an otherwise intact server.
                try:
                    progress("starting")
                finally:
                    manage_service("minecraft", "start")
    else:
        if action in {"stop", "restart"}:
            _guard_paper(initial)
        if action == "restart" and initial == "inactive":
            raise Refused("paper_inactive_use_start")
        change(action)

    if action == "stop" or (initial == "inactive" and action in {"restore", "backup"}):
        progress("checking_stopped")
        if _paper_state() != "inactive":
            raise RuntimeError("unexpected_state")
        return {**result, "paper": "inactive"}
    progress("checking_java")
    if not _wait_ready():
        return {**result, "status": "outcome_unknown", "error": "java_not_ready"}
    return {**result, "paper": "reachable"}


def monitor_action(action: str, monitor: str) -> dict:
    validate("debian", action, {"monitor": monitor})
    resume = action == "resume_monitor"
    unit = debian.MONITORS[monitor] + (".timer" if resume else ".service")
    fields = ("LoadState", "ActiveState", "UnitFileState", "Result", "InactiveEnterTimestampMonotonic")
    before = system.local_unit(unit, fields)
    if before.get("LoadState") != "loaded" or before.get("ActiveState") not in {"active", "inactive", "failed"}:
        return {"status": "rejected", "reason": "monitor_state_unknown"}
    if resume and before.get("UnitFileState") != "enabled":
        return {"status": "rejected", "reason": "monitor_not_enabled"}
    if before["ActiveState"] == "active":
        return {"status": "already_active", "monitor": monitor}
    operation(["/usr/bin/systemctl", "--no-ask-password", "start", "--", unit], timeout=65)
    after = system.local_unit(unit, fields)
    if resume:
        verified = after.get("ActiveState") == "active"
    else:
        stamp = after.get("InactiveEnterTimestampMonotonic")
        verified = (after.get("Result") == "success" and after.get("ActiveState") == "inactive"
                    and stamp and stamp != before.get("InactiveEnterTimestampMonotonic"))
    if not verified:
        return {"status": "rejected", "reason": "monitor_not_confirmed"}
    return {"status": "timer_active" if resume else "collector_finished", "monitor": monitor}


def execute_remote(request: Operation, *, progress=lambda phase, checkpoint=None: None) -> dict:
    service, action, args = request.service, request.action, request.arguments
    if service == "minecraft" and action in {"start", "stop", "restart", "backup", "restore"}:
        return _paper_operation(request, progress)
    if service == "minecraft" and action == "test_restore":
        progress("testing_extraction")
        try:
            return _minecraft(SimpleNamespace(minecraft_action="test-restore", **args))
        except (ValueError, OSError):
            raise Refused("restore_test_failed") from None
    progress("executing")
    if action in {"start", "stop", "restart"}:
        if service == "codex" and action == "start":
            operation(["/usr/bin/systemctl", "start", "dsm-codex-start.service"])
        else:
            manage_service(service, action)
        return {"status": "ok"}
    if service == "debian":
        if action in {"refresh_monitor", "resume_monitor"}:
            return monitor_action(action, args["monitor"])
        if action == "suspend":
            return suspend.schedule(args["duration_minutes"])
        if action in {"reboot", "poweroff"}:
            operation(["/usr/sbin/shutdown", f"--{action}", "+1"], timeout=10)
            return {"status": "scheduled", "delay_seconds": 60}
        return _submit_apt(request)
    if service == "noip":
        return _execute(SimpleNamespace(action="noip-refresh"))

    if action in {"whitelist_add", "whitelist_remove", "ban", "pardon"}:
        field = "whitelisted" if action.startswith("whitelist_") else "banned"
        expected = action in {"whitelist_add", "ban"}
        player = args["player"]
        if minecraft.access(player)[field] is expected:
            return {"status": "already_in_state", field: expected}
        if field == "whitelisted":
            minecraft.whitelist(action.removeprefix("whitelist_"), player)
        else:
            _minecraft(SimpleNamespace(minecraft_action=action, **args))
        progress("checking_access")
        actual = minecraft.access(player)[field]
        if actual is not expected:
            return {"status": "rejected", "reason": "access_change_unconfirmed", field: actual}
        return {"status": "verified", field: expected}
    if action in get_args(EffectAction):
        return minecraft.player_effect(action, args, progress=progress)
    if action == "title":
        return minecraft.display_title(args)
    if action == "verify_backup":
        result = _minecraft(SimpleNamespace(minecraft_action="verify", **args))
        return {"valid": result["valid"]}
    result = _minecraft(SimpleNamespace(minecraft_action=action, **args))
    if action == "save":
        if "Saved the game" not in result.get("response", ""):
            raise RuntimeError("paper_did_not_confirm_save")
        return {"status": "saved"}
    # Server-side messages can include chat text/player names and are not returned to the plugin.
    return {"status": "submitted_to_paper"}


def run_job(store: JobStore, job: dict, *, origin: str) -> dict:
    request_id, service, action = (job[field] for field in ("request_id", "service", "action"))
    audit_remote(request_id, service, action, "started", origin=origin)
    phase = "accepted"

    def progress(step, checkpoint=None):
        nonlocal phase
        store.progress(request_id, step, checkpoint)
        phase = step

    request = validate(service, action, job["arguments"])
    try:
        if request.critical:
            progress("preflight")
            if Path("/run/systemd/shutdown/scheduled").exists():
                raise Refused("shutdown_pending")
            if service in {"debian", "minecraft"}:
                code, _ = system.command([suspend.SYSTEMCTL, "is-active", "--quiet", *suspend.PENDING_UNITS])
                if code not in {3, 4}:
                    raise Refused("suspend_pending" if code == 0 else "scheduler_unknown")
            if service == "debian":
                workers = debian.maintenance_workers()
                if workers["unknown_workers"] or workers["active_workers"]:
                    raise Refused("maintenance_active_or_unknown")
                code, audit = system.command(["/usr/bin/dpkg", "--audit"], timeout=8)
                if code != 0 or audit.strip():
                    raise Refused("package_state_not_clean")
                if action in {"reboot", "poweroff", "suspend"}:
                    _require_empty(_paper_state())
                if action == "apt_upgrade":
                    _check_upgrade(request.arguments["packages"])
        result = execute_remote(request, progress=progress)
    except (Refused, archives.RestoreBlocked) as exc:
        result = {"status": "rejected", "reason": str(exc)}
        state = "outcome_unknown" if phase in {"checking_stopped", "swapping", "swapped"} else "failed"
    except (Exception, KeyboardInterrupt) as exc:
        ambiguous = (phase in {"prepared", "stopping", "starting", "restarting", "swapping", "swapped",
                                "checking_java", "checking_stopped"}
                     or (request.critical and phase == "executing")
                     or isinstance(exc, (TimeoutError, subprocess.TimeoutExpired, KeyboardInterrupt)))
        state = "outcome_unknown" if ambiguous else "failed"
        result = {"error": "execution_timeout" if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
                  else "execution_failed"}
    else:
        state = "failed" if result.get("status") == "rejected" or result.get("valid") is False else "completed"
        if result.get("status") == "outcome_unknown":
            state = "outcome_unknown"
    store.finish(request_id, state, result)
    audit_remote(request_id, service, action, state, origin=origin)
    return store.get(request_id)


def main() -> None:
    cli = parser()
    args = cli.parse_args()
    if os.geteuid() != 0:
        cli.error("usa sudo desde la consola SSH local")
    if INSTALLED:
        target = {"noip-refresh": "noip", "minecraft": "minecraft", "codex-jobs": "codex"}.get(args.action)
        if args.action == "service":
            target = args.service
        if args.action == "power" and args.verb == "suspend":
            target = "suspend"
        if target and not SETTINGS.enabled(target):
            cli.error("integration disabled")
    if args.action == "oauth-resource":
        print(system.tunnel_resource())
        return
    if args.action == "status":
        from debian_manager.integrations.codex.status import codex_status
        states = {name: system.service_status(name) for name in SERVER_MANAGED if name != "codex"}
        print(json.dumps({**states, "codex": codex_status()}, indent=2))
        return
    if args.action == "smart":
        print(json.dumps(telemetry.storage_health.collect_smart(), indent=2))
        return

    label = " ".join(
        getattr(args, field) for field in ("action", "service", "verb", "visibility", "minecraft_action")
        if hasattr(args, field)
    )
    syslog.openlog("dsm-admin", facility=syslog.LOG_AUTHPRIV)
    origin = os.environ.get("SUDO_UID", "0")
    if not origin.isdecimal():
        origin = "unknown"
    with admin_lock():
        if INSTALLED and PENDING.exists():
            cli.error("use dsm recover before administrative changes")
        syslog.syslog(syslog.LOG_NOTICE, f"actor_uid={origin} action={label} state=started")
        try:
            result = _execute(args)
        except (OSError, ValueError, RuntimeError, Refused, sqlite3.Error, subprocess.SubprocessError) as exc:
            syslog.syslog(syslog.LOG_ERR, f"actor_uid={origin} action={label} state=failed type={type(exc).__name__}")
            raise SystemExit(str(exc)) from None
        syslog.syslog(syslog.LOG_NOTICE, f"actor_uid={origin} action={label} state=completed")
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
