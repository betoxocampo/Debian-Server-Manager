import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from debian_manager.integrations.minecraft import backups as archives
from debian_manager.integrations.minecraft import operations as mc


class MinecraftTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.server = root / 'live'
        self.server.mkdir()
        (self.server / 'world').mkdir()
        (self.server / 'world' / 'level.dat').write_text('world')
        (self.server / 'server.properties').write_text('level-name=world\nrcon.password=fixture-only\n')
        self.config = mc.Config(self.server, root / 'backups', root / 'credential', metadata_dir=root / 'catalog')

    def test_backup_verify_restore_and_tampering(self):
        with patch.object(archives, 'status', return_value={'active_state': 'inactive', 'main_pid': 0}):
            result = archives.create_backup(self.config)
        self.assertTrue(result['valid'])
        name = result['name']
        self.assertEqual(archives.backups(self.config)['backups'][0]['name'], name)
        dest = Path(self.tmp.name) / 'restore'
        archives.prepare_restore(name, str(dest), self.config)
        self.assertEqual((dest / 'server/world/level.dat').read_text(), 'world')
        self.assertFalse((dest / 'server/server.properties').exists())
        with (self.config.backup_dir / name).open('ab') as stream:
            stream.write(b'tamper')
        self.assertFalse(archives.publish_backup_verification(name, self.config)['valid'])
        self.assertFalse(archives.backup_verification(name, self.config)['valid'])

    def test_external_archive_root_only_allows_directory(self):
        self.config.backup_dir.mkdir()
        name = "minecraft-20261215T102000Z-01234567.tar.gz"
        path = self.config.backup_dir / name
        for entry in ("server", "server/other", "server-file"):
            with tarfile.open(path, "w:gz") as archive:
                info = tarfile.TarInfo(entry.removesuffix("-file"))
                if entry != "server-file":
                    info.type = tarfile.DIRTYPE
                archive.addfile(info)
                archive.add(self.server / "world", arcname="server/world")
            Path(str(path)+".sha256").write_text(hashlib.sha256(path.read_bytes()).hexdigest())
            if entry == "server":
                self.assertFalse(archives.test_restore(name, self.config)["active_server_changed"])
            else:
                with self.assertRaisesRegex(ValueError, "unexpected world"):
                    archives.test_restore(name, self.config)

    def test_failed_archive_cleans_up(self):
        (self.server / 'world' / 'bad').symlink_to('/etc/passwd')
        with patch.object(archives, 'status', return_value={'active_state': 'inactive', 'main_pid': 0}):
            with self.assertRaises(ValueError):
                archives.create_backup(self.config)
        self.assertEqual(archives.backups(self.config)['backups'], [])
        self.assertEqual(list(self.config.backup_dir.glob('*.tar.gz')), [])

    def test_running_world_is_never_archived(self):
        with patch.object(archives, 'status', return_value={'active_state': 'active', 'main_pid': 42}):
            with self.assertRaises(RuntimeError):
                archives.create_backup(self.config)
        self.assertEqual(archives.backups(self.config)['backups'], [])

    def test_restore_swaps_worlds_only_after_simulated_stop_and_keeps_original(self):
        active = {'active_state': 'active', 'main_pid': 42}
        inactive = {'active_state': 'inactive', 'main_pid': 0}
        world = self.server / 'world' / 'level.dat'
        with patch.object(archives, 'status', return_value=inactive):
            name = archives.create_backup(self.config)['name']
        world.write_text('changed live world')
        service = Mock()
        with patch.object(archives, 'status', side_effect=[active, inactive]):
            result = archives.restore_world(name, service, self.config)
        self.assertEqual(service.call_args_list, [call('stop'), call('start')])
        self.assertEqual(world.read_text(), 'world')
        self.assertEqual(world.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual((Path(result['previous_world']) / 'world' / 'level.dat').read_text(), 'changed live world')

    def test_restore_rejects_tampered_archive_before_touching_service(self):
        with patch.object(archives, 'status', return_value={'active_state': 'inactive', 'main_pid': 0}):
            name = archives.create_backup(self.config)['name']
        with (self.config.backup_dir / name).open('ab') as stream:
            stream.write(b'tamper')
        service = Mock()
        with self.assertRaises(ValueError):
            archives.restore_world(name, service, self.config)
        service.assert_not_called()
        self.assertEqual((self.server / 'world' / 'level.dat').read_text(), 'world')
        self.assertEqual(list(self.config.backup_dir.glob('restore-*')), [])

    def test_restore_swap_error_recovers_previous_worlds(self):
        inactive = {'active_state': 'inactive', 'main_pid': 0}
        nether = self.server / 'world_nether'
        nether.mkdir()
        (nether / 'level.dat').write_text('nether')
        world = self.server / 'world' / 'level.dat'
        with patch.object(archives, 'status', return_value=inactive):
            name = archives.create_backup(self.config)['name']
        world.write_text('current world')
        (nether / 'level.dat').write_text('current nether')
        service = Mock()
        original_rename = Path.rename

        def simulate_error(source, destination):
            if source.parent.parent.name == 'incoming' and source.name == 'world_nether':
                raise OSError('fixture rename failure')
            return original_rename(source, destination)

        with patch.object(archives, 'status', return_value=inactive), patch.object(Path, 'rename', simulate_error):
            with self.assertRaises(OSError):
                archives.restore_world(name, service, self.config)
        self.assertEqual(world.read_text(), 'current world')
        self.assertEqual((nether / 'level.dat').read_text(), 'current nether')
        service.assert_not_called()

    def test_restore_rejects_traversal_and_overlap(self):
        self.config.backup_dir.mkdir()
        name = 'minecraft-20261126T120000Z-12345678.tar.gz'
        path = self.config.backup_dir / name
        with tarfile.open(path, 'w:gz') as archive:
            data = b'evil'
            entry = tarfile.TarInfo('server/../../evil')
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        import hashlib
        Path(str(path) + '.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertFalse(archives.verify_backup(name, self.config)['valid'])
        with self.assertRaises(ValueError):
            archives.prepare_restore(name, str(self.server / 'new'), self.config)
        with self.assertRaises(ValueError):
            archives.verify_backup('../bad', self.config)

    def test_player_and_message_validation(self):
        with patch.object(mc, 'rcon_command', return_value={'response': 'ok'}) as send:
            mc.ban('Player_1', 'reason', self.config)
            send.assert_called_once_with('ban Player_1 reason', self.config)
            with self.assertRaises(ValueError):
                mc.kick('bad player', config=self.config)
            with self.assertRaises(ValueError):
                mc.announce('hello\nstop', self.config)

    def test_credentials_fail_closed(self):
        (self.server / 'server.properties').write_text('enable-rcon=true\nserver-ip=\nrcon.port=25575\n')
        with patch.object(mc, '_rcon_guard', return_value=False), self.assertRaises(RuntimeError):
            mc.rcon_command('list', self.config)

    def test_rcon_protocol_with_fake_socket(self):
        import struct
        def packet(request_id, kind, body):
            payload = struct.pack('<ii', request_id, kind) + body + b'\0\0'
            return struct.pack('<i', len(payload)) + payload
        class FakeSocket:
            def __init__(self):
                self.data = packet(1, 2, b'') + packet(2, 0, b'There are 0 players online')
                self.sent = []
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def sendall(self, data): self.sent.append(data)
            def recv(self, count):
                result, self.data = self.data[:count], self.data[count:]
                return result
        sock = FakeSocket()
        with patch.object(mc, '_credentials', return_value='test-secret'), \
             patch.object(mc.socket, 'create_connection', return_value=sock):
            result = mc.rcon_command('list', self.config)
        self.assertEqual(result['response'], 'There are 0 players online')
        self.assertEqual(len(sock.sent), 2)

    def test_logs_limit(self):
        (self.server / 'logs').mkdir()
        (self.server / 'logs/latest.log').write_text('one\ntwo\nthree\n')
        self.assertEqual(mc.logs(2, self.config)['lines'], ['two\n', 'three\n'])
        with self.assertRaises(ValueError):
            mc.logs(0, self.config)

    def test_collector_classifies_both_paper_log_formats(self):
        from debian_manager.integrations.minecraft import status as minecraft_status
        logs = self.server / 'logs'
        logs.mkdir()
        (logs / 'latest.log').write_text(
            '[17:20:01 INFO]: Starting minecraft server version fixture\n'
            '[17:20:10] [Server thread/INFO]: Done (9.0s)!\n'
            '[17:20:11] [Server thread/WARN]: fixture private text\n'
        )
        with patch.object(minecraft_status, 'ROOT', self.server):
            result = minecraft_status.events()
        self.assertEqual(result, {'status': 'ok', 'events': [
            {'time_local': '17:20:01', 'level': 'INFO', 'event': 'server_starting'},
            {'time_local': '17:20:10', 'level': 'INFO', 'event': 'server_ready'},
            {'time_local': '17:20:11', 'level': 'WARN', 'event': 'activity'},
        ]})

    def test_private_paper_events_use_only_fresh_classified_telemetry(self):
        from debian_manager.collectors import telemetry
        from debian_manager.integrations.minecraft import status

        logs = self.server / "logs"
        logs.mkdir()
        (logs / "latest.log").write_text("[09:10:11 INFO]: Done (2s)\n[09:11:12 WARN]: private fixture\n")
        snapshot = self.server.parent / "minecraft.json"
        with (patch.object(status, "ROOT", self.server), patch.object(status, "SNAPSHOT", snapshot),
              patch.object(telemetry.system, "service_status", return_value={"ActiveState": "inactive"})):
            data = telemetry.minecraft_report()
            self.assertNotIn("private fixture", json.dumps(data))
            snapshot.write_text(json.dumps(data))
            with patch.object(status, "_log_tail", side_effect=PermissionError):
                self.assertEqual(status.events(1), {"status": "ok", "events": [
                    {"time_local": "09:11:12", "level": "WARN", "event": "activity"}]})
                for change in ({"expires_at": 0}, {"event_root": "another server"},
                               {"events": [{"message": "private fixture"}]}, {"events": [None]}):
                    snapshot.write_text(json.dumps(data | change))
                    self.assertEqual(status.events(), {"status": "unavailable", "events": []})

    def test_paper_log_collector_skips_links_and_pipes(self):
        from debian_manager.integrations.minecraft import status

        logs = self.server / "logs"
        logs.mkdir()
        log = logs / "latest.log"
        with patch.object(status, "ROOT", self.server):
            log.symlink_to(self.server / "server.properties")
            self.assertEqual(status.events()["status"], "unavailable")
            log.unlink()
            os.mkfifo(log)
            self.assertEqual(status.events()["status"], "unavailable")
            logs.rename(self.server / "other")
            logs.symlink_to("other")
            self.assertEqual(status.events()["status"], "unavailable")


if __name__ == '__main__':
    unittest.main()
