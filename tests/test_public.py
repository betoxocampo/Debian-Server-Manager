"""Public distribution checks. No live service, user data or network required."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import re
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from debian_manager import __version__, server
from debian_manager.config.settings import Settings, parse
from debian_manager.lifecycle.provision import stage_paper
from debian_manager.security.oauth import OAuthConfig
from deploy.dsm_backup import local_settings

ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_release_version_matches_package_and_documentation(self):
        metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual(metadata["project"]["version"], __version__)
        for path in ("README.md", "docs/en/README.md", "docs/TOOLS.md", "docs/CHANGELOG.md"):
            with self.subTest(path=path):
                first = re.search(r"\b\d+\.\d+\.\d+\b", (ROOT / path).read_text())
                self.assertIsNotNone(first)
                self.assertEqual(first[0], __version__)

    def test_public_material(self):
        blocked = re.compile(
            r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{35,}"
            r"|sk-(?:proj-)?[A-Za-z0-9_-]{36,}|/home/[a-z][\w-]+/|[a-zA-Z0-9-]+\.ts\.net\b"
        )
        files = [p for tree in ("debian_manager", "config", "deploy", "docs", "tests")
                 for p in (ROOT / tree).rglob("*") if "__pycache__" not in p.parts and p.is_file()]
        files.extend(ROOT / name for name in ("install.sh", "dsm.py", "requirements.lock", "pyproject.toml",
                                              ".gitignore", "LICENSE", "README.md"))
        for path in files:
            relative = str(path.relative_to(ROOT))
            self.assertFalse(path.is_symlink(), relative)
            self.assertNotIn(path.name.lower(), (
                "server.properties", "whitelist.json", "ops.json", "usercache.json", "session.lock",
                "oauth.json", "oauth.setup.json", "auth.json", "config.toml", "rclone.conf", "rclone.pass",
                "minecraft-rcon-password", "runtime-api-key", "id_ed25519", "id_rsa",
            ), relative)
            self.assertNotIn(path.suffix.lower(), (
                ".env", ".db", ".sqlite", ".sqlite3", ".jar", ".log", ".pem", ".key", ".zip",
                ".cred", ".cms", ".p12", ".pfx", ".token", ".secret", ".mca", ".dat", ".dat_old",
            ), relative)
            self.assertFalse(blocked.search(path.read_text()), relative)

    def test_documentation_links(self):
        documents = [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]
        for document in documents:
            for link in re.findall(r"\]\(([^)]+)\)", document.read_text()):
                if link.startswith(("https://", "http://", "mailto:")):
                    continue
                path, _, anchor = link.partition("#")
                target = (document.parent / path).resolve() if path else document
                with self.subTest(document=document.relative_to(ROOT), link=link):
                    self.assertTrue(target.is_relative_to(ROOT) and target.is_file())
                    if anchor:
                        headings = re.findall(r"^#{1,6} (.+)$", target.read_text(), re.MULTILINE)
                        self.assertIn(anchor, [h.lower().replace(" ", "-") for h in headings])

    def test_examples(self):
        self.assertEqual(parse((ROOT / "config/config.example.toml").read_text()), Settings())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings"
            path.write_bytes((ROOT / "config/backup.example.toml").read_bytes())
            path.chmod(0o600)
            self.assertEqual(local_settings(path, os.getuid())["timezone"], "UTC")
            original = path.read_text()
            for folder in ("../outside", "other:root", "folder/", "alias."):
                path.write_text(original.replace("DSM Backups", folder))
                self.assertRaises(ValueError, local_settings, path, os.getuid())
            path.write_text(original.replace('remote_folder = "DSM Backups"', ''))
            self.assertEqual(local_settings(path, os.getuid())["remote_folder"], "DSM Backups")
            path.chmod(0o666)
            self.assertRaises(ValueError, local_settings, path, os.getuid())

    def test_paper_staging_only_verified_synthetic_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jar = root / "fixture"
            jar.write_bytes(b"synthetic")
            stage_paper(jar, hashlib.sha256(jar.read_bytes()).hexdigest(), root)
            self.assertEqual((root / "paper.jar").read_bytes(), jar.read_bytes())
            other = root / "bad"
            other.mkdir()
            self.assertRaises(ValueError, stage_paper, jar, "0" * 64, other)


class InstalledCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_is_optional_in_installed_oauth_catalog(self):
        identity = OAuthConfig("https://fixture.us.auth0.com/", "https://api.openai.com/v1/mcp/tunnel_fixture123",
                               "auth0|fixture123", "fixture12345")
        cfg = Settings()
        history = {"codex_chat_list", "codex_chat_read"}
        for allowed in (False, True):
            policy = replace(cfg.codex, enabled=True, allow_chat_history=allowed)
            with self.subTest(allowed=allowed), patch.object(server, "INSTALLED", True), patch.object(
                    server, "SETTINGS", replace(cfg, codex=policy)):
                runtime = server.create_server("oauth", identity, admin_enabled=True)
                names = {tool.name for tool in await runtime.list_tools()}
                self.assertEqual(names & history, history if allowed else set())
                self.assertIn("codex_task_continue", names)
                self.assertNotIn("codex_project_create", names)

    async def test_restricted_and_full_catalog(self):
        identity = OAuthConfig("https://fixture.us.auth0.com/", "https://api.openai.com/v1/mcp/tunnel_fixture123",
                               "auth0|fixture123", "fixture12345")
        cfg = Settings()
        with patch.object(server, "INSTALLED", True), patch.object(server, "SETTINGS", cfg):
            runtime = server.create_server("oauth", identity, admin_enabled=True)
            names = {t.name for t in await runtime.list_tools()}
            self.assertFalse(any(t.startswith(("minecraft_", "codex_", "noip_", "tailscale_")) for t in names))
            self.assertIn("debian_health", names)
        cfg = replace(cfg, server=replace(cfg.server, visibility="oauth", owner="fixture", remote_admin=True),
                      minecraft=replace(cfg.minecraft, enabled=True),
                      codex=replace(cfg.codex, enabled=True, allow_workspace_write=True, allow_chat_history=True),
                      integrations=replace(cfg.integrations, noip=True, tailscale=True, tunnel=True))
        with patch.object(server, "INSTALLED", True), patch.object(server, "SETTINGS", cfg):
            runtime = server.create_server("oauth", identity, admin_enabled=True)
            self.assertEqual(len(await runtime.list_tools()), 55)
