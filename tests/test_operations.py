"""Failures and retries use private SQLite, simulated Paper and temporary worlds."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import call, patch

from debian_manager.admin import console as admin
from debian_manager.integrations.minecraft import backups as archives
from debian_manager.integrations.minecraft import operations as mc
from debian_manager.integrations.minecraft import readiness as minecraft_readiness
from debian_manager.admin.jobs import JobStore
from debian_manager.admin.policy import validate


class Operations(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = JobStore(self.root / "jobs")
        self.store.initialize()
        self.until = int(time.time()) + 300
        self.restart = validate("minecraft", "restart", {})

    def test_atomic_confirmation_cancel_expiry_and_crash(self):
        plan, fresh = self.store.create(self.restart, self.until, "owner")
        self.assertFalse(fresh)
        key = plan["request_id"]
        self.assertEqual(self.store.cancel(key, "foreign", "minecraft")["status"], "not_found")
        self.assertEqual(self.store.cancel(key, "owner", "minecraft")["status"], "cancelled")
        self.assertFalse(self.store.create(self.restart, self.until, "owner", key)[1])
        key = self.store.create(self.restart, self.until, "owner")[0]["request_id"]
        with patch("debian_manager.admin.jobs.time.time", return_value=self.until):
            self.assertEqual(self.store.create(self.restart, self.until + 30, "owner", key)[0]["status"], "expired")
        with ThreadPoolExecutor(max_workers=4) as pool:
            claimed = list(pool.map(lambda _: self.store.create(self.restart, self.until, "owner", key)[1], range(4)))
        self.assertEqual(sum(claimed), 1)
        self.assertFalse(self.store.cancel(key, "owner", "minecraft")["cancelled"])
        self.store.progress(key, "starting", {"initial_paper": "active"})
        self.store.initialize()
        row, fresh = self.store.create(self.restart, self.until, "owner", key)
        self.assertFalse(fresh)
        self.assertEqual((row["status"], row["phase"]), ("outcome_unknown", "starting"))
        self.assertEqual(row["checkpoint"]["initial_paper"], "active")
        with self.assertRaisesRegex(ValueError, "reconciliation_required"):
            self.store.create(validate("minecraft", "start", {}), self.until, "owner")
        self.assertEqual(self.store.review(key, "resolve")["status"], "reviewed")
        self.assertTrue(self.store.create(validate("minecraft", "start", {}), self.until, "owner")[1])

    def test_retry_key_survives_restart_and_does_not_rebind(self):
        op = validate("minecraft", "title", {"text": "private"})
        key = "k" * 24
        job, _ = self.store.create(op, self.until, "owner", retry_key=key)
        self.store.finish(job["request_id"], "completed", {"text": "private"})
        self.store.initialize()
        with patch("debian_manager.admin.jobs.time.time", return_value=self.until):
            self.assertFalse(self.store.create(op, self.until + 300, "owner", retry_key=key)[1])
        self.assertNotIn("private", str(self.store.recent("owner", "minecraft", 5)))
        with self.assertRaisesRegex(ValueError, "retry_key_conflict"):
            self.store.create(validate("minecraft", "save", {}), self.until, "owner", retry_key=key)

    def test_console_backup_does_not_stop_occupied_or_unknown_server(self):
        args = admin.parser().parse_args(["minecraft", "backup"])
        with (patch.object(admin, "_paper_state", return_value="active"),
              patch.object(mc, "rcon_command") as send, patch.object(admin, "manage_service") as service,
              patch.object(admin.shutil, "disk_usage") as disk, patch.object(archives, "create_backup") as backup):
            disk.return_value.free = 3 * 1024**3
            for text in ("unavailable", "There are 1 of a max of 20 players online: Example"):
                send.return_value = {"response": text}
                self.assertRaises(admin.Refused, admin._minecraft, args)
            service.assert_not_called()
            backup.assert_not_called()

    def test_console_backup_of_stopped_paper_never_starts_it(self):
        args = admin.parser().parse_args(["minecraft", "backup"])
        with (patch.object(admin, "_paper_state", return_value="inactive"),
              patch.object(mc, "rcon_command") as send, patch.object(admin, "manage_service") as service,
              patch.object(admin.shutil, "disk_usage") as disk, patch.object(archives, "create_backup") as backup):
            disk.return_value.free = 0
            self.assertRaisesRegex(admin.Refused, "insufficient_storage", admin._minecraft, args)
            backup.assert_not_called()
            disk.return_value.free = 3 * 1024**3
            backup.return_value = {"valid": True}
            self.assertTrue(admin._minecraft(args)["valid"])
            send.assert_not_called()
            service.assert_not_called()

    def test_occupancy_and_partial_backup(self):
        with (patch.object(admin, "_paper_state", return_value="active"),
              patch.object(mc, "rcon_command") as send, patch.object(admin, "manage_service") as service,
              patch.object(admin.shutil, "disk_usage") as disk, patch.object(admin, "_wait_ready", return_value=True),
              patch.object(archives, "create_backup", side_effect=OSError("private"))):
            disk.return_value.free = 3 * 1024**3
            for text in ("untrusted", "There are 1 of a max of 20 players online: Example"):
                send.return_value = {"response": text}
                with self.assertRaises(admin.Refused):
                    admin.execute_remote(self.restart)
            service.assert_not_called()
            send.return_value = {"response": "There are 0 of a max of 20 players online: "}
            result = admin.execute_remote(validate("minecraft", "backup", {}))
            self.assertEqual(service.call_args_list, [call("minecraft", "stop"), call("minecraft", "start")])
            self.assertEqual(result, {"status": "rejected", "reason": "archive_failed", "paper": "reachable"})

    def test_extraction_then_interrupted_swap_and_resumable_rollback(self):
        server = self.root / "server"
        config = mc.Config(server, self.root / "archives", metadata_dir=self.root / "metadata")
        (server / "world").mkdir(parents=True)
        (server / "server.properties").write_text("level-name=world")
        live = server / "world/level.dat"
        live.write_text("old")
        stopped = {"active_state": "inactive", "main_pid": 0}
        with patch.object(archives, "status", return_value=stopped):
            name = archives.create_backup(config)["name"]
            live.write_text("current")
            self.assertFalse(archives.test_restore(name, config)["active_server_changed"])
            self.assertEqual(live.read_text(), "current")
            self.assertFalse(list(config.backup_dir.glob("drill-*")))

            def interrupt(config, staged, previous, names):
                (server / "world").rename(previous / "world")
                (staged / "world").rename(server / "world")
                raise SystemExit()

            with patch.object(archives, "_replace_worlds", side_effect=interrupt), self.assertRaises(SystemExit):
                archives.restore_world(name, self.fail, config)
            self.assertTrue(archives.restore_marker(config).exists())
            self.assertEqual(archives.recover_previous(config)["moves"], 2)
            self.assertEqual(live.read_text(), "old")
            with patch.object(archives, "_sync_directory", side_effect=[None, OSError()]), self.assertRaises(OSError):
                archives.recover_previous(config, apply=True)
            self.assertEqual(archives.recover_previous(config, apply=True)["moves"], 1)
            self.assertEqual(live.read_text(), "current")
            self.assertFalse(archives.restore_marker(config).exists())
            with self.assertRaises(ValueError):
                archives.recover_previous(config, apply=True)

    def test_access_unknown_and_literal_effects(self):
        config = mc.Config(self.root)
        (self.root / "whitelist.json").write_text(json.dumps([{"uuid": "a"*32, "name": ".Example"}]))
        (self.root / "banned-players.json").symlink_to(self.root / "whitelist.json")
        result = mc.access(".Example", config)
        self.assertTrue(result["whitelisted"])
        self.assertIsNone(result["banned"])
        self.assertNotIn(".Example", str(result))
        with patch.object(mc, "rcon_command") as send:
            for args in ({"player": "@a", "particle": "hearts"}, {"player": "Example", "particle": "evil"},
                         {"player": "Example", "particle": "portal", "sound": "bell"}):
                with self.assertRaises(ValueError):
                    mc.player_effect("particle", args, config)
            send.assert_not_called()
            send.side_effect = [{"response": "There are 1 of a max of 20 players online: .Example"}, {"response": ""}]
            message = 'Hola "},click_event:{action:"run_command"}'
            mc.player_effect("whisper", {"player": ".Example", "message": message}, config)
            self.assertIn(json.dumps(message), send.call_args.args[0])

    def test_readiness_distinguishes_age_and_specific_evidence(self):
        now = datetime(2026, 12, 12, tzinfo=UTC)
        name = "minecraft-20261203T040000Z-00000000.tar.gz"
        stamp = now.isoformat()
        generation = "minecraft-20261211T040000Z-00000000"
        result = minecraft_readiness.summarize(
            now, {"online_players": False, "reachable": True}, {}, {"warnings": ["warning"]},
            {"status": "ok", "sampled_at": stamp, "archives": [{"name": name, "status": "present",
             "last_verification_valid": True, "bytes": 1, "verified_at": stamp}]},
            {"backups": [{"name": name, "valid": True, "size": 1, "verified_at": stamp}]},
            {"categories": {"minecraft": {"last_generation": generation, "verified_generations": [generation]}},
             "restoration_evidence": {"minecraft": {"other": {"status": "isolated_restore_verified"}}}})
        self.assertIn("local_older_than_week", result["alerts"])
        self.assertIn("occupancy_unknown", result["alerts"])
        self.assertFalse(result["external"]["isolated_restore_evidence"])

    def test_readiness_rejects_old_marker_only_evidence(self):
        now = datetime(2026, 12, 12, tzinfo=UTC)
        generation = "minecraft-20261211T040000Z-00000000"
        check = dict(status="isolated_restore_verified", category="minecraft", generation=generation,
                     verified_at=now.isoformat(), recovered_files=1)
        state = {"categories": {"minecraft": {"last_generation": generation, "verified_generations": [generation]}},
                 "restoration_evidence": {"minecraft": {generation: check}}}
        for expected in (False, True):
            result = minecraft_readiness.summarize(now, {}, {}, {}, {}, {}, state)
            self.assertIs(result["external"]["isolated_restore_evidence"], expected)
            check.update(method="isolated_extraction", recovered_files=2)

    def test_single_player_prank_limited_partial_and_replay(self):
        args = {"player": ".Example"}
        operation = validate("minecraft", "prank", args)
        with self.assertRaises(ValueError):
            validate("minecraft", "prank", {**args, "message": "unexpected"})
        with patch.object(mc, "rcon_command") as send, patch.object(mc.time, "sleep"):
            online = {"response": "There are 1 of a max of 20 players online: .Example"}
            hiss = {"response": "Played sound fixture"}
            send.side_effect = [online, hiss, {"response": "Displaying particle fixture"},
                                {"response": "Showing new actionbar title for fixture"}]
            self.assertEqual(mc.player_effect("prank", args)["confirmed_steps"], ["hiss", "hearts", "punchline"])
            for item in send.call_args_list[1:]:
                command = item.args[0]
                self.assertIn('@a[name=".Example",limit=1]', command)
                self.assertNotIn("summon", command)
            send.side_effect = [online, hiss, TimeoutError("secret")]
            result = mc.player_effect("prank", args)
            self.assertEqual(result["status"], "outcome_unknown")
            self.assertEqual(result["confirmed_steps"], ["hiss"])
            self.assertNotIn("secret", str(result))
        job, _ = self.store.create(operation, self.until, "owner", retry_key="a"*24)
        self.store.finish(job["request_id"], "completed", {})
        self.assertFalse(self.store.create(operation, self.until, "owner", retry_key="a"*24)[1])
        with self.assertRaisesRegex(ValueError, "prank_cooldown"):
            self.store.create(operation, self.until, "owner", retry_key="b"*24)

    def test_debian_monitor_allowlist_and_verified_timer_start(self):
        before = {"LoadState": "loaded", "ActiveState": "inactive", "UnitFileState": "enabled"}
        with (patch.object(admin.system, "local_unit") as unit, patch.object(admin, "operation") as start):
            with self.assertRaises(ValueError):
                validate("debian", "resume_monitor", {"monitor": "ssh.service"})
            unit.return_value = {**before, "UnitFileState": "disabled"}
            self.assertEqual(admin.monitor_action("resume_monitor", "host")["status"], "rejected")
            start.assert_not_called()
            unit.side_effect = [before, {**before, "ActiveState": "active"}]
            self.assertEqual(admin.monitor_action("resume_monitor", "host")["status"], "timer_active")
            self.assertEqual(start.call_args.args[0][-1], "dsm-host-telemetry.timer")

    def test_debian_maintenance_blocks_power_and_unrequested_dependencies(self):
        op = validate("debian", "reboot", {})
        key = self.store.create(op, self.until, "owner")[0]["request_id"]
        job, _ = self.store.create(op, self.until, "owner", key)
        with (patch.object(admin, "audit_remote"), patch.object(admin, "operation") as run,
              patch.object(admin.system, "command", return_value=(3, "")) as command,
              patch.object(admin.debian, "maintenance_workers", return_value={"unknown_workers": [], "active_workers": ["apt"]}),
              patch.object(admin.shutil, "disk_usage") as disk):
            result = admin.run_job(self.store, job, origin="oauth_owner")
            self.assertEqual(result["result"]["reason"], "maintenance_active_or_unknown")
            disk.return_value.free = 10 * 1024**3
            command.return_value = (0, "Inst bash [1] (2)\nInst extra [1] (2)")
            with self.assertRaisesRegex(admin.Refused, "upgrade_scope_changed"):
                admin._check_upgrade(["bash"])
            run.assert_not_called()

    def test_debian_journal_keeps_only_classification_and_boot(self):
        row = {"_SYSTEMD_UNIT": "ssh.service", "PRIORITY": "3", "__REALTIME_TIMESTAMP": "1000000",
               "MESSAGE": "private content timed out"}
        raw = json.dumps(row) + "\n" + json.dumps({**row, "_SYSTEMD_UNIT": "unrelated.service"})
        with patch.object(admin.system, "command", side_effect=[(0, raw), (1, "")]):
            report = admin.debian.collect_incidents()
        self.assertNotIn("private", str(report))
        self.assertEqual(len(report["current"]["events"]), 1)
        self.assertEqual(report["current"]["events"][0]["kind"], "timeout")
        self.assertEqual(report["previous"]["status"], "unavailable")
