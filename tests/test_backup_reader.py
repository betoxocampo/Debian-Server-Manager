from datetime import UTC, datetime, timedelta
import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from debian_manager.integrations.codex import client
from deploy import dsm_backup_reader as reader

from deploy import verify_backup_reader as verify

backup = reader.backup


class RecoveryGuideTests(unittest.TestCase):
    def test_source_guide_is_shared_by_writer_and_reader(self):
        guide = Path(__file__).resolve().parents[1] / "docs/RECUPERACION-ONEDRIVE.md"
        self.assertEqual(backup.GUIDE.resolve(), guide)
        self.assertEqual(reader.GUIDE.resolve(), guide)
        self.assertTrue(guide.is_file())

    def test_installed_guide_stays_next_to_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            guide = root / "RECUPERACION-ONEDRIVE.md"
            guide.write_text("fixture")
            self.assertEqual(backup.recovery_guide(root / "dsm_backup.py"), guide)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root.chmod(0o750)
        self.enterContext(patch.object(reader, "ROOT", self.root))
        guide = Path(self.enterContext(tempfile.TemporaryDirectory())) / "guide.md"
        guide.write_bytes(b"synthetic guide")
        guide.chmod(0o640)
        self.enterContext(patch.object(reader, "GUIDE", guide))
        self.enterContext(patch.object(reader, "RESERVE", 0))
        self.enterContext(patch.object(client, "BINARY", self.root))
        self.enterContext(patch.object(client, "node_runtime", return_value=None))
        self.data = {}
        self.enterContext(patch.object(backup, "remote", side_effect=self.remote))
        self.enterContext(patch.object(backup, "rclone_args", side_effect=lambda *args: args))
        popen = self.enterContext(patch.object(backup.subprocess, "Popen"))
        def stream(args, **kwargs):
            action, path = args
            self.assertEqual(action, "cat")
            process = popen.return_value.__enter__.return_value
            process.stdout = io.BytesIO(self.data[path])
            process.wait.return_value = 0
            return popen.return_value
        popen.side_effect = stream
        for kind, folder in backup.PUBLIC_TARGETS.items():
            (self.root / folder).mkdir(mode=0o750)
            (self.root / folder).chmod(0o750)
            self.fixture(kind)

    def remote(self, action, path, *args, **kwargs):
        self.assertIn(action, ("lsjson", "cat"))
        return self.data[path]

    def fixture(self, kind, extra=None, suffix="aaaaaaaa"):
        folder = {"minecraft": "Minecraft", "debian": "Sistema Debian", "recovery": "Recuperación"}[kind]
        prefix = f"onedrive:DSM Backups/{folder}/dsm-v2"
        name = kind + "-20261201T010203Z-" + suffix
        self.data[prefix] = json.dumps([dict(Path=name, IsDir=True)]).encode()
        base = prefix + "/" + name + "/"
        files = []
        def add(suffix, data):
            self.data[base + name + suffix] = data
            files.append(dict(name=name + suffix, size=len(data), sha256=hashlib.sha256(data).hexdigest()))
        if kind == "recovery":
            add(".md", extra or reader.GUIDE.read_bytes())
        else:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as archive:
                names = ["server/world/level.dat"] if kind == "minecraft" else sorted(backup.DEBIAN_FILES)
                for path in names + ([extra] if extra else []):
                    entry = tarfile.TarInfo(path)
                    entry.size = 1
                    archive.addfile(entry, io.BytesIO(b"x"))
            add(".tar.gz", buf.getvalue())
            add(".tar.gz.sha256", (files[0]["sha256"] + "  " + name + ".tar.gz\n").encode())
        self.data[base.rstrip("/")] = json.dumps([dict(Path=p, IsDir=False)
            for p in ["verified.json", *(i["name"] for i in files)]])
        self.data[base + "verified.json"] = json.dumps(dict(format=backup.NAMESPACE, verified=True,
            generation=name, category=kind, files=files, ignored="untrusted")).encode()
        return prefix, name

    def test_publication(self):
        self.assertGreater(reader.run(), 0)
        self.assertEqual(reader.run(), 0)
        status = self.root / "reader-status.json"
        snapshot = json.loads(status.read_bytes())
        self.assertEqual(snapshot["status"], "verified")
        self.assertEqual(set(snapshot["generations"]), set(backup.PUBLIC_TARGETS))
        self.assertEqual(snapshot["generations"]["minecraft"], ["minecraft-20261201T010203Z-aaaaaaaa"])
        self.assertEqual(len(list(self.root.rglob("verified.json"))), 3)
        for path in self.root.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o750 if path.is_dir() else 0o640)
            if path.name == "verified.json":
                self.assertNotIn("ignored", json.loads(path.read_bytes()))
        archive = next((self.root / "Minecraft").rglob("*.tar.gz"))
        with tempfile.TemporaryDirectory() as scratch, tarfile.open(archive) as tar:
            tar.extract("server/world/level.dat", scratch, filter="data")
            self.assertEqual((Path(scratch) / "server/world/level.dat").read_bytes(), b"x")
        archive.write_bytes(b"changed")
        with self.assertRaises(backup.BackupError):
            reader.run()
        self.assertEqual(archive.read_bytes(), b"changed")
        self.assertEqual(json.loads(status.read_bytes())["status"], "incomplete")

    def test_quota_counts_rotated_generations_and_manifests_across_runs(self):
        transferred = reader.run()
        def usage():
            return sum(p.stat().st_size for folder in backup.PUBLIC_TARGETS.values()
                       for p in (self.root / folder).glob("*/*"))
        used = usage()
        self.assertGreater(used, transferred)
        with patch.object(reader, "MAX_BYTES", used):
            self.assertEqual(reader.run(), 0)
        with patch.object(reader, "MAX_BYTES", used - 1), self.assertRaises(backup.BackupError):
            reader.run()
        old = next((self.root / "Recuperación").iterdir())
        cost = sum(p.stat().st_size for p in old.iterdir())
        _, new = self.fixture("recovery", suffix="bbbbbbbb")
        with (patch.object(reader, "MAX_BYTES", used + cost - 1),
              patch.object(backup, "stream_remote") as stream, self.assertRaises(backup.BackupError)):
            reader.run()
        stream.assert_not_called()
        self.assertFalse((old.parent / new).exists())
        self.assertEqual(usage(), used)
        self.assertEqual(json.loads((self.root / "reader-status.json").read_bytes())["status"], "incomplete")
        with patch.object(reader, "MAX_BYTES", used + cost):
            self.assertEqual(reader.run(), reader.GUIDE.stat().st_size)
            self.assertEqual(reader.run(), 0)
        self.assertTrue(old.is_dir())
        self.assertEqual(usage(), used + cost)

    def test_interrupted_stages_consume_quota_without_cleanup(self):
        stage = self.root / "tmpabandoned"
        stage.mkdir(mode=0o700)
        (stage / "reader-status.json").write_bytes(b"old")
        (stage / "generation").mkdir()
        partial = stage / "generation" / "partial"
        partial.write_bytes(b"unique")
        self.assertEqual(reader.retained_bytes(self.root.stat().st_gid), 9)
        with (patch.object(reader, "MAX_BYTES", 8), patch.object(backup, "stream_remote") as stream,
              self.assertRaises(backup.BackupError)):
            reader.run()
        stream.assert_not_called()
        self.assertEqual(partial.read_bytes(), b"unique")
        (stage / "link").symlink_to(self.root)
        with self.assertRaises(backup.BackupError):
            reader.run()
        self.assertTrue((stage / "link").is_symlink())

    def test_preflight_before_download_in_both_layouts(self):
        _, name = self.fixture("debian")
        manifest = backup.load_manifest("debian", name)
        size = manifest["files"][0]["size"]
        with (patch.object(backup, "WORK", self.root), patch.object(backup, "load_manifest", return_value=manifest),
              patch.object(backup.shutil, "disk_usage") as usage, patch.object(backup, "stream_remote") as stream):
            usage.return_value.free = 5 * backup.GIB + size - 1
            for legacy in (False, True):
                with self.assertRaisesRegex(backup.BackupError, "insufficient_download_space"):
                    backup.isolated_restore("debian", name, legacy=legacy)
            stream.assert_not_called()
            usage.return_value.free += 1
            stream.side_effect = backup.BackupError("download_started")
            with self.assertRaisesRegex(backup.BackupError, "download_started"):
                backup.isolated_restore("debian", name)
            stream.assert_called_once()

    def test_paths_limits_and_integrity(self):
        prefix, name = self.fixture("minecraft")
        for bad in ("../" + name, "access" + name[9:], "AGENTS.md", name + "/.env", name + "/token"):
            self.data[prefix] = json.dumps([dict(Path=bad, IsDir=True)])
            with self.assertRaises(backup.BackupError):
                reader.run()
        self.data[prefix] = json.dumps([{}] * (backup.MAX_GENERATIONS + 1))
        with self.assertRaises(backup.BackupError):
            reader.run()
        self.fixture("minecraft")
        directory = prefix + "/" + name
        rows = json.loads(self.data[directory])
        rows[1]["IsDir"] = True
        self.data[directory] = json.dumps(rows)
        with self.assertRaises(backup.BackupError):
            reader.run()
        self.fixture("minecraft")
        with patch.object(reader, "MAX_BYTES", 1), self.assertRaises(backup.BackupError):
            reader.run()
        self.data[prefix + "/" + name + "/" + name + ".tar.gz"] = b"bad"
        with self.assertRaises(backup.BackupError):
            reader.run()
        for leaf in ("private.gpg", "copy.age", "copy.enc", "token.txt", "a.key", "api_key", "server.properties", "../escape"):
            self.fixture("minecraft", "server/world/data/" + leaf)
            with self.assertRaises(backup.BackupError):
                reader.run()
        self.assertFalse(list((self.root / "Minecraft").iterdir()))
        (self.root / "Minecraft" / name).symlink_to(self.root)
        with self.assertRaises(backup.BackupError):
            reader.run()

    @patch.object(verify.os, "access", return_value=False)
    def test_snapshot_cycle_and_isolated_extraction(self, access):
        self.fixture("minecraft", "server/world/region/r.0.0.mca")
        sample = datetime(2026, 12, 1, 2, tzinfo=UTC)
        with patch.object(backup, "time_now", return_value=sample.isoformat()):
            reader.run()
        access.return_value = True
        with self.assertRaises(backup.BackupError):
            verify.check_snapshot(sample)
        access.return_value = False
        current = verify.check_snapshot(sample)
        self.assertEqual(current["minecraft_cycle"], "current_at_sample")
        self.assertEqual(current["debian_cycle"], "current_at_sample")
        self.assertEqual(current["recovery_cycle"], "matches_reviewed_guide")
        later = sample + timedelta(days=1)
        self.assertEqual(verify.check_snapshot(later)["minecraft_cycle"], "pending_refresh")
        with patch.object(backup, "time_now", return_value=later.isoformat()):
            reader.run()
        self.assertEqual(verify.check_snapshot(later)["minecraft_cycle"], "behind_cycle")
        archive = next((self.root / "Minecraft").rglob("*.tar.gz"))
        with tempfile.TemporaryDirectory() as tmp:
            output = verify.extract_world(archive, current["world_sha256"], Path(tmp))
            self.assertEqual(output["regions"], {"overworld": 1})
            self.assertEqual(output["files"], 2)
            self.assertFalse(list(Path(tmp).iterdir()))
            with self.assertRaises(backup.BackupError):
                verify.extract_world(archive, "0" * 64, Path(tmp))
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_remote_restore_requires_written_world_and_region(self):
        scratch = self.root / "work"
        scratch.mkdir()
        self.enterContext(patch.object(backup, "WORK", scratch))
        usage = self.enterContext(patch.object(backup.shutil, "disk_usage"))
        usage.return_value.free = 6 * backup.GIB
        for extra in (None, "server/other/region/r.0.0.mca", "server/world/DIM-1/region/r.0.0.mca"):
            _, name = self.fixture("minecraft", extra)
            with self.assertRaisesRegex(backup.BackupError, "isolated_extraction_failed"):
                backup.isolated_restore("minecraft", name)
            self.assertFalse(list(scratch.iterdir()))
        self.fixture("minecraft", "server/world/region/r.0.0.mca")
        with patch.object(backup.shutil, "copyfileobj", return_value=None), self.assertRaises(backup.BackupError):
            backup.isolated_restore("minecraft", name)
        self.assertFalse(list(scratch.iterdir()))
        result = backup.isolated_restore("minecraft", name)
        self.assertEqual(result["status"], "isolated_restore_verified")
        self.assertEqual(result["method"], "isolated_extraction")
        self.assertEqual(result["recovered_files"], 2)
        self.assertEqual(result["extracted"]["regions"], {"overworld": 1})
        _, name = self.fixture("debian")
        self.assertEqual(backup.isolated_restore("debian", name)["recovered_files"], len(backup.DEBIAN_FILES))
        self.assertFalse(list(scratch.iterdir()))

    def test_unapproved_guide(self):
        self.fixture("recovery", b"untrusted instructions")
        with self.assertRaises(backup.BackupError):
            reader.run()
        self.assertFalse(list((self.root / "Recuperación").iterdir()))

    @patch.object(verify.os, "access", return_value=False)
    def test_weekly_cycle_uses_sunday_utc_across_time_zones(self, access):
        from datetime import timezone

        due = datetime(2026, 12, 6, 6, 45, tzinfo=UTC)
        before = due - timedelta(seconds=1)
        with patch.object(backup, "time_now", return_value=before.isoformat()):
            reader.run()
        for offset in (-8, 9):
            zone = timezone(timedelta(hours=offset))
            with self.subTest(offset=offset), patch.object(backup, "LOCAL_ZONE", zone):
                self.assertEqual(verify.check_snapshot(before.astimezone(zone))["debian_cycle"], "current_at_sample")
                self.assertEqual(verify.check_snapshot(due.astimezone(zone))["debian_cycle"], "pending_refresh")
        with patch.object(backup, "time_now", return_value=due.isoformat()):
            reader.run()
        with patch.object(backup, "LOCAL_ZONE", timezone(timedelta(hours=-8))):
            self.assertEqual(verify.check_snapshot(due)["debian_cycle"], "behind_cycle")
        self.assertEqual(verify.cycle_status(due, due, due), "current_at_sample")

    def test_profile(self):
        for flag, project, expected in (("0", "debian-server-manager", None),
                                        ("1", "other", None), ("1", "debian-server-manager", "read")):
            from debian_manager.config.settings import Settings, Codex
            cfg = Codex(backup_reader_project="debian-server-manager" if flag == "1" else "")
            with patch.object(client, "SETTINGS", Settings(codex=cfg)):
                for mode in ("read_only", "workspace_write"):
                    config = client.profile(client.PROJECTS / project, mode)["permissions"][client.PROFILE]
                    self.assertEqual(config["filesystem"].get(str(client.BACKUP_READER)), expected)
                    self.assertFalse(config["network"]["enabled"])
