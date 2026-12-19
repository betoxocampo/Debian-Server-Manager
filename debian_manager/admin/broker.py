"""Socket-activated executor. Every request is authorized with its own owner JWT."""

from __future__ import annotations
from debian_manager.config.runtime import INSTALLED, SETTINGS

import asyncio
import json
import os
import pwd
import socket
import sqlite3
import stat
import struct
from collections.abc import Callable
from pathlib import Path

from debian_manager.security import approval
from debian_manager.mcp import codex as codex_tools
from debian_manager.collectors import debian
from debian_manager.integrations.minecraft import operations as minecraft
from debian_manager.admin.console import admin_lock, audit_remote, remote_admin_enabled, run_job
from debian_manager.admin.jobs import JobStore
from debian_manager.admin.policy import MESSAGE_LIMIT, PLAYER, REQUEST_ID, SCOPES, validate
from debian_manager.security.oauth import READ_SCOPE, OAuthConfig, OwnerTokenVerifier

LOCKED = {"status": "busy"}


class Broker:
    def __init__(self, verifier: OwnerTokenVerifier, store: JobStore, peer_uid: int):
        self.verifier = verifier
        self.store = store
        self.peer_uid = peer_uid
        self.owner = verifier.config.owner_key
        self._active = 0

    async def dispatch(self, request: dict) -> dict:
        if not remote_admin_enabled():
            return {"status": "administration_disabled"}
        if not isinstance(request, dict):
            return {"status": "invalid_request"}
        token = request.get("token")
        if not isinstance(token, str):
            return {"status": "unauthorized"}
        access = await self.verifier.verify_token(token)
        if not access or READ_SCOPE not in access.scopes:
            return {"status": "unauthorized"}
        if not isinstance(request.get("op"), str):
            return {"status": "invalid_operation"}
        if INSTALLED:
            service = {"codex_task": "codex", "minecraft_access": "minecraft"}.get(request.get("op"), request.get("service"))
            if service and (not isinstance(service, str) or not SETTINGS.enabled(service)):
                return {"status": "integration_disabled"}
            if request.get("action") == "suspend" and not SETTINGS.integrations.suspend:
                return {"status": "disabled"}
        if request.get("op") == "codex_task":
            if SCOPES["codex"] not in access.scopes:
                return {"status": "insufficient_scope"}
            action = request.get("action")
            try:
                args = codex_tools.validated(action, request.get("arguments"))
            except ValueError:
                return {"status": "invalid_arguments"}
            if args.get("mode") == "host_admin" or (action == "continue" and args["host_admin"] is not False):
                if not set(SCOPES.values()).issubset(access.scopes):
                    return {"status": "insufficient_scope"}
            host = args.get("mode") == "host_admin" or args.get("host_admin") is True
            if host and not SETTINGS.codex.allow_host_admin:
                return {"status": "host_admin_disabled"}
            try:
                with admin_lock():
                    if not remote_admin_enabled():
                        return {"status": "administration_disabled"}
                    # Do not spend a console approval while a deployment holds the lock.
                    if host and args.get("confirmation_id") and not approval.consume(self.owner, action, args):
                        return {"status": "awaiting_console"}
                    result = await codex_tools.forward(self.owner, access.expires_at, action, args)
                    if host and not args.get("confirmation_id") and result.get("status") == "awaiting_confirmation":
                        approval.remember(self.owner, action, args, result, access.expires_at)
                        result.update(status="awaiting_console", next_step="local_approval_then_owner_confirmation")
            except BlockingIOError:
                return LOCKED
            if host:
                audit_remote(result.get("task_id", "none"), "codex", action, "host_request", origin="oauth_owner")
            return result
        if request.get("op") == "minecraft_access":
            if SCOPES["minecraft"] not in access.scopes:
                return {"status": "insufficient_scope"}
            player = request.get("player")
            if not isinstance(player, str) or not PLAYER.fullmatch(player):
                return {"status": "invalid_player"}
            return await asyncio.wait_for(asyncio.to_thread(minecraft.access, player), timeout=5)
        if request.get("op") == "cancel":
            service, key = request.get("service"), request.get("request_id")
            if not isinstance(service, str) or SCOPES.get(service) not in access.scopes:
                return {"status": "insufficient_scope"}
            if not isinstance(key, str) or not REQUEST_ID.fullmatch(key):
                return {"status": "not_found"}
            result = await asyncio.to_thread(self.store.cancel, key, self.owner, service)
            if result.get("cancelled"):
                audit_remote(key, service, result["action"], "cancelled", origin="oauth_owner")
            return result
        if request.get("op") == "recent":
            service, limit = request.get("service"), request.get("limit", 5)
            if not isinstance(service, str) or SCOPES.get(service) not in access.scopes:
                return {"status": "insufficient_scope"}
            if type(limit) is not int or not 1 <= limit <= 15:
                return {"status": "invalid_limit"}
            records = await asyncio.to_thread(self.store.recent, self.owner, service, limit)
            return {"status": "ok", "service": service, "requests": records}
        if request.get("op") == "status":
            request_id = request.get("request_id")
            if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
                return {"status": "not_found"}
            job = self.store.get(request_id, owner=self.owner)
            if not job or SCOPES[job["service"]] not in access.scopes:
                return {"status": "not_found"}
            if (job["service"] == "debian" and job["action"] == "reboot"
                    and job["status"] == "completed" and (job["result"] or {}).get("status") == "scheduled"):
                boot = debian.reboot_info()
                # UTC ISO timestamps on both sides. A later boot does not prove its cause.
                job["follow_up"] = {
                    "later_boot_observed": boot["booted_at"] > job["updated_at"] if boot["booted_at"] else None,
                    "booted_at": boot["booted_at"], "kernel_running": boot["kernel_running"],
                    "reboot_marker": boot["reboot_marker"],
                }
            return job
        if request.get("op") not in ("submit", "critical"):
            return {"status": "invalid_request"}

        try:
            operation = validate(request.get("service"), request.get("action"), request.get("arguments"))
        except ValueError as exc:
            return {"status": str(exc)}
        if request.get("op") == "critical" and not operation.critical:
            return {"status": "invalid_operation"}
        if operation.scope not in access.scopes:
            audit_remote("none", operation.service, operation.action, "scope_denied", origin="oauth_owner")
            return {"status": "insufficient_scope"}

        loop = asyncio.get_running_loop()
        started = loop.create_future()

        def publish(job):
            if not started.done():
                started.set_result(job)

        def immediate():
            try:
                with admin_lock():
                    if not remote_admin_enabled():
                        return {"status": "administration_disabled"}
                    try:
                        job, fresh = self.store.create(operation, access.expires_at, self.owner,
                                                       request.get("confirmation_id"), request.get("retry_key"))
                    except ValueError as exc:
                        code = str(exc)
                        if code not in {"invalid_confirmation", "authorization_expired",
                                        "reconciliation_required", "queue_full", "prank_cooldown",
                                        "invalid_retry_key", "retry_key_conflict"}:
                            raise
                        audit_remote("none", operation.service, operation.action, code, origin="oauth_owner")
                        return {"status": code}
                    if not fresh and operation.critical:
                        audit_remote(job["request_id"], operation.service, operation.action,
                                     job["status"], origin="oauth_owner")
                    if fresh and operation.background:
                        loop.call_soon_threadsafe(publish, job)
                    return run_job(self.store, job, origin="oauth_owner") if fresh else job
            except BlockingIOError:
                return LOCKED
            except (OSError, ValueError, sqlite3.Error):
                return {"status": "executor_unavailable"}

        if not operation.background:
            return await asyncio.to_thread(immediate)
        worker = loop.run_in_executor(None, immediate)
        try:
            done, _ = await asyncio.wait((worker, started), return_when=asyncio.FIRST_COMPLETED)
            return worker.result() if worker in done else started.result()
        finally:
            started.cancel()

    async def connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        channel = writer.get_extra_info("socket")
        credentials = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", credentials)
        admitted = uid == self.peer_uid and self._active < 8
        if admitted:
            self._active += 1
        try:
            if not admitted:
                result = {"status": "unauthorized" if uid != self.peer_uid else "busy"}
            else:
                line = await asyncio.wait_for(reader.readline(), timeout=5)
                if not line.endswith(b"\n") or len(line) > MESSAGE_LIMIT:
                    raise ValueError("invalid_message")
                result = await self.dispatch(json.loads(line))
            writer.write(json.dumps(result, ensure_ascii=True).encode() + b"\n")
            await asyncio.wait_for(writer.drain(), timeout=2)
        except (ValueError, OSError, TimeoutError, sqlite3.Error, RecursionError):
            pass
        finally:
            if admitted:
                self._active -= 1
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass


async def serve(listener: socket.socket, handler: Callable) -> None:
    server = await asyncio.start_unix_server(handler, sock=listener, limit=MESSAGE_LIMIT)
    async with server:
        await server.serve_forever()


def main() -> None:
    if (
        os.geteuid() != 0 or os.getenv("LISTEN_PID") != str(os.getpid())
        or os.getenv("LISTEN_FDS") != "1" or not stat.S_ISSOCK(os.fstat(3).st_mode)
    ):
        raise SystemExit("Se esperaba un socket de systemd para el ejecutor")
    config = OAuthConfig.load(Path("/etc/debian-server-manager/oauth.json"), trusted_owner=0)
    store = JobStore()
    store.initialize()
    broker = Broker(OwnerTokenVerifier(config), store, pwd.getpwnam("dsm-mcp").pw_uid)
    with socket.socket(fileno=3) as listener:
        asyncio.run(serve(listener, broker.connection))


if __name__ == "__main__":
    main()
