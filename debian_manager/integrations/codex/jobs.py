"""Single-writer durable Codex jobs, separate from the host administration lock."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import time
from pathlib import Path

from websockets.exceptions import ConnectionClosed

from debian_manager.admin.policy import MESSAGE_LIMIT
from debian_manager.integrations.codex import client as codex
from debian_manager.integrations.codex.client import Refused, clean
from debian_manager.mcp.codex import enabled
from debian_manager.config.runtime import SETTINGS

DB = Path("/var/lib/dsm-codex/jobs.db")
ACTIVE = {"running", "cancelling", "outcome_unknown"}
END = {"completed": "completed", "interrupted": "cancelled", "failed": "failed"}
LIFETIME = 3600
LOGGER = logging.getLogger("dsm-codex")


def default_model(models):
    choices = [m for m in models if re.fullmatch(r"gpt-\d+(?:\.\d+)*-sol", m) and "high" in models[m]]
    return max(choices, key=lambda m: tuple(map(int, m.split("-")[1].split("."))), default=None)


def needs_override(model, effort):
    return "astra" in model.lower() and effort not in {"none", "minimal", "low", "medium", "high"}


def choose(models, args):
    model = args["model"] or default_model(models)
    effort = args["effort"]
    if not model or effort not in models.get(model, []):
        raise Refused("invalid_model_or_effort")
    if needs_override(model, effort) and not args["explicit_astra_override"]:
        raise Refused("astra_requires_explicit_request")
    return model, effort


def digest(action, args):
    data = {k: v for k, v in args.items() if k != "confirmation_id"}
    return hashlib.sha256(json.dumps([action, data], sort_keys=True).encode()).hexdigest()


def fit_result(result, fields, flag):
    """Shorten only the response copy, accounting for ASCII escaping at both hops."""
    while len(json.dumps(result)) + 1 >= MESSAGE_LIMIT:
        candidates = [k for k in fields if result.get(k)]
        if not candidates:
            break  # The worker still rejects oversized metadata.
        key = max(candidates, key=lambda k: len(json.dumps(result[k])))
        value = result[key]
        result[key] = value[:len(value) // 2]
        result[flag] = True
    return result


def fit_page(result):
    """Preserve identifiers and paging positions when titles occupy most of a frame."""
    items = result.get("chats") or result.get("worktrees")
    if not items:
        return result
    field = "title" if "chats" in result else "directory"
    while len(json.dumps(result)) >= MESSAGE_LIMIT - 64:
        candidate = max(items, key=lambda row: len(json.dumps(row.get(field))))
        text = candidate.get(field)
        if not text:
            raise Refused("result_too_large")
        candidate[field] = text[:len(text) // 2]
        result["labels_truncated"] = True
    return result


def view(job, brief=False):
    keys = ["task_id", "status", "project", "chat_id", "mode", "kind", "model", "effort", "created", "updated",
            "effective_model", "parent", "phase", "worktree_id"]
    if not brief:
        keys.extend(["source", "create_project", "expires", "reason", "answer", "thread_tokens",
                     "answer_truncated", "explicit_astra_override", "deadline", "title", "source_turn"])
    result = {k: job[k] for k in keys if k in job}
    if not brief:
        result["project_path"] = job.get("project_path", str(codex.PROJECTS / job["project"]))
    if job.get("started"):
        result["elapsed_seconds"] = max(0, job.get("finished", int(time.time())) - job["started"])
    if job["status"] == "awaiting_confirmation":
        if job["mode"] == "host_admin":
            result["warning"] = "Acceso total con sudo y red. Confirma el alcance, modelo y esfuerzo."
        result.update(confirmation_id=job["task_id"], next_step="ask_owner_model_effort_and_target")
    if job.get("kind") == "rename" and job["status"] == "awaiting_confirmation":
        result["next_step"] = "ask_owner_title_and_target"
    if job.get("kind") == "steer":
        result["follow_task_id"] = job["parent"]
    return fit_result(result, ("answer",), "answer_truncated")


class Jobs:
    def __init__(self, path=DB):
        self.db = sqlite3.connect(path, timeout=2)
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, owner TEXT, state TEXT, updated INTEGER, data TEXT)""")
        self.lock = asyncio.Lock()
        self.work = set()

    def save(self, j, **values):
        now = int(time.time())
        previous = j.get("status")
        if previous in ACTIVE:
            latest = self.get(j["owner"], j["task_id"])
            if latest["status"] not in ACTIVE:
                j.update(latest)
                return
            if latest["status"] == "cancelling" and "status" not in values:
                j.update(status="cancelling", cancel_at=latest.get("cancel_at", now))
        j.update(updated=now, **values)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?)",
                            (j["task_id"], j["owner"], j["status"], now, json.dumps(j)))
        if previous != j["status"] or j["phase"] == "preview":
            LOGGER.warning("task=%s state=%s", j["task_id"], j["status"])

    def get(self, owner, key):
        row = self.db.execute("SELECT data FROM jobs WHERE owner=? AND id=?", (owner, key)).fetchone()
        if not row:
            raise Refused("not_found")
        job = json.loads(row[0])
        if job["status"] == "awaiting_confirmation" and job["expires"] <= time.time():
            self.save(job, status="expired", phase="expired")
        return job

    def active(self):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT data FROM jobs WHERE state IN ('running','cancelling','outcome_unknown')")]

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.work.add(task)
        task.add_done_callback(self.work.discard)

    async def handle(self, owner, expires, action, args):
        if expires <= time.time():
            raise Refused("authorization_expired")
        policy = SETTINGS.codex
        history = {"chat_list", "chat_read", "chat_turns", "sessions", "chat_rename"}
        if (action in history or args.get("chat_id")) and not policy.allow_chat_history:
            raise Refused("chat_history_disabled")
        if action in {"project_create", "chat_rename"} and not policy.allow_workspace_write:
            raise Refused("workspace_write_disabled")
        if action == "project_create":
            async with self.lock:
                if not enabled() or expires <= time.time():
                    raise Refused("authorization_expired")
                path = codex.create_folder(args["project"])
                LOGGER.warning("action=project_create state=completed")
                return dict(status="completed", project=path.name, project_path=str(path), created=True)
        if action == "worktrees":
            page = await asyncio.to_thread(codex.worktree_page, args["project"], args["offset"], args["limit"])
            return fit_page(page)
        if action in {"start", "continue", "chat_rename", "cancel"}:
            async with self.lock:
                if action == "cancel":
                    job = self.get(owner, args["task_id"])
                    async with codex.connect() as client:
                        await self.verify_job(client, job)
                        return await self.cancel(job)
                return await self.submit(owner, expires, action, args)
        async with codex.connect() as client:
            identity = await client.bind_account()
            params = {k: v for k, v in args.items() if k != "cursor"}
            scope = [owner, client.account_binding, action, params]
            cursor = codex.open_cursor(scope, args.get("cursor"))
            if action in {"chat_read", "chat_turns"}:
                read = client.history if action == "chat_read" else client.turns
                result = await read(**params, cursor=cursor)
            elif action == "list":
                result = await self.task_page(client, owner, params, cursor)
            elif action in {"status", "changes"}:
                job = self.get(owner, args["task_id"])
                await self.verify_job(client, job)
                if action == "changes":
                    changes = {"status": "ok", "task_id": job["task_id"], "task_status": job["status"],
                               "diff": job.get("diff"), "commands": job.get("commands"), "files": job.get("files"),
                               "summary": clean(job.get("answer"), 900), "partial": True}
                    result = fit_result(changes, ("diff", "files", "summary"), "changes_truncated")
                else:
                    result = view(job)
            elif action == "models":
                models = await client.models()
                start = args["offset"]
                end = start + args["limit"]
                result = dict(status="ok", models=list(client.model_details.values())[start:end],
                              default_model=default_model(models), default_effort="high",
                              partial=client.models_partial, next_offset=end if len(models) > end else None)
            elif action == "quota":
                result = dict(status="ok", quota=await client.quota(detailed=True))
            else:
                result = await self.browse(client, action, params, cursor)
            await client.same_chat_account(identity)
            if expires <= time.time() or not enabled():
                raise Refused("authorization_expired")
            if "next_cursor" in result:
                result["next_cursor"] = codex.seal_cursor(scope, result["next_cursor"])
            return fit_page(result)

    async def verify_job(self, client, job):
        await client.bind_account(job.get("account"))
        if job.get("account"):
            return
        # Legacy rows predate account bindings. Only a scoped thread match can authorize them.
        if not job.get("chat_id") or not await client.chats([job["project"]], 1, chat_id=job["chat_id"]):
            raise Refused("not_found")

    async def task_page(self, client, owner, args, cursor):
        # Creation time + id are stable while a task receives progress notifications.
        last, key = json.loads(cursor) if cursor else (2**62, "")
        rows = self.db.execute("""
            SELECT id, json_extract(data,'$.created') AS created FROM jobs
            WHERE owner=? AND (created,id)<(?,?) AND
            (? IS NULL OR json_extract(data,'$.project')=?)
            ORDER BY created DESC,id DESC LIMIT 51""",
            (owner, last, key, args["project"], args["project"])).fetchall()
        tasks = []
        next_cursor = None
        legacy_checks = 0
        for pos, (key, created) in enumerate(rows):
            if pos == 50 or len(tasks) >= args["limit"] or legacy_checks >= 5:
                next_cursor = json.dumps([rows[pos-1][1], rows[pos-1][0]])
                break
            job = self.get(owner, key)
            if args["state"] and args["state"] != job["status"]:
                continue
            if args["search"] and args["search"].casefold() not in job["project"].casefold():
                continue
            if not job.get("account"):
                if not job.get("chat_id"):
                    continue
                legacy_checks += 1
                try:
                    await self.verify_job(client, job)
                except Refused as exc:
                    if str(exc) not in {"not_found", "project_not_found", "project_configuration_requires_review"}:
                        raise
                    continue
            elif job["account"] != client.account_binding:
                continue
            tasks.append(view(job, brief=True))
        return dict(status="ok", order="created_desc", tasks=tasks, next_cursor=next_cursor)

    async def browse(self, client, action, args, cursor):
        policy = SETTINGS.codex
        project = codex.project_path(args["project"]) if args["project"] else None
        truncated = set()
        names = [project.name] if project else codex.projects(truncated=truncated)
        if action == "sessions":
            return await client.sessions(names, args["limit"], args["search"], bool(truncated))
        if action == "chat_list":
            chats, cursor = await client.chat_page(names, args["limit"], args["search"],
                                                    archived=args["archived"], cursor=cursor)
            return dict(status="ok", project=project.name if project else None,
                        project_path=str(project) if project else None, chats=chats, projects_partial=bool(truncated),
                        archived=args["archived"], next_cursor=cursor, coverage=client.chat_scope,
                        **({"hint": "search_without_project"} if project and args["search"] and not chats else {}))
        models = await client.models()
        chats, more, error = [], None, None
        if policy.allow_chat_history:
            try:
                chats, more = await client.chat_page(names, args["limit"], args["search"])
            except Refused as exc:
                error = str(exc)
        result = dict(status="ok", app_server_version=client.server_version, models=models, model_default_efforts=client.model_defaults,
                      models_partial=client.models_partial, default_model=default_model(models), default_effort="high",
                      modes=policy.modes(), always_ask=True, astra_max_without_explicit_request="high",
                      projects=names, projects_partial=bool(truncated), projects_root=str(codex.PROJECTS),
                      can_create_project=policy.allow_workspace_write, can_read_chats=policy.allow_chat_history,
                      recent_chats=chats, more_chats=bool(more), history_error=error,
                      coverage=client.chat_scope if policy.allow_chat_history else "disabled",
                      quota=await client.quota(), max_seconds=LIFETIME)
        if policy.allow_host_admin:
            result["host_admin"] = "Acceso al equipo, sudo y red. Exige todos los scopes y aprobación local."
        # The full model collection is used for validation even if only a subset fits in a single reply.
        while len(json.dumps(result)) >= MESSAGE_LIMIT - 128:
            if chats:
                chats.pop()
                result["more_chats"] = True
            elif len(names) > 1:
                names.pop()
                result["projects_partial"] = True
            elif len(models) > 1:
                key = next(key for key in reversed(models) if key != result["default_model"])
                models.pop(key)
                result["model_default_efforts"].pop(key, None)
                result["models_partial"] = True
            else:
                raise Refused("result_too_large")
        return result

    async def target(self, client, owner, action, args):
        identity = await client.bind_account()
        t = dict(account=client.account_binding)
        if args.get("title") and clean(args["title"], 80) != args["title"]:
            raise Refused("sensitive_title")
        if action == "chat_rename":
            t.update(project=args["project"], create_project=False, kind="rename", mode="metadata",
                     source=args["chat_id"], title=args["title"])
        else:
            model, effort = choose(await client.models(), args)
            t.update(model=model, effort=effort, explicit_astra_override=args["explicit_astra_override"])
        if action == "start":
            t.update(project=args["project"], create_project=args["create_project"], mode=args["mode"],
                     source=args["chat_id"], kind="fork" if args["chat_id"] else "new",
                     worktree_id=args["worktree_id"], title=args["title"], source_turn=args["through_turn"])
            if t["create_project"] and (t["source"] or t["mode"] not in {"workspace_write", "host_admin"}):
                raise Refused("invalid_new_project")
        elif action == "continue":
            parent = self.get(owner, args["task_id"])
            await self.verify_job(client, parent)
            if (parent["mode"] == "host_admin") != (args["host_admin"] is True):
                raise Refused("host_admin_mode_mismatch")
            if parent["status"] not in {"completed", "cancelled", "failed", "timed_out", "running"} or not parent.get("turn"):
                raise Refused("not_continuable")
            steering = parent["status"] == "running"
            if steering and (parent["model"], parent["effort"]) != (model, effort):
                raise Refused("active_turn_settings_fixed")
            t.update(parent=parent["task_id"], project=parent["project"], source=parent["chat_id"],
                     mode=parent["mode"], worktree_id=parent.get("worktree_id"),
                     kind="steer" if steering else "resume", create_project=False)
        if action != "chat_rename" and t["mode"] not in SETTINGS.codex.modes():
            raise Refused("mode_disabled")
        path = codex.execution_path(t["project"], t.get("worktree_id"), t["create_project"])
        t["project_path"] = str(path)
        stat = (path.parent if t["create_project"] else path).stat()
        t["binding"] = [stat.st_dev, stat.st_ino]
        if action == "continue" and parent.get("binding") != t["binding"]:
            raise Refused("target_changed")
        # The active turn may not be indexed yet. turn/steer requires its exact expectedTurnId.
        if t["source"] and t["kind"] != "steer":
            rows = await client.chats([t["project"]], 1, chat_id=t["source"])
            if not rows:
                raise Refused("chat_unavailable")
            if rows[0]["state"] not in {"idle", "notLoaded"}:
                raise Refused("chat_busy")
            if action == "continue" and rows[0].get("worktree_id") != t["worktree_id"]:
                raise Refused("target_changed")
            t["source_updated"] = rows[0]["updated"]
            t["source_title_hash"] = hashlib.sha256((rows[0].get("title") or "").encode()).hexdigest()
            t["source_account_binding"] = client.account_binding
            if t["kind"] == "fork":
                t["source_turn"] = await client.fork_point(t["source"], args["through_turn"])
            if action == "continue":
                page = await client.rpc("thread/turns/list", threadId=t["source"], limit=1,
                                        sortDirection="desc", itemsView="notLoaded")
                if not page["data"] or page["data"][0]["id"] != parent["turn"]:
                    raise Refused("chat_changed_select_again")
                t["source_turn"] = parent["turn"]
        await client.same_chat_account(identity)
        return t

    async def submit(self, owner, expires, action, args):
        requested = digest(action, args)
        key = args["confirmation_id"]
        if key:
            job = self.get(owner, key)
            if job["digest"] != requested:
                raise Refused("invalid_confirmation")
            if job["status"] != "awaiting_confirmation":
                async with codex.connect() as client:
                    await self.verify_job(client, job)
                return view(job)
        else:
            with self.db:
                self.db.execute("""DELETE FROM jobs WHERE updated<? AND state NOT IN
                                ('running','cancelling','outcome_unknown')""", (int(time.time())-30*86400,))
            if self.db.execute("SELECT count(*) FROM jobs").fetchone()[0] >= 2000:
                raise Refused("queue_full")
        async with codex.connect() as client:
            target = await self.target(client, owner, action, args)
            now = int(time.time())
            if not enabled() or expires <= now:
                raise Refused("authorization_expired")
            if not key:
                job = dict(owner=owner, task_id=secrets.token_urlsafe(18), digest=requested,
                           created=now, expires=min(expires, now+300), **target)
                self.save(job, status="awaiting_confirmation", phase="preview")
                return view(job)
            if job["expires"] <= now:
                raise Refused("confirmation_expired")
            if any(job.get(k) != v for k, v in target.items()):
                raise Refused("target_changed")
            if job["kind"] == "rename":
                # Persist uncertainty first. A lost reply must never cause a second mutation.
                self.save(job, status="outcome_unknown", phase="renaming", chat_id=job["source"])
                try:
                    await client.rpc("thread/name/set", threadId=job["source"], name=job["title"])
                    await client.bind_account(job["account"])
                except Refused as exc:
                    if str(exc) == "codex_rpc_thread_name_set_failed":
                        self.save(job, status="failed", phase="rename_rejected", finished=now)
                    raise
                self.save(job, status="completed", phase="renamed", finished=int(time.time()))
                return view(job)
            steering = job["kind"] == "steer"
            if not steering and self.active():
                raise Refused("codex_busy")
            if steering and self.get(owner, job["parent"])["status"] != "running":
                raise Refused("turn_ended")
            self.save(job, status="running", phase="starting", started=now, deadline=now+LIFETIME)
            if steering:
                parent = self.get(owner, job["parent"])
                try:
                    await client.rpc("turn/steer", threadId=parent["chat_id"], expectedTurnId=parent["turn"],
                                     input=[{"type": "text", "text": args["prompt"]}])
                except codex.RpcRejected:
                    self.save(job, status="failed", phase="steer_rejected", finished=int(time.time()))
                    raise
                except (Exception, asyncio.CancelledError):
                    self.save(job, status="outcome_unknown", phase="steer_unverified")
                    raise
                self.save(job, status="completed", phase="steered", finished=int(time.time()))
            else:
                self.spawn(self.run(job, args["prompt"]))
            return view(job)

    async def cancel(self, job):
        if job["status"] == "awaiting_confirmation":
            self.save(job, status="cancelled", phase="cancelled")
        elif job["status"] in ACTIVE and job.get("turn"):
            self.save(job, status="cancelling", phase="interrupt_requested", cancel_at=int(time.time()))
            async with codex.connect() as client:
                await self.verify_job(client, job)
                try:
                    await client.rpc("turn/interrupt", threadId=job["chat_id"], turnId=job["turn"])
                except Refused:
                    if self.get(job["owner"], job["task_id"])["status"] in ACTIVE:
                        raise
        elif job["status"] == "running" or (job["status"] == "outcome_unknown"
                and job.get("chat_id") and job["kind"] in {"new", "fork", "resume"}):
            self.save(job, status="cancelling", phase="interrupt_requested", cancel_at=int(time.time()))
        return view(self.get(job["owner"], job["task_id"]))

    def record(self, job, msg):
        p = msg["params"]
        method = msg["method"]
        turn = p.get("turn", {})
        if (p.get("threadId") != job["chat_id"] or (p.get("turnId") or turn.get("id")) != job["turn"]
                or job["status"] not in ACTIVE):
            return
        update = {}
        if method == "turn/completed":
            state = END.get(turn["status"], "outcome_unknown")
            if state == "cancelled" and job.get("timeout"):
                state = "timed_out"
            update.update(status=state, phase=state, finished=int(time.time()))
        elif method == "model/rerouted":
            update["effective_model"] = p["toModel"]
            if (needs_override(p["toModel"], job["effort"])
                    and not (needs_override(job["model"], job["effort"]) and job["explicit_astra_override"])):
                update.update(reason="astra_reroute_blocked", interrupt=True)
        elif method == "thread/tokenUsage/updated":
            update["thread_tokens"] = p["tokenUsage"]["total"].get("totalTokens")
        elif method == "turn/diff/updated":
            update["diff"] = clean(p["diff"], 2400)
        elif method in {"item/started", "item/completed"}:
            item = p["item"]
            kind = item["type"]
            if method == "item/started":
                update["phase"] = kind
            elif kind == "agentMessage" and item.get("phase") in {None, "final_answer"}:
                update["answer"] = clean(item.get("text"), 3000)
                update["answer_truncated"] = len(item.get("text") or "") > 3000
            elif kind == "commandExecution":
                commands = job.get("commands", [])
                update["commands"] = (commands + [dict(status=item.get("status"), exit_code=item.get("exitCode"))])[-10:]
            elif kind == "fileChange":
                files = list(job.get("files", []))
                for change in item.get("changes", []):
                    path = Path(change["path"])
                    if path.is_absolute():
                        try:
                            path = path.relative_to(job.get("project_path", codex.PROJECTS / job["project"]))
                        except ValueError:
                            continue
                    if ".." not in path.parts and str(path) not in files and len(files) < 20:
                        files.append(clean(str(path), 120))
                update["files"] = files
        if update:
            self.save(job, **update)

    async def run(self, job, prompt):
        dispatched = False
        try:
            async with asyncio.timeout(LIFETIME + 60), codex.connect() as client:
                if not enabled() or self.get(job["owner"], job["task_id"])["status"] == "cancelling":
                    self.save(job, status="cancelled", phase="cancelled", finished=int(time.time()))
                    return
                identity = await client.bind_account(job["account"])
                path = codex.execution_path(job["project"], job.get("worktree_id"), job["create_project"])
                st = (path.parent if job["create_project"] else path).stat()
                if [st.st_dev, st.st_ino] != job["binding"]:
                    raise Refused("target_changed")
                if job["create_project"]:
                    st = codex.create_folder(job["project"]).stat()
                    self.save(job, binding=[st.st_dev, st.st_ino])
                thread = await client.prepare(job)
                self.save(job, chat_id=thread)
                await client.same_chat_account(identity)
                st = codex.execution_path(job["project"], job.get("worktree_id")).stat()
                if [st.st_dev, st.st_ino] != job["binding"]:
                    raise Refused("target_changed")
                if self.get(job["owner"], job["task_id"])["status"] == "cancelling" or not enabled():
                    self.save(job, status="cancelled", phase="cancelled", finished=int(time.time()))
                    return
                self.save(job, phase="dispatching")
                dispatched = True
                reply = await client.rpc("turn/start", threadId=thread, input=[{"type": "text", "text": prompt}],
                                         permissions=codex.permission(job["mode"]), approvalPolicy="never", model=job["model"],
                                         effort=job["effort"], clientUserMessageId=job["task_id"])
                stop = self.get(job["owner"], job["task_id"])["status"] == "cancelling"
                self.save(job, turn=reply["turn"]["id"], phase="working", effective_model=job["model"])
                client.event = lambda msg: self.record(job, msg)
                for msg in client.pending:
                    client.event(msg)
                if stop and job["status"] in ACTIVE:
                    await self.cancel(job)
                if job["kind"] != "resume" and not client.account_changed:
                    try:
                        await client.rpc("thread/name/set", threadId=thread, name=job.get("title") or f"DSM · {job['project']} · {job['task_id'][:6]}")
                    except Refused:
                        self.save(job, reason="title_unavailable")
                await self.watch(client, job)
        except Exception as exc:
            if job["status"] in ACTIVE:
                # A local receive error (including event overflow) is not a negative
                # acknowledgement. Keep the single-writer guard until reconciliation.
                rejected = isinstance(exc, codex.RpcRejected) and not job.get("turn")
                state = "outcome_unknown" if dispatched and not rejected else "failed"
                self.save(job, status=state, phase=state, reason=str(exc) if isinstance(exc, Refused) else "connection_lost",
                          **({"finished": int(time.time())} if state == "failed" else {}))
                if state == "outcome_unknown" and job.get("chat_id"):
                    self.spawn(self.recover(job))

    async def watch(self, client, job):
        while job["status"] in ACTIVE:
            if client.account_changed:
                raise Refused("chat_account_changed")
            latest = self.get(job["owner"], job["task_id"])
            pending_cancel = latest["status"] == "cancelling" and time.time() >= latest.get("cancel_at", 0) + 15
            if time.time() >= job["deadline"] or not enabled() or job.get("interrupt") or pending_cancel:
                self.save(job, timeout=time.time() >= job["deadline"], status="cancelling", phase="interrupt_requested")
                await client.rpc("turn/interrupt", threadId=job["chat_id"], turnId=job["turn"])
                async with asyncio.timeout(15):
                    while job["status"] in ACTIVE:
                        await client.receive()
                return
            try:
                async with asyncio.timeout(5):
                    await client.receive()
            except TimeoutError:
                pass

    async def recover(self, job):
        """Read the known turn after a restart. Never submit the instruction a second time."""
        for attempt in range(750):
            if self.get(job["owner"], job["task_id"])["status"] not in ACTIVE:
                return
            try:
                async with codex.connect() as client:
                    await self.verify_job(client, job)
                    tid = job["chat_id"]
                    if not job.get("turn"):
                        # A lost turn/start response is recoverable only by the exact client message id.
                        found = await client.dispatched_turn(job)
                        if not found:
                            if attempt >= 11:
                                self.save(job, status="outcome_unknown", phase="turn_unverified")
                                return
                            await asyncio.sleep(5)
                            continue
                        self.save(job, turn=found, phase="turn_recovered")
                    cursor = None
                    for _ in range(5):
                        page = await client.rpc("thread/turns/list", threadId=tid, limit=50, cursor=cursor,
                                                sortDirection="desc", itemsView="notLoaded")
                        turn = next((t for t in page["data"] if t["id"] == job["turn"]), None)
                        cursor = page.get("nextCursor")
                        if turn or not cursor:
                            break
                    if turn and turn["status"] in END:
                        # The turn is final even when its optional transcript cannot be read.
                        try:
                            result = await client.rpc("thread/items/list", threadId=tid, turnId=job["turn"],
                                                      limit=10, sortDirection="desc", deferImages=True,
                                                      deferOutput={"commandExecution": True, "mcpToolCall": True})
                            items = [row.get("item", row) for row in reversed(result["data"])
                                     if row.get("turnId", job["turn"]) == job["turn"]]
                        except (Refused, ConnectionClosed, OSError, ValueError, KeyError, TypeError, AttributeError):
                            self.save(job, reason=job.get("reason") or "recovery_items_unavailable")
                            items = []
                        await client.bind_account(job.get("account"))
                        for item in items:
                            if (isinstance(item, dict) and item.get("type") == "agentMessage"
                                    and isinstance(item.get("text"), str)):
                                self.record(job, dict(method="item/completed", params=dict(
                                    threadId=tid, turnId=job["turn"], item=item)))
                        self.record(job, dict(method="turn/completed", params=dict(threadId=tid, turn=turn)))
                        return
                    if turn and (time.time() >= job["deadline"] or not enabled() or job.get("interrupt") or
                                 self.get(job["owner"], job["task_id"])["status"] == "cancelling"):
                        if time.time() >= job["deadline"] and not job.get("timeout"):
                            self.save(job, timeout=True)
                        await client.rpc("turn/interrupt", threadId=tid, turnId=job["turn"])
            except Exception:
                pass
            await asyncio.sleep(5)
        self.save(job, status="outcome_unknown", phase="recovery_exhausted")

    def restart(self):
        for job in self.active():
            self.save(job, status="cancelling" if job["status"] == "cancelling"
                      else "outcome_unknown", phase="worker_interrupted")
            if job.get("turn") or (job.get("chat_id") and job["kind"] in {"new", "fork", "resume"}):
                self.spawn(self.recover(job))


if __name__ == "__main__":
    # Local console after dropping privileges. Never open the owner database as root.
    import os
    import sys

    if os.geteuid() == 0 or len(sys.argv) != 2:
        raise SystemExit(2)
    jobs = Jobs()
    for job in jobs.active():
        if job["task_id"] == sys.argv[1] and job["status"] == "outcome_unknown":
            jobs.save(job, status="reviewed", phase="reviewed", finished=int(time.time()))
            break
    else:
        raise SystemExit("not_reviewable")
