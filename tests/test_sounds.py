import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from debian_manager.integrations.minecraft import operations as mc
from debian_manager.integrations.minecraft import sounds
from debian_manager.admin.policy import validate


def paper(path, version, names):
    pool = bytearray.fromhex("cafebabe00000041")
    pool.extend((1 + len(names) * 2).to_bytes(2))
    for i, name in enumerate(names):
        pool.extend(b"\x08" + (2 * i + 2).to_bytes(2))
        pool.extend(b"\x01" + len(name).to_bytes(2) + name.encode())
    api = io.BytesIO()
    with zipfile.ZipFile(api, "w") as jar:
        jar.writestr(sounds.KEYS, pool)
    with zipfile.ZipFile(path, "w") as jar:
        jar.writestr("version.json", json.dumps({"id": version}))
        jar.writestr("META-INF/libraries/io/papermc/paper/paper-api/test/api.jar", api.getvalue())


class AudioTests(unittest.TestCase):
    def test_private_provisioned_server_uses_public_jar_only_at_default_location(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = Path(tmp) / "server"
            jar = server / "paper.jar"
            paper(Path(tmp) / "paper.jar", "26.3", ["ambient.cave"])
            original = Path.stat

            def restricted(path, *args, **kwargs):
                if path == jar:
                    raise PermissionError
                return original(path, *args, **kwargs)

            with patch.object(sounds, "PAPER", jar), patch.object(Path, "stat", restricted):
                self.assertEqual(sounds.list_sounds()["status"], "unavailable")
                with patch.object(sounds, "PROVISIONED_SERVER", server):
                    self.assertEqual(sounds.list_sounds()["sounds"], ["ambient.cave"])

    def test_catalog_filters_and_upgrade(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            sounds, "PAPER", Path(directory) / "paper.jar"
        ):
            self.assertEqual(sounds.list_sounds()["status"], "unavailable")
            paper(sounds.PAPER, "26.3", ["music.cave", "ambient.cave", "ambient.cave2", "ambient.wind"])
            page = sounds.list_sounds("Cave", "minecraft:ambient.", limit=1)
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["sounds"], ["ambient.cave"])
            self.assertEqual(sounds.list_sounds("cave", "ambient.", page["next_offset"])["sounds"],
                             ["ambient.cave2"])
            paper(sounds.PAPER, "27.1", ["future"])
            self.assertEqual(sounds.list_sounds()["sounds"], ["future"])
            self.assertEqual(sounds.list_sounds()["version"], "27.1")
            sounds.PAPER.write_bytes(b"broken")
            self.assertIsNone(sounds.list_sounds()["sounds"])
            for args in ({"offset": -1}, {"limit": 51}, {"query": "a" * 513}):
                with self.assertRaises(ValueError):
                    sounds.list_sounds(**args)

    def command(self, action, player=".Example", **args):
        online = {"response": "There are 1 of a max of 20 players online: " + player}
        reply = "Played sound fixture" if action == "sound" else "Stopped all sounds"
        with patch.object(mc, "rcon_command", side_effect=[online, {"response": reply}]) as send:
            result = mc.player_effect(action, dict(args, player=player))
            self.assertEqual(result["status"], "accepted_by_paper")
            self.assertIsNone(result["client_delivery"])
            return send.call_args.args[0]

    def test_local_and_aliases(self):
        target = '@a[name=".Example",limit=1]'
        self.assertEqual(self.command("sound", sound="minecraft:ambient.cave", category="ambient",
                                      left=-2, up=3, forward=-5, volume=2, pitch=0.75),
                         f"execute at {target} run playsound minecraft:ambient.cave ambient {target} ^-2 ^3 ^-5 2 0.75")
        for alias, sound in sounds.ALIASES.items():
            self.assertIn(f"minecraft:{sound} player", self.command("sound", "Example", sound=alias))
        self.assertIn("pack:path/new ui", self.command("sound", sound="pack:path/new", category="ui"))
        self.assertTrue(self.command("sound", sound="music.menu", pitch=1e-6).endswith("0.45 0.000001"))

    def test_stop(self):
        stop = 'stopsound @a[name=".Example",limit=1]'
        self.assertEqual(self.command("stop_sound", sound="cat"), stop + " * minecraft:entity.cat.ambient")
        self.assertEqual(self.command("stop_sound", sound="music.menu", category="music"),
                         stop + " music minecraft:music.menu")
        self.assertEqual(self.command("stop_all_sounds"), stop)
        self.assertEqual(self.command("stop_all_sounds", category="music"), stop + " music")

    def test_reject_before_rcon(self):
        with patch.object(mc, "rcon_command") as send:
            for field, value in [("sound", s) for s in ("", "a:b:c", "@a", "bell\nstop", "bell player", "*",
                                                         "A", "a" * 513)] + [
                ("volume", -1), ("volume", float("inf")), ("pitch", 2.1), ("up", float("nan")),
                ("forward", True), ("left", "^1"), ("category", "player @a"), ("player", "@a")]:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    mc.player_effect("sound", {"player": "Example", "sound": "bell", field: value})
            send.assert_not_called()
        for action, args in (("stop_sound", {}), ("stop_all_sounds", {"sound": "cat"}),
                             ("prank", {"volume": 1}), ("stop_sound", {"sound": "cat", "up": 2})):
            with self.assertRaises(ValueError):
                validate("minecraft", action, dict(args, player="Example"))
