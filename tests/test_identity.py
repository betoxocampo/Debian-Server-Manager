import asyncio
import json
from contextlib import nullcontext
import os
import tempfile
import time
from dataclasses import replace
from datetime import UTC, datetime
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from debian_manager.admin import console as admin
from debian_manager.config.settings import Settings, Codex
from debian_manager.admin.broker import Broker
from debian_manager.admin.jobs import JobStore
from debian_manager.admin.policy import MESSAGE_LIMIT, SCOPES
from debian_manager.security.oauth import READ_SCOPE, OAuthConfig, OwnerTokenVerifier
from debian_manager.server import create_server, unix_http_app


CONFIG = OAuthConfig(
    issuer="https://fixture.us.auth0.com/",
    resource="https://api.openai.com/v1/mcp/tunnel_fixture123",
    owner_subject="auth0|fixture-owner",
    registration="cimd",
    cimd_url="https://chatgpt.com/oauth/client.json",
    auth0_client_id="tpc_fixture-client",
)
REQUEST_HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
PING = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "server_info"}}


class IdentityTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public = jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key(), as_dict=True)
        cls.public.update(kid="fixture", alg="RS256", use="sig")

    def setUp(self):
        self.fetches = []

        def jwks(request):
            self.fetches.append(str(request.url))
            return httpx2.Response(200, json={"keys": [self.public]})

        self.verifier = OwnerTokenVerifier(CONFIG, transport=httpx2.MockTransport(jwks))

    def token(self, *, key=None, kid="fixture", typ="at+jwt", **overrides):
        now = int(time.time())
        claims = {
            "iss": CONFIG.issuer, "aud": CONFIG.resource, "sub": CONFIG.owner_subject,
            "client_id": CONFIG.auth0_client_id, "scope": READ_SCOPE, "iat": now - 10, "exp": now + 60,
        }
        claims.update(overrides)
        return jwt.encode(claims, key or self.key, algorithm="RS256", headers={"kid": kid, "typ": typ})

    async def test_rejects_forged_wrong_identity_and_expired_tokens(self):
        for bad in (
            self.token(sub="auth0|different"),
            self.token(aud="https://other.example.com/mcp"),
            self.token(iss="https://other.us.auth0.com/"),
            self.token(client_id="unregistered-client"),
            self.token(exp=1),
            self.token(key=self.other_key),
            self.token(typ="JWT"),
            self.token(scope=[READ_SCOPE]),
            self.token(kid="missing"),
            "x" * 8193,
        ):
            self.assertIsNone(await self.verifier.verify_token(bad))
        for client in (CONFIG.auth0_client_id, CONFIG.cimd_url):
            session = await self.verifier.verify_token(self.token(client_id=client))
            self.assertEqual(session.subject, CONFIG.owner_subject)
            self.assertEqual(session.resource, CONFIG.resource)
            self.assertEqual(session.scopes, [READ_SCOPE])
        self.assertEqual(self.fetches, [CONFIG.issuer + ".well-known/jwks.json"])

    async def test_http_metadata_and_owner_gate(self):
        with patch("debian_manager.server.OwnerTokenVerifier", return_value=self.verifier):
            app = unix_http_app(create_server("oauth", CONFIG), CONFIG)
        transport = httpx2.ASGITransport(app=app)
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=transport, base_url="http://localhost", headers=REQUEST_HEADERS,
        ) as client:
            canonical = "/.well-known/oauth-protected-resource/v1/mcp/tunnel_fixture123"
            for path in (canonical, "/.well-known/oauth-protected-resource/mcp"):
                metadata = (await client.get(path)).json()
                self.assertEqual(metadata["resource"], CONFIG.resource)
                self.assertEqual(metadata["authorization_servers"], [CONFIG.issuer])
                self.assertEqual(metadata["scopes_supported"], [READ_SCOPE])
            for body in (TOOLS, PING):
                anonymous = await client.post("/mcp", json=body)
                self.assertEqual(anonymous.status_code, 401)
                self.assertIn(canonical, anonymous.headers["WWW-Authenticate"])
                self.assertEqual((await client.post("/mcp", json=body, headers={
                    "Authorization": f"Bearer {self.token(sub='auth0|different')}",
                })).status_code, 401)
                self.assertEqual((await client.post("/mcp", json=body, headers={
                    "Authorization": f"Bearer {self.token(scope='openid')}",
                })).status_code, 403)
            bearer = {"Authorization": f"Bearer {self.token()}"}
            catalog = await client.post("/mcp", json=TOOLS, headers=bearer)
            self.assertEqual(catalog.status_code, 200, catalog.text)
            tools = catalog.json()["result"]["tools"]
            self.assertEqual(len(tools), 29)
            self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
            self.assertTrue(all(t["_meta"]["securitySchemes"][0]["scopes"] == [READ_SCOPE] for t in tools))
            result = await client.post("/mcp", json=PING, headers=bearer)
            payload = result.json()["result"]["structuredContent"]
            self.assertEqual(payload["identity"], "owner_oauth")
            self.assertEqual(payload["remote_administration"], "disabled")
            self.assertEqual(payload["oauth_registration"], "cimd")
            self.assertEqual(payload["oauth_scopes"], [READ_SCOPE])

    async def test_expiration_challenges_for_canonical_metadata_and_accepts_replacement(self):
        with patch("debian_manager.server.OwnerTokenVerifier", return_value=self.verifier):
            app = unix_http_app(create_server("oauth", CONFIG), CONFIG)
        transport = httpx2.ASGITransport(app=app)
        start = int(time.time())
        expires = start + 60
        replacement_expires = start + 120
        initial = {"Authorization": f"Bearer {self.token(exp=expires)}"}
        replacement = {"Authorization": f"Bearer {self.token(iat=expires, exp=replacement_expires)}"}
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=transport, base_url="http://localhost", headers=REQUEST_HEADERS,
        ) as client:
            self.assertEqual((await client.post("/mcp", json=PING, headers=initial)).status_code, 200)
            with patch("jwt.api_jwt.datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime.fromtimestamp(expires, UTC)
                expired = await client.post("/mcp", json=PING, headers=initial)
                self.assertEqual(expired.status_code, 401)
                challenge = expired.headers["WWW-Authenticate"]
                self.assertTrue(challenge.startswith("Bearer "))
                self.assertIn('error="invalid_token"', challenge)
                self.assertIn(
                    'resource_metadata="https://api.openai.com/.well-known/oauth-protected-resource'
                    '/v1/mcp/tunnel_fixture123"',
                    challenge,
                )
                with self.assertLogs("debian_manager", level="INFO") as journal:
                    fresh = await client.post("/mcp", json=PING, headers=replacement)
                self.assertEqual(fresh.status_code, 200)
                self.assertIn(f"access_expires_at={replacement_expires}", journal.output[0])
                self.assertNotIn(replacement["Authorization"].removeprefix("Bearer "), journal.output[0])

    async def test_administration_end_to_end_through_real_unix_peer_gate(self):
        import debian_manager.admin.broker as broker_module

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "broker.sock")
            store = JobStore(Path(folder) / "jobs.sqlite3")
            store.initialize()
            broker = Broker(self.verifier, store, os.getuid())
            listener = await asyncio.start_unix_server(broker.connection, path=path, limit=MESSAGE_LIMIT)
            with (
                patch("debian_manager.server.OwnerTokenVerifier", return_value=self.verifier),
                patch("debian_manager.mcp.administration.BROKER_SOCKET", path),
                patch.object(broker_module, "SETTINGS", Settings(codex=Codex(allow_host_admin=True))),
                patch.object(broker_module, "remote_admin_enabled", return_value=True) as enabled,
                patch.object(broker_module, "admin_lock", side_effect=nullcontext),
                patch.object(broker_module, "audit_remote"),
                patch.object(admin, "audit_remote"),
                patch.object(admin, "_paper_state", return_value="inactive"),
                patch.object(admin.system, "command", side_effect=lambda argv, **kw:
                             (3, "") if "is-active" in argv else (0, "")),
                patch.object(admin.debian, "maintenance_workers", return_value={"unknown_workers": [], "active_workers": []}),
                patch.object(admin, "_check_upgrade"),
                patch.object(admin.minecraft, "access", return_value={"status": "ok", "whitelisted": True, "banned": False}),
                patch.object(admin, "execute_remote", return_value={"status": "saved"}) as execute,
            ):
                app = unix_http_app(create_server("oauth", CONFIG, admin_enabled=True), CONFIG, admin_enabled=True)
                transport = httpx2.ASGITransport(app=app)
                async with listener, app.router.lifespan_context(app), httpx2.AsyncClient(
                    transport=transport, base_url="http://localhost", headers=REQUEST_HEADERS,
                ) as http:
                    async def call(name, args, token):
                        return await http.post("/mcp", headers={"Authorization": f"Bearer {token}"}, json={
                            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                            "params": {"name": name, "arguments": args},
                        })

                    async def direct(message):
                        reader, writer = await asyncio.open_unix_connection(path)
                        try:
                            writer.write(json.dumps(message).encode() + b"\n")
                            await writer.drain()
                            return json.loads(await reader.readline())
                        finally:
                            writer.close()
                            await writer.wait_closed()

                    base = self.token()
                    metadata = (await http.get("/.well-known/oauth-protected-resource/mcp")).json()
                    self.assertEqual(set(metadata["scopes_supported"]), {READ_SCOPE, *SCOPES.values()})
                    public = await http.post("/mcp", json=TOOLS)
                    self.assertEqual(public.status_code, 401)
                    catalog = await http.post("/mcp", json=TOOLS, headers={"Authorization": f"Bearer {base}"})
                    listed = {t["name"]: t for t in catalog.json()["result"]["tools"]}
                    self.assertEqual(len(listed), 61)
                    for name in ("codex_models", "codex_sessions", "codex_worktrees", "codex_quota", "codex_chat_turns",
                                 "codex_chat_rename", "codex_chat_list", "codex_chat_read", "codex_project_create",
                                 "codex_capabilities", "codex_task_start", "codex_task_continue",
                                 "codex_task_cancel", "codex_task_list", "codex_task_status", "codex_task_changes"):
                        self.assertEqual(listed[name]["_meta"]["securitySchemes"][0]["scopes"],
                                         [READ_SCOPE, "admin:codex"])
                    with patch.object(broker_module.codex_tools, "forward",
                                      return_value={"status": "ok"}) as worker:
                        args = {"project": "demo", "prompt": "Analiza el proyecto"}
                        denied = await call("codex_task_start", args, base)
                        self.assertTrue(denied.json()["result"]["isError"])
                        self.assertEqual((await direct(dict(op="codex_task", action="start", token=base,
                                                           arguments=args)))["status"], "insufficient_scope")
                        worker.assert_not_awaited()
                        granted = self.token(scope="read:server admin:codex")
                        for action, params in (("start", dict(args, mode="host_admin")),
                                               ("continue", dict(task_id="a"*24, prompt="x")),
                                               ("continue", dict(task_id="a"*24, prompt="x", host_admin=True))):
                            request = dict(op="codex_task", action=action, token=granted, arguments=params)
                            self.assertEqual((await direct(request))["status"], "insufficient_scope")
                            self.assertTrue(listed["codex_task_"+action]["annotations"]["destructiveHint"])
                        worker.assert_not_awaited()
                        full = self.token(scope=" ".join([READ_SCOPE, *SCOPES.values()]))
                        reply = await call("codex_task_start", dict(args, mode="host_admin"), full)
                        self.assertEqual(reply.json()["result"]["structuredContent"]["status"], "ok")
                        for mode in (None, "read_only", "workspace_write"):
                            await call("codex_task_start", args if mode is None else dict(args, mode=mode), full)
                            self.assertEqual(worker.await_args.args[-1]["mode"], mode or "read_only")
                        await call("codex_task_continue", dict(task_id="a"*24, prompt="x"), full)
                        self.assertIs(worker.await_args.args[-1]["host_admin"], False)
                        for name, params in (("capabilities", {}), ("task_start", args), ("task_list", {}),
                                             ("project_create", {"project": "Nuevo"}),
                                             ("chat_list", {"project": "demo"}),
                                             ("chat_read", {"project": "demo", "chat_id": "12345678-1234-1234-1234-123456789012"}),
                                             ("task_continue", {"task_id": "a"*24, "prompt": "Revisa otra vez", "host_admin": False})):
                            reply = await call("codex_" + name, params, granted)
                            self.assertEqual(reply.json()["result"]["structuredContent"]["status"], "ok")
                            self.assertNotIn(granted, str(worker.await_args))
                            action, fields = worker.await_args.args[-2:]
                            self.assertEqual(action, name.removeprefix("task_"))
                            self.assertEqual(fields, broker_module.codex_tools.validated(action, params))
                    self.assertTrue(listed["admin_request_status"]["annotations"]["readOnlyHint"])
                    minecraft_actions = listed["minecraft_admin_critical"]["inputSchema"]["properties"]["action"]["enum"]
                    self.assertIn("restore", minecraft_actions)
                    cases = [
                        ("debian", {"action": "poweroff"}),
                        ("debian", {"action": "reboot"}),
                        ("debian", {"action": "suspend", "duration_minutes": 20}),
                        ("debian", {"action": "apt_upgrade", "packages": ["bash"]}),
                        ("minecraft", {"action": "stop"}),
                        ("minecraft", {"action": "restart"}),
                        ("minecraft", {"action": "backup"}),
                        ("minecraft", {"action": "restore", "name": "minecraft-20261126T120000Z-12345678.tar.gz"}),
                        ("noip", {"action": "restart"}),
                        ("noip", {"action": "stop"}),
                        ("tailscale", {"action": "stop"}),
                        ("tailscale", {"action": "restart"}),
                        ("codex", {"action": "restart"}),
                        ("codex", {"action": "stop"}),
                    ]
                    for service, args in cases:
                        tool = f"{service}_admin_critical"
                        routine = f"{service}_admin"
                        scope = SCOPES[service]
                        self.assertFalse(listed[tool]["annotations"]["readOnlyHint"])
                        self.assertTrue(listed[tool]["annotations"]["destructiveHint"])
                        self.assertFalse(listed[routine]["annotations"]["readOnlyHint"])
                        self.assertFalse(listed[routine]["annotations"]["destructiveHint"])
                        self.assertEqual(listed[tool]["_meta"]["securitySchemes"][0]["scopes"], [READ_SCOPE, scope])
                        denied = (await call(tool, args, base)).json()["result"]
                        self.assertTrue(denied["isError"])
                        self.assertEqual(denied["structuredContent"]["required_scopes"], [READ_SCOPE, scope])
                        header, = denied["_meta"]["mcp/www_authenticate"]
                        self.assertIn(f'scope="{READ_SCOPE} {scope}"', header)

                        scoped = self.token(scope=f"{READ_SCOPE} {scope}")
                        calls_before = execute.call_count
                        wrong_tool = (await call(routine, args, scoped)).json()["result"]
                        self.assertTrue(wrong_tool["isError"])
                        self.assertEqual(execute.call_count, calls_before)
                        plan = (await call(tool, args, scoped)).json()["result"]["structuredContent"]
                        self.assertEqual(execute.call_count, calls_before)
                        self.assertTrue(plan["impact"])
                        confirmed = dict(args, confirmation_id=plan["request_id"])
                        if (service, args["action"]) in {("minecraft", "restore"), ("debian", "apt_upgrade"),
                                                         ("debian", "poweroff"), ("tailscale", "stop")}:
                            denied = (await call(tool, confirmed, scoped)).json()["result"]["structuredContent"]
                            self.assertEqual(denied["status"], "awaiting_console")
                            self.assertEqual(execute.call_count, calls_before)
                            store.review(plan["request_id"], "approve")
                        else:
                            self.assertEqual(plan["status"], "awaiting_confirmation")
                        accepted = (await call(tool, confirmed, scoped)).json()["result"]["structuredContent"]
                        self.assertEqual(accepted["request_id"], plan["request_id"])
                        self.assertIn(accepted["status"], {"running", "completed"})
                        self.assertNotIn("approval_channel", accepted)
                        request_id = accepted["request_id"]
                        status_request = {"request_id": request_id}
                        denied_status = await call("admin_request_status", status_request, base)
                        self.assertEqual(denied_status.json()["result"]["structuredContent"]["status"], "not_found")
                        for _ in range(100):
                            view = (await call("admin_request_status", status_request, scoped)).json()["result"]
                            if view["structuredContent"]["status"] != "running":
                                break
                            await asyncio.sleep(0.01)
                        self.assertEqual(view["structuredContent"]["status"], "completed")
                        duplicate = (await call(tool, args, scoped)).json()["result"]["structuredContent"]
                        self.assertEqual(duplicate["request_id"], request_id)
                        self.assertEqual(execute.call_count, calls_before + 1)
                    execute.reset_mock()

                    for name, args in (("admin_recent_requests", {"service": "minecraft"}),
                                       ("minecraft_access", {"player": "Example"})):
                        self.assertTrue(listed[name]["annotations"]["readOnlyHint"])
                        self.assertTrue((await call(name, args, base)).json()["result"]["isError"])
                        token = self.token(scope=f"{READ_SCOPE} admin:minecraft")
                        received = (await call(name, args, token)).json()["result"]["structuredContent"]
                        self.assertEqual(received["status"], "ok")
                        if name == "admin_recent_requests":
                            self.assertEqual(len(received["requests"]), 4)
                            self.assertNotIn("arguments", received["requests"][0])
                            self.assertNotIn("result", received["requests"][0])
                    self.assertEqual((await direct({"op": "recent", "service": "debian", "token": token}))["status"],
                                     "insufficient_scope")
                    self.assertEqual((await direct({"op": "minecraft_access", "player": "@a", "token": token}))["status"],
                                     "invalid_player")
                    title_args = {
                        "text": "¡Bienvenidos! 👋", "color": "#abcdef", "players": ["Example"],
                        "subtitle": "Evento", "bold": True,
                    }
                    denied_title = (await call("minecraft_title", title_args, base)).json()["result"]
                    self.assertTrue(denied_title["isError"])
                    self.assertEqual(
                        denied_title["structuredContent"]["required_scopes"], [READ_SCOPE, "admin:minecraft"],
                    )
                    scoped = self.token(scope=f"{READ_SCOPE} admin:minecraft")
                    title = (await call("minecraft_title", title_args, scoped)).json()["result"]["structuredContent"]
                    self.assertIn(title["status"], {"running", "completed"})
                    for _ in range(100):
                        title_status = (await call(
                            "admin_request_status", {"request_id": title["request_id"]}, scoped,
                        )).json()["result"]["structuredContent"]
                        if title_status["status"] != "running":
                            break
                        await asyncio.sleep(0.01)
                    self.assertEqual(title_status["status"], "completed")
                    self.assertEqual(execute.call_args.args[0].arguments["text"], title_args["text"])
                    self.assertEqual(execute.call_args.args[0].arguments["players"], ["Example"])
                    execute.reset_mock()

                    request = {"op": "submit", "service": "minecraft", "action": "save", "arguments": {}}
                    self.assertEqual((await direct({**request, "token": base}))["status"], "insufficient_scope")
                    other = self.token(sub="auth0|different", scope=f"{READ_SCOPE} admin:minecraft")
                    self.assertEqual((await direct({**request, "token": other}))["status"], "unauthorized")
                    admin_token = self.token(scope=f"{READ_SCOPE} admin:minecraft")
                    self.assertEqual((await direct({**request, "token": admin_token}))["status"], "completed")
                    self.assertEqual((await direct({**request, "token": admin_token}))["status"], "completed")
                    execute.assert_called_once()
                    verify = {
                        **request, "token": admin_token, "action": "verify_backup",
                        "arguments": {"name": "minecraft-20261126T120000Z-12345678.tar.gz"},
                    }
                    background = await direct(verify)
                    self.assertIn(background["status"], {"running", "completed"})
                    status_request = {
                        "op": "status", "token": admin_token, "request_id": background["request_id"],
                    }
                    for _ in range(100):
                        status_response = await direct(status_request)
                        if status_response["status"] != "running":
                            break
                        await asyncio.sleep(0.01)
                    self.assertEqual(status_response["status"], "completed")
                    self.assertEqual(execute.call_count, 2)
                    enabled.return_value = False
                    self.assertEqual((await direct({**request, "token": admin_token}))["status"], "administration_disabled")
                    enabled.return_value = True
                    broker.peer_uid = os.getuid() + 1
                    self.assertEqual((await direct({**request, "token": admin_token}))["status"], "unauthorized")

    async def test_manual_client_excludes_cimd_and_reports_granted_scopes(self):
        manual = replace(CONFIG, registration="manual", cimd_url=None)
        verifier = OwnerTokenVerifier(manual, transport=self.verifier._transport)
        owner = self.token(scope=f"{READ_SCOPE} admin:minecraft admin:noip unrelated:something")
        self.assertIsNotNone(await verifier.verify_token(owner))
        self.assertIsNone(await verifier.verify_token(self.token(client_id=CONFIG.cimd_url)))
        with patch("debian_manager.server.OwnerTokenVerifier", return_value=verifier):
            app = unix_http_app(create_server("oauth", manual, admin_enabled=True), manual, admin_enabled=True)
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://localhost", headers=REQUEST_HEADERS,
        ) as client:
            with self.assertLogs("debian_manager", level="INFO") as logs:
                response = await client.post("/mcp", json=PING, headers={"Authorization": f"Bearer {owner}"})
            info = response.json()["result"]["structuredContent"]
            self.assertEqual(info["identity"], "owner_oauth")
            self.assertEqual(info["oauth_registration"], "manual")
            self.assertEqual(info["oauth_scopes"], ["admin:minecraft", "admin:noip", READ_SCOPE])
            logged = " ".join(logs.output)
            self.assertIn("owner_oauth_verified registration=manual", logged)
            self.assertNotIn(owner, logged)
            self.assertNotIn(CONFIG.owner_subject, logged)

    def test_configuration_rejects_unsafe_permissions_and_origins(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "oauth.json"
            path.write_text(json.dumps(CONFIG.__dict__))
            path.chmod(0o640)
            self.assertEqual(OAuthConfig.load(path, trusted_owner=os.getuid()), CONFIG)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                OAuthConfig.load(path, trusted_owner=os.getuid())
        with self.assertRaises(ValueError):
            OAuthConfig(**(CONFIG.__dict__ | {"issuer": "https://unrelated.example.com/"}))
        with self.assertRaises(ValueError):
            create_server("oauth")


if __name__ == "__main__":
    unittest.main()
