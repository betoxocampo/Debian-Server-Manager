import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp.server.mcpserver.tools.base import Tool

import mcp_docs as docs


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (patch.object(Tool, "run", side_effect=AssertionError),
              patch("socket.socket.connect", side_effect=AssertionError),
              patch("subprocess.Popen", side_effect=AssertionError)):
            cls.data = docs.catalog()
            cls.registry = asyncio.run(docs.registry())
        cls.entries = {t["name"]: t for t in cls.data["tools"]}

    def test_complete(self):
        self.assertEqual([t["name"] for t in self.data["tools"]], sorted(self.registry["admin"]))
        for mode, tools in self.registry.items():
            self.assertEqual(set(tools), {k for k, t in self.entries.items() if mode in t["profiles"]})
        for name, tool in self.registry["admin"].items():
            t = self.entries[name]
            schema = tool.input_schema
            self.assertEqual({p["name"] for p in t["parameters"]}, set(schema["properties"]))
            self.assertEqual({p["name"] for p in t["parameters"] if p["required"]},
                             set(schema.get("required", [])))
            self.assertEqual(t["oauth_scopes"], tool.meta["securitySchemes"][0]["scopes"])
            self.assertEqual(t["confirmation_id"], "confirmation_id" in schema["properties"])
            self.assertEqual(t["example"], dict.fromkeys(schema.get("required", []), "<sintético>"))

    def test_policy(self):
        for name in ("admin_cancel_request", "admin_recent_requests", "admin_request_status"):
            self.assertEqual(self.entries[name]["oauth_scopes"], [docs.READ_SCOPE])
            self.assertTrue(self.entries[name]["runtime_conditions"])
        self.assertEqual(self.entries["debian_admin_critical"]["console_approval"], ["apt_upgrade", "poweroff"])
        self.assertEqual(self.entries["codex_task_start"]["console_approval"], ["host_admin"])
        self.assertEqual(self.entries["minecraft_access"]["inferred_mode"], "lectura")
        self.assertIn("admin:minecraft", self.entries["minecraft_access"]["oauth_scopes"])

    def test_public_output_and_invalid_metadata(self):
        for content in (json.dumps(self.data, ensure_ascii=False), docs.markdown(self.data)):
            self.assertFalse(docs.PRIVATE.search(content))
            self.assertNotIn("fixture", content)
        tool = self.registry["admin"]["server_info"]
        for description in ("demo@example.invalid", "https://example.invalid", "token", "/private/demo"):
            with self.assertRaises(ValueError):
                docs.describe(tool.model_copy(update={"description": description}), [])
        with self.assertRaises(KeyError):
            docs.describe(tool.model_copy(update={"meta": {}}), [])
        with self.assertRaises(ValueError):
            docs.kind({"type": "unknown"})

    def test_confirmation_id_sources(self):
        markdown = docs.markdown(self.data)
        codex = {"codex_task_start", "codex_task_continue", "codex_chat_rename"}
        planned = {name for name, t in self.entries.items() if t["confirmation_id"]}
        self.assertTrue(codex <= planned)
        self.assertIn("no reutilices el ID del trabajo anterior", markdown)
        for name in planned:
            section = markdown.split(f"## `{name}`\n", 1)[1].split("\n## ", 1)[0]
            with self.subTest(name=name):
                if name in codex:
                    self.assertIn("el `confirmation_id` de la nueva vista previa (`task_id`)", section)
                    self.assertNotIn("el `request_id` del plan", section)
                else:
                    self.assertIn("el `request_id` del plan", section)
                    self.assertNotIn("de la nueva vista previa (`task_id`)", section)

    def test_committed_catalog_is_current(self):
        self.assertEqual(docs.generate(True), 0)

    def test_reproducible_and_check_read_only(self):
        with TemporaryDirectory(dir=docs.ROOT) as tmp, redirect_stdout(StringIO()):
            folder = Path(tmp)
            self.assertEqual(docs.generate(False, folder), 0)
            self.assertEqual(docs.generate(True, folder), 0)
            with patch.object(docs, "catalog", return_value=self.data):
                for name in ("MCP.md", "MCP.json"):
                    path = folder / name
                    original = path.read_bytes()
                    self.assertEqual(original, (docs.ROOT / "docs" / name).read_bytes())
                    path.write_bytes(b"drift")
                    self.assertEqual(docs.generate(True, folder), 1)
                    self.assertEqual(path.read_bytes(), b"drift")
                    path.unlink()
                    self.assertEqual(docs.generate(True, folder), 1)
                    self.assertFalse(path.exists())
                    path.write_bytes(original)
