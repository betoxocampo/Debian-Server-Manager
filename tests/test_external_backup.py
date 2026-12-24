"""Regression checks for ownership and remote retention rules."""

import importlib.util
from importlib.machinery import SourceFileLoader
import io
import subprocess
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "dsm_backup_tests", Path(__file__).resolve().parents[1] / "deploy/dsm_backup.py"
)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)
initializer_path = Path(__file__).resolve().parents[1] / "deploy/dsm-backup-initial"
initializer_loader = SourceFileLoader("dsm_backup_initializer_tests", str(initializer_path))
initializer_spec = importlib.util.spec_from_loader(initializer_loader.name, initializer_loader)
initializer = importlib.util.module_from_spec(initializer_spec)
initializer_loader.exec_module(initializer)


def manifest(day: int) -> dict:
    generation = f"minecraft-2026120{day}T000000Z-abcde123"
    return {
        "format": backup.NAMESPACE, "category": "minecraft", "generation": generation,
        "verified": True, "files": [
            {"name": generation + ending, "size": 12, "sha256": "a" * 64}
            for ending in (".tar.gz", ".tar.gz.sha256")
        ],
    }


class ExternalBackupTests(unittest.TestCase):
    def test_initializer_retries_a_transient_systemd_bus_failure(self):
        unavailable = subprocess.CalledProcessError(1, ["systemctl", "show"])
        with (patch.object(initializer.subprocess, "check_output", side_effect=[unavailable, "activating\n"]) as call,
              patch.object(initializer.time, "sleep") as sleep):
            self.assertEqual(initializer.seed_state(), "activating")
        self.assertEqual(call.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_initializer_retests_old_evidence(self):
        name = manifest(1)["generation"]
        check = dict(format=initializer.FORMAT, category="minecraft", generation=name,
                     status="isolated_restore_verified")
        state = {"restoration_evidence": {"minecraft": {name: check}}}
        def category(kind):
            return dict(status="verified", verified_copies=2, verified_generations=[name] if kind == "minecraft" else [])
        with (patch.object(initializer.os, "geteuid", return_value=0),
              patch.object(initializer, "category", side_effect=category),
              patch.object(initializer, "read_state", return_value=state),
              patch.object(initializer, "run") as run):
            initializer.main()
            run.assert_called_once()
            check["method"] = "isolated_extraction"
            initializer.main()
            run.assert_called_once()

    def test_remote_manifest_cannot_name_an_unrelated_path(self):
        entry = manifest(1)
        self.assertTrue(backup.valid_manifest("minecraft", entry["generation"], entry))
        for path in ("../invoices.txt", "family.jpg", "/other/verified.json"):
            entry["files"][0]["name"] = path
            self.assertFalse(backup.valid_manifest("minecraft", entry["generation"], entry))

    def test_retirement_is_scoped_and_requires_two_verified_copies(self):
        first, second, third = (manifest(day) for day in (1, 2, 3))
        with patch.object(backup, "manifests", return_value=[second]), patch.object(backup, "remote") as remote:
            self.assertEqual(backup.prune("minecraft", third)[1], "deferred")
            remote.assert_not_called()
        with (patch.object(backup, "manifests", return_value=[third, second, first]),
              patch.object(backup, "stream_remote"), patch.object(backup, "remote") as remote):
            keep, status = backup.prune("minecraft", third)
        self.assertEqual(keep, [third, second])
        self.assertEqual(status, "ok")
        calls = [call.args for call in remote.call_args_list]
        prefix = backup.destination("minecraft", first["generation"])
        self.assertEqual(calls, [
            ("deletefile", prefix + "/" + backup.MANIFEST),
            ("deletefile", prefix + "/" + first["files"][0]["name"]),
            ("deletefile", prefix + "/" + first["files"][1]["name"]),
            ("rmdir", prefix),
        ])

    def test_corruption_in_a_recent_copy_preserves_an_older_valid_one(self):
        first, second, third = (manifest(day) for day in (1, 2, 3))

        def stream(category, generation, item):
            if generation == second["generation"]:
                raise backup.BackupError("remote_checksum_mismatch")

        with (patch.object(backup, "manifests", return_value=[third, second, first]),
              patch.object(backup, "stream_remote", side_effect=stream), patch.object(backup, "remote") as remote):
            self.assertEqual(backup.prune("minecraft", third), ([third, first], "ok"))
        for call in remote.call_args_list:
            self.assertTrue(call.args[1].startswith(backup.destination("minecraft", second["generation"])))

    def test_transient_failure_keeps_existing_copies_and_legacy_paths(self):
        first, second, third = (manifest(day) for day in (1, 2, 3))
        with (patch.object(backup, "manifests", return_value=[third, second, first]),
              patch.object(backup, "stream_remote", side_effect=backup.BackupError("remote_read")),
              patch.object(backup, "remote") as remote):
            self.assertEqual(backup.prune("minecraft", third), ([third], "retention_verification_failed"))
            remote.assert_not_called()
        self.assertIn(backup.LEGACY_NAMESPACE, backup.destination("minecraft", legacy=True))
        self.assertNotIn(backup.LEGACY_NAMESPACE, backup.destination("minecraft"))

    def test_inventory_and_world_allowlists_reject_sensitive_and_link_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.tar.gz"
            for category, names, extra, link in (
                ("minecraft", {"server/world/level.dat"}, "server/world/data/privada.pem", False),
                ("minecraft", {"server/world/level.dat"}, "server/world/data/player", True),
                ("debian", backup.DEBIAN_FILES, "etc/shadow", False),
            ):
                with self.subTest(extra=extra):
                    with tarfile.open(path, "w:gz") as tar:
                        for name in sorted(names | {extra}):
                            info = tarfile.TarInfo(name)
                            if name == extra and link:
                                info.type, info.linkname = tarfile.SYMTYPE, "/etc/shadow"
                                tar.addfile(info)
                            else:
                                info.size = 1
                                tar.addfile(info, io.BytesIO(b"x"))
                    with self.assertRaises(backup.BackupError):
                        backup.verify_archive(path, category)

    def test_occupied_backup_has_a_bounded_daily_window(self):
        start = datetime(2026, 12, 5, 4, 20, tzinfo=backup.LOCAL_ZONE)
        self.assertEqual(backup.backup_cycle(start - timedelta(minutes=1)), start - timedelta(days=1))
        self.assertFalse(backup.occupied_backup_due(start + timedelta(hours=5, minutes=59), start))
        self.assertTrue(backup.occupied_backup_due(start + timedelta(hours=6), start))
        self.assertFalse(backup.occupied_backup_due(start + timedelta(hours=22), start))

    def test_remote_retry_reuses_the_captured_world(self):
        cycle = datetime(2026, 12, 5, 4, 20, tzinfo=backup.LOCAL_ZONE)
        with tempfile.TemporaryDirectory() as directory, patch.object(backup, "WORK", Path(directory)):
            def capture(path, allow_occupied):
                self.assertFalse(allow_occupied)
                path.write_bytes(b"fixture")

            with (patch.object(backup, "minecraft_archive", side_effect=capture) as snapshot,
                  patch.object(backup, "verify_archive")):
                first = backup.minecraft_pending(cycle, cycle)
                retry = backup.minecraft_pending(cycle + timedelta(hours=1), cycle)
            self.assertEqual(first, retry)
            self.assertEqual(first[0].read_bytes(), b"fixture")
            snapshot.assert_called_once()

    def test_access_policy_requires_the_encrypted_remote(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, stage = root / "world-server", root / "stage"
            source.mkdir()
            stage.mkdir()
            for name in ("whitelist.json", "ops.json", "server.properties"):
                (source / name).write_text("[]")
            archive = stage / "access-20261205T000000Z-abcde123.tar.gz"
            with patch.object(backup, "MINECRAFT", source), patch.object(backup, "remote") as remote:
                remote.return_value = b"dsm-recovery: onedrive\n"
                with self.assertRaises(backup.BackupError):
                    backup.access_archive(archive, stage)
                self.assertFalse(archive.exists())
                remote.return_value = b"dsm-recovery: crypt\n"
                backup.access_archive(archive, stage)
            self.assertEqual(backup.verify_archive(archive, "access"), 2)
            self.assertEqual(backup.destination("access"), "dsm-recovery:dsm-v2-access")

    def test_debian_recovery_settings_only_include_allowlisted_values(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(backup, "MINECRAFT", Path(directory)):
            (Path(directory) / "server.properties").write_text(
                "rcon.password=fixture-secret\nwhite-list=true\nlevel-name=world\nserver-port=25565\n"
                "online-mode=unrecognized\nview-distance=fixture-secret\n"
            )
            with patch.object(backup, "json_file", return_value={"address": "192.0.2.42/24", "gateway": "192.0.2.1",
                                                                "token": "fixture-secret"}):
                settings = backup.recovery_settings()
        self.assertEqual(settings["minecraft_properties"], {"white-list": True, "level-name": "world", "server-port": 25565})
        self.assertEqual(settings["network_failover"], {"service_address": "192.0.2.42/24", "gateway": "192.0.2.1"})

    def test_snapshot_defers_with_players_and_restarts_before_compression(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "restart"
            events = []

            def command(argv, stage, *args):
                events.append(stage)
                if stage == "minecraft_status":
                    return b"active\n"
                if stage == "minecraft_stop_status":
                    return b"ActiveState=inactive\nMainPID=0\nResult=success\nExecMainStartTimestampMonotonic=42\n"
                return b""

            with (patch.object(backup, "ADMIN_LOCK", root / "admin.lock"), patch.object(backup, "RESTART", marker),
                  patch.object(backup, "LEGACY", root),
                  patch.object(backup, "command", side_effect=command),
                  patch.object(backup, "json_file", return_value={"sampled_at": backup.time_now(), "player_count": 2}),
                  patch.object(backup, "stage_worlds", side_effect=lambda path: events.append("copy")),
                  patch.object(backup, "local_tar", side_effect=lambda path, args: events.append("compress"))):
                guard = root / ".restore-in-progress"
                guard.touch()
                with self.assertRaisesRegex(backup.BackupError, "minecraft_restore_incomplete"):
                    backup.minecraft_archive(root / "unused.tar.gz", True)
                guard.unlink()
                with self.assertRaisesRegex(backup.BackupError, "minecraft_players_online"):
                    backup.minecraft_archive(root / "unused.tar.gz", False)
                self.assertNotIn("stop_minecraft_cleanly", events)
                backup.minecraft_archive(root / "unused.tar.gz", True)
            self.assertFalse(marker.exists())
            self.assertEqual(events[-6:], ["stop_minecraft_cleanly", "minecraft_stop_status", "copy",
                                           "minecraft_stop_status", "restart_minecraft", "compress"])
