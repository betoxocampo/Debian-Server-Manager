"""Exercise real file transactions in a disposable tree. No privileged commands."""
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from debian_manager.config.settings import Codex, Settings, parse, load, read_config
from debian_manager.lifecycle import cli, host, manager, releases
from debian_manager.lifecycle.files import Layout, record, write
from debian_manager.lifecycle.host import Host, render
from debian_manager.lifecycle.manager import Manager
from debian_manager.lifecycle.migrations import adopt
from debian_manager.security import approval

SOURCE = Path(__file__).resolve().parents[1]


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.layout = Layout(self.root)
        self.host = Mock()
        self.host.provision.return_value = os.getgid()
        self.host.services.return_value = {}
        self.manager = Manager(self.layout, self.host)
        self.cfg = Settings()
        self.raw = self.cfg.dump().encode()
        self.source = self.root / "src"
        for name in releases.files(SOURCE):
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / name, path)
        self.v1 = releases.source_version(self.source)
        self.v2 = "1.2.3"

    def version(self, version):
        (self.source / "debian_manager/__init__.py").write_text(f'__version__ = "{version}"\n')

    def apply(self, **kwargs):
        with self.manager.lock():
            return self.manager.apply(self.source, self.cfg, self.raw, **kwargs)

    def test_clean_and_idempotent(self):
        self.apply()
        self.assertEqual(self.layout.current.resolve(), self.layout.releases / self.v1)
        self.assertEqual(self.apply(), "already installed")
        self.host.activate.assert_called_once()
        self.assertEqual(self.layout.config.stat().st_mode & 0o777, 0o640)
        self.assertFalse((self.layout.units / "dsm-codex.socket").exists())
        self.assertFalse((self.layout.units / "dsm-admin-broker.socket").exists())
        self.assertFalse((self.root / "opt/minecraft").exists())

    def test_interruption_before_stage_marker_does_not_block_retry(self):
        self.apply()
        self.version(self.v2)

        def interrupted(path, *args, **kwargs):
            if path.name == ".dsm-stage":
                raise SystemExit
            write(path, *args, **kwargs)

        with patch.object(manager, "write", interrupted), self.assertRaises(SystemExit):
            self.apply()
        self.assertFalse((self.layout.releases / self.v2).exists())
        self.assertEqual(self.manager.check()["version"], self.v1)
        self.assertEqual(self.apply(), "activated " + self.v2)

    def test_unmarked_version_is_never_replaced(self):
        self.apply()
        self.version(self.v2)
        other = self.layout.releases / self.v2
        other.mkdir(mode=0o700)
        (other / "note").write_text("keep")
        with self.assertRaisesRegex(ValueError, "release already exists"):
            self.apply()
        self.assertEqual((other / "note").read_text(), "keep")

    def test_interrupted_first_install_points_to_existing_rescue(self):
        self.host.deactivate.side_effect = SystemExit
        with patch.object(self.manager, "recover"), self.assertRaises(SystemExit):
            self.apply()
        self.assertFalse(self.layout.target("dsm").exists())
        rescue = self.layout.base / "rescue/dsm.py"
        self.assertTrue(rescue.is_file())
        with self.assertRaises(ValueError) as error:
            self.apply()
        self.assertIn(f"/usr/bin/python3 -I -B {rescue} recover", str(error.exception))
        self.manager.recover()
        self.host.deactivate.side_effect = None
        self.assertEqual(self.apply(), "activated " + self.v1)

    def test_doctor_requires_key_and_uses_configured_unit(self):
        self.cfg = replace(self.cfg, updates=replace(self.cfg.updates, repository="fixture/project"),
                           minecraft=replace(self.cfg.minecraft, enabled=True, service="paper-demo.service"))
        self.raw = self.cfg.dump().encode()
        self.apply()
        key = self.layout.etc / "trust/release.pgp"

        def unit(verb, name, *args, **kwargs):
            return Mock(stdout="loaded" if name == "paper-demo.service" else "not-found")

        with (patch.object(cli, "Layout", return_value=self.layout),
              patch.object(cli, "Host", return_value=self.host),
              patch.object(cli, "os") as system,
              patch.object(cli, "load", return_value=self.cfg),
              patch.object(cli, "read_config", return_value=(self.cfg, self.raw)),
              patch.object(host, "systemctl", side_effect=unit)):
            system.geteuid.return_value = 0
            def execute(*args):
                return cli.execute(cli.parser().parse_args(args))

            for result in (execute("doctor"), execute("status"),
                           execute("configure", "--config", "fixture", "--dry-run")):
                self.assertTrue(result["detected"]["minecraft"])
            report = execute("doctor")
            self.assertEqual(report["update_keyring"], "missing")
            self.assertTrue(report["update_repository_configured"])
            self.assertFalse(report["updates_configured"])
            key.touch()
            self.assertFalse(execute("doctor")["updates_configured"])
            with patch.object(cli, "keyring_status", return_value="present"):
                self.assertTrue(execute("doctor")["updates_configured"])
            with patch.object(cli, "load", side_effect=PermissionError):
                self.assertIsNone(execute("status")["detected"]["minecraft"])

    def test_keyring_permissions_gate_both_diagnosis_and_verification(self):
        from types import SimpleNamespace
        key = Mock()
        key.lstat.return_value = SimpleNamespace(st_mode=0o100600, st_uid=0, st_size=32)
        self.assertEqual(releases.keyring_status(key), "present")
        for mode, owner, size in ((0o100600, 0, 0), (0o100600, 5, 32), (0o100620, 0, 32), (0o120777, 0, 32)):
            key.lstat.return_value = SimpleNamespace(st_mode=mode, st_uid=owner, st_size=size)
            self.assertEqual(releases.keyring_status(key), "unsafe_or_empty")
            with self.assertRaisesRegex(ValueError, "keyring"):
                releases.verify(self.root, key)

    def test_update_preserves_external_files_and_rolls_back(self):
        self.raw += b"\n# local comment\n"
        self.apply()
        paths = ["etc/debian-server-manager/minecraft-rcon-password", "etc/debian-server-manager/oauth.json",
                 "opt/minecraft/server/world/level.dat", "etc/dsm-backup/rclone.conf",
                 "var/lib/dsm-codex/jobs.db", "var/lib/dsm-admin/requests.sqlite3",
                 "etc/ssh/sshd_config", "var/lib/tailscale/fixture", "etc/default/noip-duc",
                 "var/lib/debian-server-manager/history.json"]
        for name in paths:
            p = self.root / name
            p.parent.mkdir(exist_ok=True, parents=True)
            write(p, b"synthetic")
        self.version(self.v2)
        self.apply()
        self.assertEqual(self.manager.check()["version"], self.v2)
        self.assertEqual(self.layout.config.read_bytes(), self.raw)
        self.manager.rollback()
        self.assertEqual(self.manager.check()["version"], self.v1)
        self.assertEqual(self.manager.highest(), self.v2)
        for name in paths:
            p = self.root / name
            self.assertEqual(p.read_bytes(), b"synthetic")
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_configuration_reversal(self):
        self.apply()
        self.cfg = replace(self.cfg, server=replace(self.cfg.server, diagnostics=True))
        self.raw = self.cfg.dump().encode()
        self.apply(configure=True)
        timer = self.layout.units / "dsm-diagnostics-telemetry.timer"
        self.assertTrue(timer.exists())
        self.manager.rollback()
        self.assertFalse(timer.exists())
        self.assertEqual(self.layout.config.read_text(), Settings().dump())

    def test_failed_activation_restores_old_manager(self):
        self.apply()
        self.version(self.v2)
        self.host.activate.side_effect = RuntimeError("failed health")
        with self.assertRaises(RuntimeError):
            self.apply()
        self.assertEqual(self.manager.check()["version"], self.v1)
        self.assertFalse(self.layout.pending.exists())
        self.host.health.assert_called_once()

    def test_incomplete_download_does_not_switch(self):
        self.apply()
        self.version(self.v2)
        self.host.build.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.apply()
        self.assertEqual(self.manager.check()["version"], self.v1)
        self.host.build.side_effect = None
        self.apply()
        self.assertEqual(self.manager.check()["version"], self.v2)

    def test_restart_reconciles_durable_pending_transaction(self):
        self.apply()
        snapshot = self.manager.backup()
        record(self.layout.pending, {"snapshot": snapshot.name})
        write(self.layout.config, b"unconfirmed")
        self.layout.current.unlink()
        self.assertRaises(ValueError, self.manager.check)
        Manager(self.layout, self.host).recover(boot=True)
        self.assertEqual(self.manager.check()["version"], self.v1)
        self.assertEqual(self.layout.config.read_bytes(), self.raw)

    def test_damaged_backup_fails_before_restore(self):
        self.apply()
        snapshot = self.manager.backup()
        (snapshot / "config.toml").write_bytes(b"tampered")
        self.assertRaises(ValueError, self.layout.restore, snapshot)
        self.assertEqual(self.layout.config.read_bytes(), self.raw)

    def test_lock_exclusion(self):
        with self.manager.lock(), self.assertRaises(BlockingIOError):
            self.apply()

    def test_local_edit_not_overwritten(self):
        self.apply()
        path = self.layout.units / "debian-mcp.service"
        path.write_text("local")
        self.version(self.v2)
        self.assertRaises(ValueError, self.apply)
        self.assertEqual(path.read_text(), "local")

    def test_legacy_adoption_requires_explicit_selection(self):
        fs = self.layout
        fs.prepare()
        folder = fs.base / "debian_manager"
        folder.mkdir()
        (folder / "__init__.py").write_text('__version__ = "0.11.0"')
        (folder / "admin.py").write_text('OWNER = "fixture"')
        (folder / "storage_health.py").write_text('DEVICE = Path("/dev/fixture")')
        (folder / "codex_client.py").write_text('PROFILE = "test_profile"')
        (fs.etc / "mcp.env").write_text("DSM_MCP_VISIBILITY=oauth\n")
        (fs.etc / "admin.env").write_text("DSM_REMOTE_ADMIN=enabled\n")
        write(fs.units / "debian-mcp.service", b"original", 0o644)
        self.assertRaises(ValueError, self.apply)
        self.cfg = adopt(fs)
        self.assertEqual(self.cfg.server.smart_device, "/dev/fixture")
        self.assertTrue(self.cfg.server.remote_admin)
        self.assertFalse(self.cfg.codex.allow_host_admin)
        self.assertEqual(self.cfg.codex.profile, "test_profile")
        self.raw = self.cfg.dump().encode()
        self.apply(adopting=True)
        self.manager.rollback()
        self.assertFalse(fs.current.exists())
        self.assertEqual((fs.units / "debian-mcp.service").read_text(), "original")
        self.assertEqual((fs.etc / "admin.env").read_text(), "DSM_REMOTE_ADMIN=enabled\n")
        self.apply(adopting=True)
        self.assertEqual(self.manager.check()["version"], self.v1)

    def test_config_fails_closed(self):
        for bad in ("", "schema_version=2", "schema_version=1\nunknown=1",
                    "schema_version=1\n[server]\nremote_admin=true",
                    "schema_version=1\n[server]\nremote_admin=1",
                    'schema_version=1\n[minecraft]\ndirectory="/opt/../etc"',
                    'schema_version=1\n[codex]\nenabled=true'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(bad)
        link = self.root / "link"
        link.symlink_to(SOURCE / "config/config.example.toml")
        with self.assertRaises(OSError):
            load(link, uid=os.getuid())

    def test_optional_units_substitution(self):
        cfg = replace(self.cfg, server=replace(self.cfg.server, owner="fixture", remote_admin=True,
                                              visibility="oauth"), codex=Codex(enabled=True))
        units = render(SOURCE, cfg, "/srv/fixture", 1777)
        self.assertIn(b"user@1777.service", units["dsm-codex-start.service"])
        self.assertIn(b"/srv/fixture/projects", units["dsm-codex.service"])
        self.assertNotIn(b"/opt/minecraft/server", units["dsm-admin-broker.service"])
        self.assertNotIn("minecraft.service", units)
        self.assertNotIn("openai-tunnel.service", units)

    def test_source_manifest_and_signature_gate(self):
        self.version(self.v2)
        output = self.root / "release"
        releases.publish_source(self.source, output)
        (output / "manifest.json.sig").write_bytes(b"fixture")
        def fetch(url, size):
            return (output / url.split("/")[-1]).read_bytes()
        with patch.object(releases, "fetch", side_effect=fetch), patch.object(releases, "verify") as verify:
            args = ("demo/dsm", self.root, self.root / "ring", self.v1)
            verify.side_effect = ValueError("signature rejected")
            self.assertRaises(ValueError, releases.latest, *args)
            self.assertFalse((self.root / "source").exists())
            verify.side_effect = None
            self.assertEqual(releases.latest(*args), self.v2)
            self.assertEqual(releases.source_version(self.root / "source"), self.v2)
            self.assertRaises(ValueError, releases.latest, *args[:3], "2.0.0")
            (output / "source.tar.gz").write_bytes(b"changed")
            self.assertRaises(ValueError, releases.latest, *args)

    def test_traversal_and_link_rejected(self):
        archive = self.root / "bad.tar.gz"
        for name, kind in (("../escape", tarfile.REGTYPE), ("debian_manager/link", tarfile.SYMTYPE)):
            with tarfile.open(archive, "w:gz") as tar:
                entry = tarfile.TarInfo(name)
                entry.type = kind
                tar.addfile(entry, BytesIO())
            self.assertRaises(ValueError, releases.unpack, archive, self.root / "out")
            self.assertFalse((self.root / "escape").exists())

    def test_admin_approval_is_local_bound_and_one_use(self):
        with patch.object(approval, "DB", self.root / "approvals"), patch("builtins.print"):
            key = "z"*24
            args = {"prompt": "fixture", "mode": "host_admin"}
            plan = {"confirmation_id": key, "mode": "host_admin", "expires": 9999999999}
            approval.remember("owner", "start", args, plan, plan["expires"])
            args.update(confirmation_id=key)
            self.assertFalse(approval.consume("owner", "start", args))
            with patch("builtins.input", return_value=key):
                approval.approve(key)
            self.assertFalse(approval.consume("owner", "start", dict(args, prompt="changed")))
            self.assertFalse(approval.consume("other", "start", args))
            self.assertTrue(approval.consume("owner", "start", args))
            self.assertFalse(approval.consume("owner", "start", args))

    def test_changed_release_is_detected_before_update(self):
        self.apply()
        (self.layout.current / "dsm.py").write_text("changed")
        self.assertRaises(ValueError, self.manager.check)

    def test_snapshot_metadata_damage_fails_before_switch(self):
        self.apply()
        self.version(self.v2)
        self.apply()
        folder = self.layout.snapshots / self.layout.active()["rollback"]
        (folder / "snapshot.json").write_text('{"version": null, "services": {}, "files": {}}')
        self.assertRaisesRegex(ValueError, "metadata", self.manager.rollback)
        self.assertEqual(self.manager.check()["version"], self.v2)
        self.assertFalse(self.layout.pending.exists())

    def test_old_release_damage_prevents_rollback(self):
        self.apply()
        self.version(self.v2)
        self.apply()
        path = self.layout.releases / self.v1 / "debian_manager/server.py"
        path.write_bytes(b"changed")
        self.assertRaisesRegex(ValueError, "changed", self.manager.rollback)
        self.assertFalse(self.layout.pending.exists())
        self.assertEqual(self.manager.check()["version"], self.v2)

    def test_rollback_does_not_overwrite_replaced_unit(self):
        self.apply()
        self.cfg = replace(self.cfg, server=replace(self.cfg.server, telemetry=False))
        self.raw = self.cfg.dump().encode()
        self.apply(configure=True)
        timer = self.layout.units / "dsm-host-telemetry.timer"
        timer.write_text("independent timer")
        self.assertRaisesRegex(ValueError, "conflicts", self.manager.rollback)
        self.assertEqual(timer.read_text(), "independent timer")
        self.assertFalse(self.layout.pending.exists())

    def test_interruption_before_commit_allows_verified_retry(self):
        self.apply()
        self.version(self.v2)
        # Simulate process death without going through the in-process compensation.
        original = Path.unlink
        def power_loss(path, *args, **kwargs):
            if path == self.layout.pending:
                raise SystemExit
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", power_loss), patch.object(self.manager, "recover"):
            self.assertRaises(SystemExit, self.apply)
        self.assertTrue(self.layout.pending.exists())
        self.manager.recover(boot=True)
        self.assertEqual(self.manager.highest(), self.v1)
        self.apply()
        self.assertEqual(self.manager.check()["version"], self.v2)

    def test_additional_server_code_blocks_automatic_update(self):
        self.apply()
        (self.layout.current / "debian_manager/extra.py").write_text("changed")
        self.version(self.v2)
        self.assertRaisesRegex(ValueError, "inventory", self.apply)

    def test_update_rejects_replacement_settings(self):
        self.apply()
        self.version(self.v2)
        self.raw += b"\n# not authorized during update\n"
        self.assertRaisesRegex(ValueError, "replace local settings", self.apply)
        self.assertEqual(self.manager.check()["version"], self.v1)

    def test_update_check_configuration_does_not_restart_mcp(self):
        self.apply()
        self.cfg = replace(self.cfg, updates=replace(self.cfg.updates, repository="fixture/dsm"))
        self.raw = self.cfg.dump().encode()
        self.apply(configure=True)
        _, _, restart, added = self.host.activate.call_args.args
        self.assertIn("dsm-update-check.timer", added)
        self.assertNotIn("debian-mcp.service", restart)

    def test_ambiguous_adoption_refused(self):
        fs = self.layout
        fs.prepare()
        folder = fs.base / "debian_manager"
        folder.mkdir()
        (folder / "__init__.py").write_text('__version__ = "0.11.0"')
        (folder / "admin.py").write_text('OWNER = "fixture"')
        (folder / "codex_client.py").write_text('PROFILE = "fixture"')
        self.assertRaisesRegex(ValueError, "visibility", adopt, fs)
        (fs.etc / "mcp.env").write_text("DSM_MCP_VISIBILITY=private\nDSM_MCP_VISIBILITY=oauth\n")
        self.assertRaisesRegex(ValueError, "ambiguous", adopt, fs)
        (fs.etc / "mcp.env").write_text("DSM_MCP_VISIBILITY=oauth\n")
        (fs.etc / "admin.env").write_text("DSM_REMOTE_ADMIN=enabled\n# needs review\n")
        self.assertRaisesRegex(ValueError, "ambiguous", adopt, fs)
        self.assertFalse(fs.current.exists())

    def test_runtime_update_excludes_external_workers_and_private_files(self):
        for name in ("deploy/dsm_backup.py", "deploy/dsm-mcp-ingress.nft", "deploy/scripts/local",
                     "debian_manager/private/personal.py", "deploy/systemd/dsm-backup@.service",
                     "deploy/systemd/dsm-mcp-ingress.socket"):
            self.assertFalse(releases.permitted(name), name)
        names = set(releases.files(SOURCE))
        self.assertIn("LICENSE", names)
        self.assertTrue(set(render(SOURCE, self.cfg)) - {"dsm", "dsm-admin"} <=
                        {Path(name).name for name in names})

    def test_existing_stage_retained_for_manual_review(self):
        self.apply()
        self.version(self.v2)
        self.host.build.side_effect = TimeoutError
        self.assertRaises(TimeoutError, self.apply)
        path = self.layout.releases / self.v2
        (path / "note").write_text("keep")
        self.host.build.side_effect = None
        self.apply()
        saved = list(self.layout.releases.glob(".retained-*/**/note"))
        self.assertEqual([p.read_text() for p in saved], ["keep"])

    def test_configuration_symlink_is_never_accepted(self):
        self.apply()
        duplicate = self.root / "substitute"
        duplicate.write_bytes(self.raw)
        self.layout.config.unlink()
        self.layout.config.symlink_to(duplicate)
        self.assertRaisesRegex(ValueError, "changed", self.manager.check)

    def test_codex_review_uses_owner_without_extra_host_groups(self):
        from types import SimpleNamespace
        from debian_manager.admin import console
        account = SimpleNamespace(pw_uid=1777, pw_gid=1778)
        key = "x" * 24
        with (patch.object(console.pwd, "getpwnam", return_value=account),
              patch.object(console, "operation") as call, patch("builtins.input", return_value=key)):
            console._execute(SimpleNamespace(action="codex-jobs", verb="resolve", task_id=key))
        cmd = call.call_args.args[0]
        self.assertTrue({"--reuid=1777", "--regid=1778", "--groups=dsm-config", "--no-new-privs"} <= set(cmd))


    def test_missing_environment_blocks_rollback_before_switch(self):
        self.apply()
        self.version(self.v2)
        self.apply()
        self.host.verify_environment.side_effect = Host(self.layout).verify_environment
        self.assertRaisesRegex(ValueError, "missing release interpreter", self.manager.rollback)
        self.assertEqual(self.manager.check()["version"], self.v2)
        self.assertFalse(self.layout.pending.exists())

    def test_pending_activation_blocks_remote_writes(self):
        from debian_manager.admin import console
        cfg = replace(self.cfg, server=replace(self.cfg.server, visibility="oauth", remote_admin=True))
        self.layout.prepare()
        with (patch.object(console, "SETTINGS", cfg), patch.object(console, "INSTALLED", True),
              patch.object(console, "PENDING", self.layout.pending),
              patch("debian_manager.config.settings.load", return_value=cfg)):
            self.assertTrue(console.remote_admin_enabled())
            record(self.layout.pending, {"snapshot": "synthetic"})
            self.assertFalse(console.remote_admin_enabled())

    def test_busy_host_rejected_before_build(self):
        self.host.idle.side_effect = ValueError("busy")
        self.assertRaisesRegex(ValueError, "busy", self.apply)
        self.host.build.assert_not_called()
        self.assertFalse(self.layout.current.exists())

    def test_cli_check_preview_install_and_revert(self):
        self.cfg = replace(self.cfg, updates=replace(self.cfg.updates, repository="fixture/project"))
        self.raw = self.cfg.dump().encode()
        self.apply()
        self.version(self.v2)
        release = self.root / "release"
        releases.publish_source(self.source, release)
        (release / "manifest.json.sig").write_bytes(b"synthetic")

        def fetch(url, size):
            filename = url.rsplit("/", 1)[1]
            return (release / filename).read_bytes()

        def execute(*args):
            return cli.execute(cli.parser().parse_args(args))

        with (patch.object(cli, "Layout", return_value=self.layout),
              patch.object(cli, "Host", return_value=self.host),
              patch.object(cli, "os") as system,
              patch.object(cli, "read_config", side_effect=lambda p: read_config(p, uid=os.geteuid())),
              patch.object(releases, "fetch", side_effect=fetch) as get,
              patch.object(releases, "verify") as verify):
            system.geteuid.return_value = 0
            with self.manager.deployment_lock(), self.assertRaises(BlockingIOError):
                execute("update")
            get.assert_not_called()
            self.assertTrue(execute("update", "--check")["new_release"])
            self.assertEqual(get.call_count, 2)
            self.assertEqual(execute("update", "--dry-run")["verified"], self.v2)
            self.assertEqual(self.manager.check()["version"], self.v1)
            self.assertEqual(execute("update"), "activated " + self.v2)
            self.assertEqual(self.layout.config.read_bytes(), self.raw)
            self.assertEqual(verify.call_count, 3)
            self.assertEqual(execute("rollback"), "restored " + self.v1)
            self.assertFalse(execute("update", "--check")["new_release"])

    def test_optional_runtime_remains_stopped_if_previously_inactive(self):
        from debian_manager.lifecycle import host
        before = {"debian-mcp.socket": [True, True], "debian-mcp.service": [False, True],
                  "dsm-codex.socket": [True, False], "dsm-codex.service": [False, False]}
        with (patch.object(host, "run"), patch.object(host, "systemctl") as control,
              patch.object(host.Host, "health")):
            Host(self.layout).activate(set(before), before, set(before), set())
        self.assertEqual([c.args for c in control.call_args_list if c.args[0] == "restart"],
                         [("restart", "debian-mcp.service")])
        self.assertFalse(any("dsm-codex.socket" in c.args or "dsm-codex.service" in c.args
                             for c in control.call_args_list))


class BrokerApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_approval_survives_busy_broker_and_is_consumed_once(self):
        import time
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from debian_manager.admin import broker
        from debian_manager.security.oauth import READ_SCOPE

        verifier = Mock()
        verifier.config.owner_key = "fixture"
        expires = int(time.time()) + 90
        verifier.verify_token = AsyncMock(return_value=SimpleNamespace(
            scopes=[READ_SCOPE, *broker.SCOPES.values()], expires_at=expires))
        gate = broker.Broker(verifier, Mock(), 123)
        key = "x" * 24
        args = {"mode": "host_admin", "prompt": "test", "project": "fixture"}
        request = dict(op="codex_task", action="start", token="synthetic", arguments=args)
        plan = dict(status="awaiting_confirmation", task_id=key, confirmation_id=key,
                    mode="host_admin", expires=expires)
        cfg = Settings(codex=Codex(enabled=True, allow_host_admin=True))
        with (tempfile.TemporaryDirectory() as root, patch.object(approval, "DB", Path(root) / "db"),
              patch.object(broker, "remote_admin_enabled", return_value=True),
              patch.object(broker, "SETTINGS", cfg), patch.object(broker, "audit_remote"),
              patch.object(broker, "admin_lock", side_effect=nullcontext),
              patch.object(broker.codex_tools, "forward", side_effect=[plan, {"status":"running"}]) as send):
            self.assertEqual((await gate.dispatch(request))["status"], "awaiting_console")
            with patch("builtins.print"), patch("builtins.input", return_value=key):
                approval.approve(key)
            args["confirmation_id"] = key
            with patch.object(broker, "admin_lock", side_effect=BlockingIOError):
                self.assertEqual((await gate.dispatch(request))["status"], "busy")
            self.assertEqual((await gate.dispatch(request))["status"], "running")
            self.assertEqual((await gate.dispatch(request))["status"], "awaiting_console")
            self.assertEqual(send.await_count, 2)
