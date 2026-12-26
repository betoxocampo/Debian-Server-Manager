import json
import asyncio
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from debian_manager.integrations.codex import client
from debian_manager.integrations.codex import jobs
from debian_manager.mcp import codex as tools
from debian_manager.integrations.codex.client import Refused

SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.3-astra"
MODELS = {SOL: ["low", "high", "ultra"], "gpt-6-sol": ["high"], ASTRA: ["high", "xhigh", "persistent"]}
CHAT = "12345678-1234-1234-1234-123456789012"
OTHER = "22345678-1234-1234-1234-123456789012"
START = dict(project="demo", prompt="Revisa el proyecto")
OWNER = "a" * 64


class Fake:
    def __init__(self):
        self.calls = []
        self.pending = []
        self.event = None
        self.messages = asyncio.Queue()
        self.started = asyncio.Event()
        self.turn = "t1"
        self.updated = 10
        self.account_binding = "fixture-account"
        self.account_changed = False
        self.chat_scope = "owned_project_and_worktrees"

    async def bind_account(self, expected=None):
        if expected and expected != self.account_binding:
            raise Refused("chat_account_changed")
        return self.account_binding

    async def same_chat_account(self, identity):
        await self.bind_account(identity)

    async def fork_point(self, thread_id, requested):
        return requested or "t1"

    async def models(self):
        return MODELS

    async def prepare(self, job):
        return CHAT

    async def chats(self, names, limit, chat_id=None):
        return [{"chat_id": chat_id, "state": "idle", "updated": self.updated}]

    async def rpc(self, method, **kwargs):
        self.calls.append((method, kwargs))
        if method == "turn/start":
            self.started.set()
            return {"turn": {"id": self.turn}}
        if method == "thread/turns/list":
            return {"data": [{"id": self.turn, "status": "completed"}]}
        if method == "thread/items/list":
            return {"data": [{"type": "agentMessage", "text": "Recuperado"}]}
        if method == "turn/interrupt":
            self.end("interrupted")
        return {}

    def end(self, state="completed"):
        self.messages.put_nowait({"method": "turn/completed", "params": {
            "threadId": CHAT, "turn": {"id": self.turn, "status": state}}})

    async def receive(self):
        self.event(await self.messages.get())

    @asynccontextmanager
    async def connect(self):
        yield self


class CodexTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = root / "projects"
        self.root.mkdir()
        (self.root / "demo").mkdir()
        from debian_manager.config.settings import Settings, Codex
        policy = Codex(enabled=True, allow_workspace_write=True, allow_chat_history=True, allow_host_admin=True)
        self.enterContext(patch.object(jobs, "SETTINGS", Settings(codex=policy)))
        self.fake = Fake()
        self.store = jobs.Jobs(root / "jobs.sqlite")
        self.addCleanup(self.store.db.close)
        self.enterContext(patch.object(client, "PROJECTS", self.root))
        self.enterContext(patch.object(client, "connect", self.fake.connect))
        self.enterContext(patch.object(jobs, "enabled", return_value=True))

    async def call(self, op, args, owner=OWNER):
        return await self.store.handle(owner, int(time.time())+60, op, tools.validated(op, args))

    async def start(self, args=START):
        plan = await self.call("start", args)
        key = plan["confirmation_id"]
        result = await self.call("start", dict(args, confirmation_id=key))
        await asyncio.wait_for(self.fake.started.wait(), 1)
        self.assertEqual(result["status"], "running")
        return key

    async def finish(self):
        self.fake.end()
        await asyncio.wait_for(asyncio.gather(*self.store.work), 1)

    async def test_default_and_unauthorized_access(self):
        plan = await self.call("start", START)
        self.assertEqual((plan["model"], plan["effort"]), (SOL, "high"))
        self.assertEqual(plan["status"], "awaiting_confirmation")
        self.assertFalse(self.fake.calls)
        key = plan["task_id"]
        with self.assertRaisesRegex(Refused, "not_found"):
            await self.call("status", dict(task_id=key), "b"*64)
        with self.assertRaisesRegex(Refused, "authorization_expired"):
            await self.store.handle(OWNER, 1, "list", {})
        self.assertNotIn(START["prompt"], str(self.store.get(OWNER, key)))

    async def test_guard_astra_and_model_support(self):
        for effort in ("xhigh", "persistent"):
            args = dict(START, model=ASTRA, effort=effort)
            with self.assertRaisesRegex(Refused, "explicit"):
                await self.call("start", args)
            plan = await self.call("start", dict(args, explicit_astra_override=True))
            self.assertEqual(plan["status"], "awaiting_confirmation")
        for extra in (dict(model="unknown"), dict(effort="unknown"), dict(model=ASTRA, effort="low")):
            with self.assertRaisesRegex(Refused, "invalid_model"):
                await self.call("start", dict(START, **extra))
        self.assertEqual(jobs.default_model({"gpt-6.10-sol": ["high"], **MODELS}), "gpt-6.10-sol")
        self.assertIsNone(jobs.default_model({ASTRA: ["high"]}))

    async def test_bound_once_even_under_retries(self):
        plan = await self.call("start", START)
        args = dict(START, confirmation_id=plan["task_id"])
        for edit in (dict(prompt="otro"), dict(mode="workspace_write"), dict(model=ASTRA),
                     dict(effort="low"), dict(chat_id=CHAT), dict(project="otro")):
            with self.assertRaisesRegex(Refused, "invalid_confirmation"):
                await self.call("start", dict(args, **edit))
        await asyncio.gather(self.call("start", args), self.call("start", args))
        await self.finish()
        self.assertEqual((await self.call("start", args))["status"], "completed")
        calls = [v for k, v in self.fake.calls if k == "turn/start"]
        self.assertEqual(len(calls), 1)
        self.assertEqual((calls[0]["effort"], calls[0]["model"], calls[0]["approvalPolicy"]), ("high", SOL, "never"))

    async def test_cancel_and_expired_plan(self):
        for final in ("cancelled", "expired"):
            plan = await self.call("start", START)
            key = plan["task_id"]
            if final == "cancelled":
                await self.call("cancel", dict(task_id=key))
            else:
                self.store.save(self.store.get(OWNER, key), expires=1)
            result = await self.call("start", dict(START, confirmation_id=key))
            self.assertEqual(result["status"], final)
        self.assertFalse(self.fake.calls)

    async def test_destination_validation(self):
        (self.root / "linked").symlink_to(self.root / "demo")
        (self.root / "local").mkdir()
        (self.root / "local/.codex").mkdir()
        for bad in ("linked", "local", "../otro", "/etc", ".ssh", "none", "espacio ", "demo\\sub"):
            with self.assertRaises((Refused, ValueError), msg=bad):
                await self.call("start", dict(START, project=bad))
        for extra in (dict(command="id"), dict(cwd="/"), dict(create_project=1), dict(prompt=" "),
                      dict(prompt="á"*3500), dict(chat_id="bad"), dict(mode="danger-full-access")):
            with self.assertRaises(ValueError):
                await self.call("start", dict(START, **extra))
        self.assertEqual(client.projects(), ["demo"])

    async def test_project_create_standalone_and_named_targets(self):
        for name in ("Proyecto de ejemplo", "Área de pruebas"):
            created = await self.call("project_create", {"project": name})
            self.assertEqual(created["project_path"], str(self.root / name))
            self.assertEqual((self.root / name).stat().st_mode & 0o777, 0o700)
            self.assertIn(name, client.projects())
            with self.assertRaisesRegex(Refused, "project_exists"):
                await self.call("project_create", {"project": name})
            plan = await self.call("start", dict(START, project=name, mode="workspace_write"))
            self.assertEqual(plan["project_path"], created["project_path"])
        self.assertFalse(self.fake.calls)
        self.assertFalse(self.store.active())

    async def test_no_folder_outside_projects_or_when_disabled(self):
        (self.root / "link").symlink_to(self.root.parent)
        for name in ("link", "../escape", "nested/nested", "/tmp", ".ssh", "demo\n"):
            with self.assertRaises((Refused, ValueError)):
                await self.call("project_create", {"project": name})
        with patch.object(jobs, "enabled", return_value=False):
            with self.assertRaises(Refused):
                await self.call("project_create", {"project": "new"})
        self.assertFalse((self.root / "new").exists())

    async def test_history_read_by_id_through_worker(self):
        c = client.Client(None)
        c.chat_account = AsyncMock(return_value=(("fixture-user",), True))
        row = dict(id=CHAT, cwd=str(self.root / "demo"), source="vscode", ephemeral=False, updatedAt=9, status={"type": "idle"})
        c.rpc = AsyncMock(side_effect=[
            {"data": [row]},
            {"data": [{"item": {"type": "agentMessage", "phase": "final_answer", "text": "fixture"}}]},
        ])
        with patch.object(self.fake, "history", c.history, create=True):
            result = await self.call("chat_read", dict(project="demo", chat_id=CHAT))
        lookup, read = c.rpc.await_args_list
        self.assertEqual(lookup.args, ("thread/list",))
        self.assertEqual(lookup.kwargs["includedThreadIds"], [CHAT])
        self.assertEqual(lookup.kwargs["cwd"], [row["cwd"]])
        self.assertTrue(lookup.kwargs["useStateDbOnly"])
        self.assertTrue(lookup.kwargs["currentAccountOnly"])
        self.assertEqual(read.args, ("thread/items/list",))
        self.assertEqual(read.kwargs["threadId"], CHAT)
        self.assertEqual(result["messages"][0]["text"], "fixture")

    def row(self, chat_id=CHAT, cwd=None, **kw):
        return dict(id=chat_id, cwd=str(cwd or self.root / "demo"), source="appServer",
                    ephemeral=False, updatedAt=9, status={"type": "idle"}, name="Mejora integral") | kw

    def chat_client(self):
        c = client.Client(None)
        c.chat_account = AsyncMock(return_value=(("fixture-user",), True))
        return c

    async def test_list_live_nested_cursor_and_casefold(self):
        nested = self.root / "demo" / "subdir"
        nested.mkdir()
        c = self.chat_client()
        c.rpc = AsyncMock(side_effect=[
            {"data": [self.row(cwd=self.root / "unrelated")], "nextCursor": "second"},
            {"data": [self.row(cwd=nested, status={"type": "active"})], "nextCursor": "third"},
        ])
        with patch.object(self.fake, "chat_page", c.chat_page, create=True):
            result = await self.call("chat_list", dict(project="demo", limit=1, search="MEJORA"))
        self.assertTrue(result["next_cursor"].endswith(".third"))
        self.assertEqual(result["chats"][0]["state"], "active")
        self.assertEqual(result["chats"][0]["project"], "demo")
        for call in c.rpc.await_args_list:
            self.assertTrue(call.kwargs["currentAccountOnly"])
            self.assertFalse(call.kwargs["useStateDbOnly"])
            self.assertIn(str(nested), call.kwargs["cwd"])
            self.assertNotIn(str(self.root / "unrelated"), call.kwargs["cwd"])
            self.assertEqual(call.kwargs["limit"], 1)
        self.assertEqual(c.rpc.await_args_list[1].kwargs["cursor"], "second")

    async def test_worktree_membership_requires_reciprocal_owner_links(self):
        home = self.root.parent
        root = self.root / "demo"
        record = root / ".git/worktrees/one"
        record.mkdir(parents=True)
        linked = home / ".codex/worktrees/abc/demo"
        linked.mkdir(parents=True)
        (record / "commondir").write_text("../..\n")
        (record / "gitdir").write_text(str(linked / ".git") + "\n")
        (linked / ".git").write_text(f"gitdir: {record}\n")
        nested = linked / "notebook"
        nested.mkdir()
        with patch.object(client, "HOME", home):
            self.assertEqual(client.project_worktrees(root), [linked])
            c = self.chat_client()
            c.rpc = AsyncMock(return_value={"data": [self.row(cwd=nested)]})
            result, _ = await c.chat_page(["demo"], 5)
            self.assertEqual(result[0]["chat_id"], CHAT)
            (linked / ".git").write_text("gitdir: /some/other/path\n")
            c.rpc.reset_mock()
            result, _ = await c.chat_page(["demo"], 5)
            self.assertEqual(result, [])
            self.assertEqual(client.project_worktrees(root), [])
            (linked / ".git").unlink()
            (linked / ".git").symlink_to(record / "gitdir")
            self.assertEqual(client.project_worktrees(root), [])

    async def test_directory_bound_is_reported_not_hidden(self):
        (self.root / "demo/one").mkdir()
        c = self.chat_client()
        c.rpc = AsyncMock(return_value={"data": []})
        with patch.object(client, "MAX_CHAT_CWDS", 1):
            rows, _ = await c.chat_page(["demo"], 1)
            self.assertEqual(rows, [])
            self.assertEqual(c.chat_scope, "owned_project_and_worktrees_partial")
            with self.assertRaisesRegex(Refused, "chat_scope_incomplete"):
                await c.chat_page(["demo"], 1, chat_id=CHAT)

    async def test_indexed_id_missing_repairs_without_unscoped_history(self):
        c = self.chat_client()
        c.rpc = AsyncMock(side_effect=[
            {"data": []}, {"data": [self.row(chat_id=OTHER)], "nextCursor": "more"},
            {"data": [self.row()]},
        ])
        result, cursor = await c.chat_page(["demo"], 1, chat_id=CHAT, archived=True)
        self.assertEqual(result[0]["chat_id"], CHAT)
        self.assertIsNone(cursor)
        first, second, third = c.rpc.await_args_list
        self.assertEqual(first.kwargs["includedThreadIds"], [CHAT])
        self.assertTrue(first.kwargs["useStateDbOnly"])
        self.assertNotIn("includedThreadIds", second.kwargs)
        self.assertEqual(first.kwargs["cwd"], second.kwargs["cwd"])
        self.assertFalse(second.kwargs["useStateDbOnly"])
        self.assertEqual(third.kwargs["cursor"], "more")
        self.assertTrue(all(call.kwargs["archived"] and call.kwargs["currentAccountOnly"]
                            for call in c.rpc.await_args_list))

    async def test_chat_listing_reports_incomplete_and_cursor_cycle(self):
        c = self.chat_client()
        c.rpc = AsyncMock(side_effect=[{"data": []}] + [
            {"data": [], "nextCursor": str(i)} for i in range(client.MAX_CHAT_PAGES)
        ])
        with self.assertRaisesRegex(Refused, "chat_lookup_incomplete"):
            await c.chat_page(["demo"], 1, chat_id=CHAT)
        c.rpc = AsyncMock(return_value={"data": [], "nextCursor": "repeat"})
        with self.assertRaisesRegex(Refused, "chat_cursor_repeated"):
            await c.chat_page(["demo"], 1)
        c.rpc = AsyncMock(side_effect=[{"data": [], "nextCursor": str(i)}
                                       for i in range(client.MAX_CHAT_PAGES)])
        rows, cursor = await c.chat_page(["demo"], 1)
        self.assertEqual(rows, [])
        self.assertEqual(cursor, str(client.MAX_CHAT_PAGES-1))

    async def test_symlink_and_missing_account_fail_closed(self):
        outside = self.root.parent / "private"
        outside.mkdir()
        alias = self.root / "demo" / "alias"
        alias.symlink_to(outside)
        c = self.chat_client()
        c.rpc = AsyncMock(return_value={"data": [self.row(cwd=alias)]})
        result, _ = await c.chat_page(["demo"], 1)
        self.assertEqual(result, [])
        c = client.Client(None)
        for account in (None, {"type":"apiKey"}, {"type":"chatgpt", "email":None}):
            c.rpc = AsyncMock(return_value={"account":account})
            with self.assertRaisesRegex(Refused, "chatgpt_account_required"):
                await c.chat_page(["demo"], 1)
            self.assertEqual(c.rpc.await_args.args, ("account/read",))
        c = client.Client(None)
        account = {"account":{"type":"chatgpt", "email":"fixture@example.invalid"}}
        scope = {"activeSessionId":"fixture-session", "sessions":[{
            "email":"fixture@example.invalid", "isActive":True, "sessionId":"fixture-session",
            "userId":"fixture-user", "selectedWorkspaceAccountId":"fixture-workspace"}]}
        changed = {"account":{"type":"chatgpt", "email":"different@example.invalid"}}
        c.rpc = AsyncMock(side_effect=[account, scope, {"data":[self.row()]}, changed,
            dict(scope, sessions=[dict(scope["sessions"][0], email="different@example.invalid")])])
        with self.assertRaisesRegex(Refused, "chat_account_changed"):
            await c.chat_page(["demo"], 1)

    async def test_expanded_history_requires_one_verified_current_session(self):
        c = client.Client(None)
        account = {"account":{"type":"chatgpt", "email":"fixture@example.invalid"}}
        active = {"email":"fixture@example.invalid", "isActive":True, "sessionId":"fixture-session",
                  "userId":"fixture-user", "selectedWorkspaceAccountId":"fixture-workspace"}
        c.rpc = AsyncMock(side_effect=[account, {"activeSessionId":"fixture-session",
                                                "sessions":[active, dict(active, sessionId="other")]}])
        with self.assertRaisesRegex(Refused, "chat_account_scope_ambiguous"):
            await c.chat_page(["demo"], 1)
        self.assertFalse(any(call.args == ("thread/list",) for call in c.rpc.await_args_list))
        c.rpc = AsyncMock(side_effect=[account, Refused("codex_rpc_accountSession_list_failed"),
            {"data":[self.row()]}, account, Refused("codex_rpc_accountSession_list_failed")])
        with self.assertRaisesRegex(Refused, "accountSession_list_failed"):
            await c.chat_page(["demo"], 1)
        self.assertEqual(c.rpc.await_count, 2)

    async def test_account_switch_between_preview_and_confirmation(self):
        args = dict(START, chat_id=OTHER)
        plan = await self.call("start", args)
        self.fake.account_binding = "different-fixture-account"
        with self.assertRaisesRegex(Refused, "target_changed"):
            await self.call("start", dict(args, confirmation_id=plan["task_id"]))

    async def test_history_disabled_blocks_browsing_and_forks_but_not_owned_tasks(self):
        policy = replace(jobs.SETTINGS.codex, allow_chat_history=False)
        with patch.object(jobs, "SETTINGS", replace(jobs.SETTINGS, codex=policy)):
            with patch.object(client, "connect") as connect:
                for action, args in (("chat_list", dict(project="demo")),
                                     ("chat_read", dict(project="demo", chat_id=CHAT)),
                                     ("start", dict(START, chat_id=CHAT))):
                    with self.subTest(action=action), self.assertRaisesRegex(Refused, "chat_history_disabled"):
                        await self.call(action, args)
                connect.assert_not_called()
            key = await self.start()
            await self.finish()
            follow = dict(task_id=key, prompt="Continúa")
            with self.assertRaisesRegex(Refused, "not_found"):
                await self.call("continue", follow, "b"*64)
            plan = await self.call("continue", follow)
            self.assertEqual((plan["kind"], plan["status"]), ("resume", "awaiting_confirmation"))
            self.assertEqual(plan["mode"], "read_only")

    async def test_history_check_membership_on_every_page(self):
        c = client.Client(None)
        c.chat_account = AsyncMock(return_value=(("fixture-user",), True))
        for change in ({"cwd": str(self.root / "other")}, {"id": OTHER}, {"ephemeral": True},
                       {"source": "subAgent"}):
            row = dict(id=CHAT, cwd=str(self.root / "demo"), source="vscode", ephemeral=False, updatedAt=9, status={"type":"idle"})
            c.rpc = AsyncMock(return_value={"data": [dict(row, **change)]})
            with self.assertRaisesRegex(Refused, "chat_unavailable"):
                await c.history("demo", CHAT, cursor="0:0:cursor")
            self.assertEqual(c.rpc.await_count, 2)
            self.assertTrue(all(call.kwargs["currentAccountOnly"] for call in c.rpc.await_args_list))
            self.assertTrue(all(call.args == ("thread/list",) for call in c.rpc.await_args_list))

    async def test_history_returns_only_conversation_and_filters_secrets(self):
        c = client.Client(None)
        c.chat_account = AsyncMock(return_value=(("fixture-user",), True))
        c.chat_page = AsyncMock(return_value=([{"chat_id": CHAT}], None))
        items = [
            dict(type="reasoning", text="hidden"),
            dict(type="commandExecution", aggregatedOutput="hidden"),
            dict(type="agentMessage", phase="commentary", text="hidden"),
            dict(type="agentMessage", phase="final_answer", text="Listo\nAuthorization: hidden"),
            dict(type="userMessage", content=[dict(type="text", text="Hola"), dict(type="image", url="hidden")]),
        ]
        c.rpc = AsyncMock(return_value={"data": [{"item": item} for item in items]})
        result = await c.history("demo", CHAT, archived=True)
        self.assertNotIn("hidden", str(result))
        self.assertEqual([m["role"] for m in result["messages"]], ["assistant", "user"])
        self.assertEqual(result["messages"][1]["text"], "Hola")
        self.assertTrue(c.chat_page.await_args.kwargs["archived"])

    async def test_history_bounded_cursor_preserves_long_message(self):
        c = client.Client(None)
        c.chat_account = AsyncMock(return_value=(("fixture-user",), True))
        c.chat_page = AsyncMock(return_value=([{"chat_id": CHAT}], None))
        message = "🙂" * 2000 + " final"
        c.rpc = AsyncMock(return_value={"data": [{"item": dict(type="agentMessage", text=message)}]})
        cursor = None
        collected = ""
        for _ in range(10):
            page = await c.history("demo", CHAT, cursor=cursor)
            self.assertLess(len(tools.encode(page)), tools.MESSAGE_LIMIT)
            collected += "".join(m["text"] for m in page["messages"])
            cursor = page["next_cursor"]
            if not cursor:
                break
        self.assertIsNone(cursor)
        self.assertEqual(collected, message)
        with self.assertRaisesRegex(Refused, "invalid_cursor"):
            await c.history("demo", CHAT, cursor="invalid")

    async def test_create_only_on_confirmation(self):
        args = dict(START, project="nuevo", create_project=True, mode="workspace_write")
        plan = await self.call("start", args)
        self.assertFalse((self.root / "nuevo").exists())
        await self.call("start", dict(args, confirmation_id=plan["task_id"]))
        await self.finish()
        self.assertEqual((self.root / "nuevo").stat().st_mode & 0o777, 0o700)

    async def test_chat_binding(self):
        args = dict(START, chat_id=OTHER)
        plan = await self.call("start", args)
        self.assertEqual(plan["kind"], "fork")
        self.fake.updated += 1
        with self.assertRaisesRegex(Refused, "target_changed"):
            await self.call("start", dict(args, confirmation_id=plan["task_id"]))

    async def test_interrupt_only_bound_turn(self):
        key = await self.start()
        plan = await self.call("start", START)
        with self.assertRaisesRegex(Refused, "busy"):
            await self.call("start", dict(START, confirmation_id=plan["task_id"]))
        await self.call("cancel", dict(task_id=key))
        await asyncio.wait_for(asyncio.gather(*self.store.work), 1)
        self.assertIn(("turn/interrupt", dict(threadId=CHAT, turnId="t1")), self.fake.calls)
        self.assertEqual(self.store.get(OWNER, key)["status"], "cancelled")

    async def test_status_filters_and_steer(self):
        key = await self.start()
        args = dict(task_id=key, prompt="Comprueba los cambios")
        with self.assertRaisesRegex(Refused, "settings_fixed"):
            await self.call("continue", dict(args, model=ASTRA))
        plan = await self.call("continue", args)
        self.assertEqual(plan["kind"], "steer")
        await self.call("continue", dict(args, confirmation_id=plan["task_id"]))
        self.assertIn("turn/steer", [k for k, v in self.fake.calls])
        for chat, turn, text in ((CHAT, "t1", "Resultado\npassword=private"), (OTHER, "t1", "wrong"), (CHAT, "t2", "wrong")):
            self.fake.event(dict(method="item/completed", params=dict(threadId=chat, turnId=turn,
                                 item=dict(type="agentMessage", text=text, phase="final_answer"))))
        self.fake.event(dict(method="turn/diff/updated", params=dict(threadId=CHAT, turnId="t1", diff="+api_key=private")))
        await self.finish()
        data = await self.call("status", dict(task_id=key))
        self.assertEqual(data["answer"], "Resultado\n[omitido]")
        self.assertNotIn("private", str(await self.call("changes", dict(task_id=key))))
        self.assertNotIn("Resultado", str(await self.call("list", {})))
        self.assertEqual((await self.call("continue", args))["kind"], "resume")
        self.fake.turn = "manual"
        with self.assertRaisesRegex(Refused, "chat_changed"):
            await self.call("continue", args)

    async def test_unicode_task_results_fit_worker_and_broker(self):
        key = await self.start()
        await self.finish()
        job = self.store.get(OWNER, key)
        self.store.save(job, answer="🙂" * 3000, answer_truncated=False, diff="界" * 2400,
                        files=[str(n) + "界" * 110 for n in range(20)])
        status = await self.call("status", dict(task_id=key))
        changes = await self.call("changes", dict(task_id=key))
        for result in (status, changes):
            self.assertLess(len(json.dumps(result).encode()) + 1, tools.MESSAGE_LIMIT)
        self.assertTrue(status["answer_truncated"])
        self.assertTrue(status["answer"].startswith("🙂"))
        self.assertTrue(changes["changes_truncated"])
        self.assertTrue(changes["diff"].startswith("界"))
        self.assertTrue(changes["files"])
        self.assertEqual(self.store.get(OWNER, key)["answer"], job["answer"])

    async def test_recovery_finishes_when_items_unavailable(self):
        key = await self.start()
        await self.finish()
        job = self.store.get(OWNER, key)
        self.store.save(job, status="outcome_unknown", answer="Conservado")
        rpc = AsyncMock(side_effect=[{"data": [{"id": "t1", "status": "completed"}]},
                                    Refused("codex_rpc_thread_items_list_failed")])
        with patch.object(self.fake, "rpc", rpc):
            await asyncio.wait_for(self.store.recover(job), 1)
        result = await self.call("status", dict(task_id=key))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["answer"], "Conservado")
        self.assertEqual(result["reason"], "recovery_items_unavailable")
        self.assertFalse(self.store.active())

    async def test_recovery_never_replays(self):
        key = await self.start()
        await self.finish()
        self.store.save(self.store.get(OWNER, key), status="running")
        self.store.restart()
        await asyncio.wait_for(asyncio.gather(*self.store.work), 1)
        self.assertEqual(self.store.get(OWNER, key)["answer"], "Recuperado")
        self.assertEqual(len([k for k, v in self.fake.calls if k == "turn/start"]), 1)

    async def test_automatic_reroute_to_astra_above_high_requests_interrupt(self):
        key = await self.start(dict(START, effort="ultra"))
        self.fake.messages.put_nowait(dict(method="model/rerouted", params=dict(
            threadId=CHAT, turnId="t1", toModel=ASTRA)))
        await asyncio.wait_for(asyncio.gather(*self.store.work), 1)
        job = self.store.get(OWNER, key)
        self.assertEqual(job["reason"], "astra_reroute_blocked")
        self.assertEqual(job["status"], "cancelled")

    async def test_only_report_file_changes_inside_project(self):
        key = await self.start()
        self.fake.event(dict(method="item/completed", params=dict(threadId=CHAT, turnId="t1",
            item=dict(type="fileChange", changes=[dict(path="ok.py"), dict(path="../private"), dict(path="/etc/config")]))))
        await self.finish()
        self.assertEqual((await self.call("changes", dict(task_id=key)))["files"], ["ok.py"])

    async def test_host_admin_requires_fresh_confirmation_and_preserves_mode(self):
        args = dict(START, mode="host_admin")
        self.assertEqual((await self.call("start", dict(args, chat_id=CHAT)))["mode"], "host_admin")
        plan = await self.call("start", args)
        self.assertIn("sudo", plan["warning"])
        self.assertFalse(self.fake.calls)
        with self.assertRaisesRegex(Refused, "invalid_confirmation"):
            await self.call("start", dict(START, confirmation_id=plan["task_id"]))
        key = await self.start(args)
        self.assertEqual(dict(self.fake.calls)["turn/start"]["permissions"], ":danger-full-access")
        await self.finish()
        follow = dict(task_id=key, prompt="comprueba")
        with self.assertRaisesRegex(Refused, "mode_mismatch"):
            await self.call("continue", dict(follow, host_admin=False))
        with self.assertRaisesRegex(Refused, "mode_mismatch"):
            await self.call("continue", follow)
        self.assertIn("warning", await self.call("continue", dict(follow, host_admin=True)))

    async def test_no_elevation_on_continue(self):
        key = await self.start()
        await self.finish()
        with self.assertRaisesRegex(Refused, "mode_mismatch"):
            await self.call("continue", dict(task_id=key, prompt="prueba", host_admin=True))

    async def test_profile_fails_closed(self):
        c = client.Client(None)
        c.chat_account = AsyncMock(return_value=(("fixture-user",), True))
        c.rpc = AsyncMock(return_value=dict(thread={"id": CHAT}, approvalPolicy="never",
                                            sandbox={"type": "dangerFullAccess"}))
        with patch.object(client, "BINARY", self.root):
            with self.assertRaisesRegex(Refused, "unsafe_session"):
                await c.prepare(dict(project="demo", mode="read_only", model=SOL, kind="new"))
        self.assertEqual(c.rpc.await_count, 1)

    async def test_disabled_switch_and_size(self):
        with patch.object(tools, "SWITCH", self.root / "missing"):
            self.assertEqual((await tools.forward(OWNER, 1, "list", {}))["status"], "delegation_disabled")
        with self.assertRaises(ValueError):
            tools.encode({"text": "a"*16384})

    async def test_title_search_returns_actual_project_not_an_alias(self):
        (self.root / "documentation").mkdir()
        row = self.row(cwd=self.root / "documentation", name="Mejora integral del fork Demo")
        c = self.chat_client()
        c.rpc = AsyncMock(return_value={"data": [row]})
        with patch.object(self.fake, "chat_page", c.chat_page, create=True):
            args = {"search": "Mejora integral del fork de Demo"}
            exact = await self.call("chat_list", dict(args, project="demo"))
            self.assertEqual(exact["chats"], [])
            self.assertEqual(exact["hint"], "search_without_project")
            global_result = await self.call("chat_list", args)
            self.assertEqual(global_result["chats"][0]["match"], "words")
            self.assertEqual(global_result["chats"][0]["project"], "documentation")
            self.assertTrue(c.rpc.await_args.kwargs["currentAccountOnly"])
            self.assertEqual(len(c.rpc.await_args.kwargs["cwd"]), 2)
        with self.assertRaises(ValueError):
            tools.validated("chat_list", {})
        self.assertIsNone(client.title_match("Mejora integral", "integral mejora"))

    async def test_cursor_is_bound_to_filters_account_action_and_owner(self):
        with patch.object(self.fake, "chat_page", AsyncMock(return_value=([], "opaque")), create=True):
            args = {"project": "demo", "limit": 1}
            page = await self.call("chat_list", args)
            args["cursor"] = page["next_cursor"]
            await self.call("chat_list", args)
            self.assertEqual(self.fake.chat_page.await_args.kwargs["cursor"], "opaque")
            for change in ({"search": "Demo"}, {"archived": True}, {"cursor": "other"}, {"limit": 2}):
                with self.assertRaisesRegex(Refused, "invalid_cursor"):
                    await self.call("chat_list", dict(args, **change))
            with self.assertRaisesRegex(Refused, "invalid_cursor"):
                await self.call("chat_list", args, "b"*64)
            self.fake.account_binding = "second"
            with self.assertRaisesRegex(Refused, "invalid_cursor"):
                await self.call("chat_list", args)

    async def test_live_sessions_intersect_project_and_loaded_ids(self):
        c = self.chat_client()
        c.rpc = AsyncMock(side_effect=[{"data": [CHAT]}, {"data": [
            self.row(status={"type": "active", "activeFlags": ["waitingOnUserInput", "secret"]}),
            self.row(OTHER), self.row(cwd=self.root / "elsewhere")]}])
        page = await c.sessions(["demo"], 5, None, False)
        self.assertEqual((page["loaded_sessions"], page["active_sessions"]), (1, 1))
        self.assertEqual(page["chats"][0]["waiting"], ["waitingOnUserInput"])
        self.assertEqual(c.rpc.await_args.kwargs["includedThreadIds"], [CHAT])
        self.assertTrue(c.rpc.await_args.kwargs["currentAccountOnly"])

    async def test_turn_paging_omits_content_and_assistant_metadata(self):
        c = self.chat_client()
        c.rpc = AsyncMock(side_effect=[{"data": [self.row()]}, {"data": [
            {"id": "turn_1", "status": "completed", "items": ["hidden"], "metadata": "hidden",
             "startedAt": 10, "durationMs": 90}], "nextCursor": "next"}])
        page = await c.turns("demo", CHAT, order="asc")
        self.assertNotIn("hidden", str(page))
        self.assertEqual(page["turns"][0]["turn_id"], "turn_1")
        self.assertEqual(c.rpc.await_args.kwargs["itemsView"], "notLoaded")
        self.assertEqual(c.rpc.await_args.kwargs["sortDirection"], "asc")

    async def test_item_history_selects_turn_and_rejects_mismatch(self):
        c = self.chat_client()
        c.chat_page = AsyncMock(return_value=([{"chat_id": CHAT}], None))
        c.rpc = AsyncMock(return_value={"data": [dict(turnId="other", item={"type": "agentMessage", "text": "x"})]})
        with self.assertRaisesRegex(Refused, "chat_turn_mismatch"):
            await c.history("demo", CHAT, turn_id="one")
        self.assertTrue(c.rpc.await_args.kwargs["deferImages"])
        self.assertTrue(c.rpc.await_args.kwargs["deferOutput"]["commandExecution"])

    async def test_legacy_history_reads_one_turn_without_resuming(self):
        c = self.chat_client()
        c.rpc = AsyncMock(side_effect=[{"data": [self.row(historyMode="legacy")]}, {"data": [
            {"id": "legacy", "items": [{"type": "reasoning", "text": "hidden"},
                                       {"type": "agentMessage", "text": "visible"}]}]}])
        page = await c.history("demo", CHAT, order="asc")
        self.assertEqual(page["order"], "oldest_first")
        self.assertEqual(page["messages"][0]["text"], "visible")
        self.assertNotIn("hidden", str(page))
        self.assertEqual(c.rpc.await_args.args[0], "thread/turns/list")
        self.assertEqual(c.rpc.await_args.kwargs["limit"], 1)

    async def test_history_detects_shift_during_fragment(self):
        c = self.chat_client()
        c.chat_page = AsyncMock(return_value=([{"chat_id": CHAT}], None))
        row = {"type": "agentMessage", "text": "x" * 7000, "id": "one"}
        c.rpc = AsyncMock(side_effect=[{"data": [row]}, {"data": [dict(row, id="two"), row]}])
        page = await c.history("demo", CHAT)
        with self.assertRaisesRegex(Refused, "chat_page_changed"):
            await c.history("demo", CHAT, cursor=page["next_cursor"])

    async def test_nonscoped_sources_and_nested_repositories_excluded(self):
        nested = self.root / "demo" / "other"
        (nested / ".git").mkdir(parents=True)
        c = self.chat_client()
        c.rpc = AsyncMock(return_value={"data": [
            self.row(cwd=nested), self.row(attachedToThreadId=OTHER), self.row(parentThreadId=OTHER),
            self.row(source={"subagent": "other"}), self.row(source="unknown")]})
        self.assertEqual(await c.chats(["demo"], 10), [])
        self.assertNotIn(str(nested), c.rpc.await_args.kwargs["cwd"])

    async def test_new_job_status_and_confirmations_do_not_cross_accounts(self):
        args = dict(START, title="Demo")
        plan = await self.call("start", args)
        self.fake.account_binding = "second"
        with self.assertRaisesRegex(Refused, "target_changed"):
            await self.call("start", dict(args, confirmation_id=plan["task_id"]))
        for action in ("status", "changes", "cancel"):
            with self.assertRaisesRegex(Refused, "chat_account_changed"):
                await self.call(action, dict(task_id=plan["task_id"]))
        self.assertEqual((await self.call("list", {}))["tasks"], [])
        self.assertFalse(self.fake.calls)

    async def test_stable_task_paging_and_filter(self):
        ids = {(await self.call("start", START))["task_id"] for _ in range(7)}
        await self.call("cancel", dict(task_id=ids.pop()))
        args = dict(state="awaiting_confirmation", project="demo", limit=2)
        seen = []
        while True:
            page = await self.call("list", args)
            seen.extend(row["task_id"] for row in page["tasks"])
            if not page["next_cursor"]:
                break
            args.update(cursor=page["next_cursor"])
        self.assertEqual(len(seen), len(ids))
        self.assertEqual(set(seen), ids)

    async def test_account_switch_after_completed_request_cannot_read_replay(self):
        key = await self.start()
        await self.finish()
        self.fake.account_binding = "second"
        with self.assertRaisesRegex(Refused, "chat_account_changed"):
            await self.call("start", dict(START, confirmation_id=key))

    async def test_rename_confirmation_bound_to_title_and_current_chat(self):
        args = dict(project="demo", chat_id=CHAT, title="New title")
        plan = await self.call("chat_rename", args)
        self.assertEqual(plan["status"], "awaiting_confirmation")
        self.assertFalse(self.fake.calls)
        confirmed = dict(args, confirmation_id=plan["confirmation_id"])
        with self.assertRaisesRegex(Refused, "invalid_confirmation"):
            await self.call("chat_rename", dict(confirmed, title="Other"))
        self.fake.updated += 1
        with self.assertRaisesRegex(Refused, "target_changed"):
            await self.call("chat_rename", confirmed)
        self.fake.updated -= 1
        for _ in range(2):
            result = await self.call("chat_rename", confirmed)
            self.assertEqual(result["status"], "completed")
        self.assertEqual(self.fake.calls, [("thread/name/set", {"threadId": CHAT, "name": "New title"})])

    async def test_rename_policy_and_active_thread(self):
        args = dict(project="demo", chat_id=CHAT, title="Demo")
        for flag in ("allow_chat_history", "allow_workspace_write"):
            cfg = replace(jobs.SETTINGS.codex, **{flag: False})
            with patch.object(jobs, "SETTINGS", replace(jobs.SETTINGS, codex=cfg)), self.assertRaises(Refused):
                await self.call("chat_rename", args)
        with patch.object(self.fake, "chats", AsyncMock(return_value=[dict(state="active")])):
            with self.assertRaisesRegex(Refused, "chat_busy"):
                await self.call("chat_rename", args)
        with self.assertRaisesRegex(Refused, "sensitive_title"):
            await self.call("chat_rename", dict(args, title="password=private"))
        self.assertFalse(self.fake.calls)

    async def test_detailed_quota_and_models_do_not_export_account_data(self):
        c = self.chat_client()
        c.rpc = AsyncMock(side_effect=[
            dict(ordinaryUsageAllowed=False, accountId="hidden", rateLimits={"credits": "hidden"},
                 rateLimitsByLimitId={"codex": {"primary": {"usedPercent": 82, "extra": "hidden"}}}),
            dict(summary={"lifetimeTokens": 17}, dailyUsageBuckets=["hidden"]),
            dict(data=[dict(model="hidden", hidden=True), dict(model=ASTRA, defaultReasoningEffort="high",
                      supportedReasoningEfforts=[dict(reasoningEffort="high"), dict(reasoningEffort="max")])])])
        result = await c.quota(detailed=True)
        self.assertIs(result["usage_allowed"], False)
        self.assertEqual(result["limits"]["codex"]["primary"]["usedPercent"], 82)
        self.assertNotIn("hidden", str(result))
        self.assertEqual(await c.models(), {ASTRA: ["high", "max"]})
        self.assertEqual(c.model_details[ASTRA]["explicit_override"], ["max"])

    async def test_model_cursor_loop_is_rejected(self):
        c = self.chat_client()
        c.rpc = AsyncMock(return_value={"data": [], "nextCursor": "again"})
        with self.assertRaisesRegex(Refused, "model_cursor_invalid"):
            await c.models()

    async def test_worktree_selection_bound_before_confirmation(self):
        home = self.root.parent
        record = self.root / "demo/.git/worktrees/one"
        record.mkdir(parents=True)
        linked = home / ".codex/worktrees/abc/demo"
        linked.mkdir(parents=True)
        (record / "commondir").write_text("../..")
        (record / "gitdir").write_text(str(linked / ".git"))
        (linked / ".git").write_text(f"gitdir: {record}")
        with patch.object(client, "HOME", home):
            page = await self.call("worktrees", {"project": "demo"})
            args = dict(START, worktree_id=page["worktrees"][0]["worktree_id"])
            plan = await self.call("start", args)
            self.assertEqual(plan["project_path"], str(linked))
            (linked / ".git").unlink()
            with self.assertRaisesRegex(Refused, "worktree_unavailable"):
                await self.call("start", dict(args, confirmation_id=plan["task_id"]))
        self.assertFalse(self.fake.calls)

    async def test_recovery_identifies_message_never_guesses_latest_turn(self):
        c = self.chat_client()
        identity = await c.bind_account()
        c.chats = AsyncMock(return_value=[dict(chat_id=CHAT)])
        job = dict(account=client.account_key(identity), task_id="exact", project="demo", chat_id=CHAT)
        c.rpc = AsyncMock(return_value={"data": [
            dict(turnId="wrong", item={"type": "userMessage", "clientId": "other"}),
            dict(turnId="correct", item={"type": "userMessage", "clientId": "exact"})]})
        self.assertEqual(await c.dispatched_turn(job), "correct")
        self.assertIsNone(await c.dispatched_turn(dict(job, task_id="missing")))

    async def test_fork_point_stays_on_selected_completed_turn(self):
        c = self.chat_client()
        c.rpc = AsyncMock(return_value={"data": [dict(id="one", status="completed"),
                                                 dict(id="two", status="inProgress")]})
        self.assertEqual(await c.fork_point(CHAT, "one"), "one")
        with self.assertRaisesRegex(Refused, "chat_busy"):
            await c.fork_point(CHAT, "two")
        with self.assertRaisesRegex(Refused, "fork_point_unavailable"):
            await c.fork_point(CHAT, "three")

    async def test_telemetry_rejects_unverified_links_and_filters(self):
        from debian_manager.integrations.codex import projects
        project = self.root / "demo"
        (project / ".git").write_text("gitdir: /not-authorized")
        self.assertEqual(projects.collect_projects()["projects"], [])
        (project / ".git").unlink()
        (project / ".git").mkdir()
        with patch.object(projects, "command", return_value=(0, "filter.demo.clean")) as run:
            entry = projects.collect_projects()["projects"][0]
        self.assertEqual(entry["status"], "configuration_requires_review")
        self.assertEqual(run.call_count, 1)

    async def test_event_overflow_during_start_keeps_guard_and_recovers_by_message(self):
        socket = AsyncMock()
        socket.recv.return_value = json.dumps({"method": "item/started", "params": {}})
        buffered = client.Client(socket)
        started = asyncio.Event()
        resume = asyncio.Event()
        original = self.fake.rpc

        async def rpc(method, **args):
            if method == "turn/start":
                return await buffered.rpc(method, **args)
            return await original(method, **args)

        async def find_turn(job):
            started.set()
            await resume.wait()
            self.assertEqual(job["task_id"], key)
            return "t1"

        with (patch.object(self.fake, "rpc", rpc),
              patch.object(self.fake, "dispatched_turn", find_turn, create=True)):
            key = (await self.call("start", START))["task_id"]
            await self.call("start", dict(START, confirmation_id=key))
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual(self.store.active()[0]["status"], "outcome_unknown")
            self.assertEqual(self.store.active()[0]["reason"], "codex_event_overflow")
            other = await self.call("start", START)
            with self.assertRaisesRegex(Refused, "codex_busy"):
                await self.call("start", dict(START, confirmation_id=other["task_id"]))
            resume.set()
            await asyncio.wait_for(asyncio.gather(*self.store.work), 2)
        self.assertEqual(self.store.get(OWNER, key)["status"], "completed")
        self.assertEqual(socket.send.await_count, 1)

    async def test_explicit_rpc_rejection_is_definitive(self):
        socket = AsyncMock()
        socket.recv.return_value = json.dumps({"id": 1, "error": {"code": -32602, "message": "private"}})
        with patch.object(self.fake, "rpc", client.Client(socket).rpc):
            key = (await self.call("start", START))["task_id"]
            await self.call("start", dict(START, confirmation_id=key))
            await asyncio.wait_for(asyncio.gather(*self.store.work), 2)
        job = self.store.get(OWNER, key)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["reason"], "codex_rpc_turn_start_failed")
        self.assertNotIn("private", str(job))
        self.assertFalse(self.store.active())
