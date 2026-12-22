import asyncio
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

import httpx2
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from debian_manager.security.oauth import OAuthConfig
from debian_manager.server import create_server

class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_tunnel_mode_reflects_runtime_catalog(self):
        config = OAuthConfig(
            issuer="https://fixture.us.auth0.com/",
            resource="https://api.openai.com/v1/mcp/tunnel_fixture123",
            owner_subject="auth0|fixture123",
            auth0_client_id="fixture12345",
        )
        for visibility, identity, admin_enabled, expected in (
            ("limited", None, False, "read_only"),
            ("private", None, False, "read_only"),
            ("oauth", config, False, "read_only"),
            ("oauth", config, True, "scoped_admin"),
        ):
            with self.subTest(visibility=visibility, admin_enabled=admin_enabled):
                runtime = create_server(visibility, identity, admin_enabled=admin_enabled)
                result = await runtime.call_tool("openai_tunnel_status", {})
                self.assertEqual(result.structured_content["mode"], expected)

    async def test_private_stdio_structured_catalog_and_validation(self):
        params = StdioServerParameters(command=sys.executable, args=["-m", "debian_manager.server", "--visibility", "private"])
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer, read_timeout_seconds=10) as cli:
            init = await cli.initialize()
            self.assertEqual(init.server_info.name, "debian-server-manager")
            catalog = {entry.name: entry for entry in (await cli.list_tools()).tools}
            self.assertEqual(len(catalog), 29)
            self.assertTrue((await cli.call_tool("minecraft_list_sounds", {"limit": 51})).is_error)
            audio = await cli.call_tool("minecraft_list_sounds", {"query": "cave", "limit": 1})
            self.assertIn(audio.structured_content["status"], ("ok", "unavailable"))
            info = await cli.call_tool("server_info")
            self.assertEqual(info.structured_content["tools"], sorted(catalog))
            self.assertTrue(all(entry.output_schema.get("type") == "object" for entry in catalog.values()))
            self.assertTrue(all(entry.annotations.read_only_hint for entry in catalog.values()))
            self.assertFalse(catalog["server_dashboard"].meta)
            self.assertIn("history", catalog["server_dashboard"].output_schema["properties"])
            result = await cli.call_tool("system_status")
            sample = result.structured_content
            self.assertFalse(result.is_error)
            self.assertIsInstance(sample["uptime_seconds"], float)
            expected = next(
                int(line.split()[1]) * 1024
                for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemTotal:")
            )
            self.assertEqual(sample["memory"]["total_bytes"], expected)
            self.assertTrue((await cli.call_tool("debian_service", {"service": "ssh;reboot"})).is_error)
            self.assertTrue((await cli.call_tool("system_processes", {"limit": 5000})).is_error)
            self.assertTrue((await cli.call_tool("minecraft_verify_backup", {"name": "../credential"})).is_error)
            self.assertTrue((await cli.call_tool("debian_restart")).is_error)
            dashboard = await cli.call_tool("server_dashboard")
            self.assertFalse(dashboard.is_error)
            self.assertIn("history", dashboard.structured_content)
            self.assertIn("diagnostics", dashboard.structured_content)
            self.assertEqual((await cli.list_resources()).resources, [])
            for name in ("system_disks", "system_processes", "system_network", "system_power",
                         "system_security", "system_storage_health", "minecraft_server", "codex_status",
                         "openai_tunnel_status"):
                # collect() allows 30 s for the security inventory on a real CI host.
                # Keep the normal session timeout for all other calls.
                response = await cli.call_tool(
                    name, read_timeout_seconds=35 if name == "system_security" else None,
                )
                self.assertFalse(response.is_error, name)
                self.assertIsInstance(response.structured_content, dict, name)
                if name == "system_security":
                    self.assertNotEqual(response.structured_content.get("error"), "collector_failed", name)
                    self.assertIsInstance(response.structured_content.get("sampled_at"), str, name)
                if name == "openai_tunnel_status":
                    self.assertEqual(response.structured_content["mode"], "read_only")

    async def test_limited_unix_http_disclosure_and_host(self):
        with tempfile.TemporaryDirectory() as directory:
            sock = Path(directory) / "mcp.sock"
            transport = httpx2.AsyncHTTPTransport(uds=str(sock))
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "debian_manager.server",
                "--socket", str(sock), "--visibility", "limited",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(10):
                    while not sock.exists():
                        if proc.returncode is not None:
                            self.fail("Unix MCP process exited before starting")
                        await asyncio.sleep(0.05)
                self.assertEqual(os.stat(directory).st_mode & 0o777, 0o700)
                from debian_manager import __version__
                from debian_manager.config.settings import Settings
                from debian_manager.lifecycle.host import Host
                layout = Mock(run=Path(directory))
                layout.active.return_value = {"version": __version__}
                with patch("debian_manager.config.settings.load", return_value=Settings()):
                    await asyncio.to_thread(Host(layout).health)
                async with httpx2.AsyncClient(transport=transport) as client:
                    async with streamable_http_client("http://localhost/mcp", http_client=client) as (reader, writer):
                        async with ClientSession(reader, writer, read_timeout_seconds=10) as cli:
                            await cli.initialize()
                            names = {entry.name for entry in (await cli.list_tools()).tools}
                            self.assertEqual(names, {"server_info", "openai_tunnel_status"})
                            public = await cli.call_tool("server_info")
                            self.assertEqual(public.structured_content["remote_administration"], "disabled")
                            self.assertTrue((await cli.call_tool("system_status")).is_error)
                            self.assertEqual((await cli.list_resources()).resources, [])
                    attack = await client.post("http://localhost/mcp", headers={"Host": "outside.invalid"}, json={})
                    self.assertEqual(attack.status_code, 421)
            finally:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=10)


if __name__ == "__main__":
    unittest.main()
