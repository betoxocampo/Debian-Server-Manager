import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from debian_manager.integrations.minecraft.whitelist_history import bootstrap


JAVA = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
BEDROCK = "00000000-0000-0000-0009-012345678abc"


class WhitelistHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.server = Path(directory.name)
        self.logs = self.server / "logs"
        self.logs.mkdir()
        self.active = self.logs / "latest.log"
        self.properties = self.server / "server.properties"
        self.properties.write_text("online-mode=true\nwhite-list=false\nenforce-whitelist=false\n")
        self.whitelist = self.server / "whitelist.json"
        self.whitelist.write_text("[]\n")
        (self.server / "usercache.json").write_text(json.dumps([
            {"name": ".BedrockFixture", "uuid": BEDROCK},
        ]))

    def test_migrates_successful_java_and_bedrock_logins_only(self):
        with gzip.open(self.logs / "2026-10-27-1.log.gz", "wt", encoding="utf-8") as log:
            log.write(f"[00:00:00] [User Authenticator #1/INFO]: UUID of player JavaFixture is {JAVA}\n")
            log.write("[00:00:00] [Server thread/INFO]: JavaFixture[/127.0.0.1:1234] logged in with entity id 1 at (0, 0, 0)\n")
        self.active.write_text(
            "[00:01:00] [Server thread/INFO]: .BedrockFixture[/[::1]:1234] logged in with entity id 2 at (0, 0, 0)\n"
            "[00:02:00] [Server thread/INFO]: <Someone> Unverified joined the game\n"
        )
        self.assertEqual(bootstrap(self.server)["status"], "preview")
        self.assertEqual(json.loads(self.whitelist.read_text()), [])
        result = bootstrap(self.server, apply=True)
        self.assertEqual(result, {
            "status": "enabled", "historical_profiles": 2, "java": 1, "bedrock": 1,
            "log_files": 2, "unresolved": 0, "whitelisted_profiles": 2,
        })
        self.assertEqual(json.loads(self.whitelist.read_text()), [
            {"name": ".BedrockFixture", "uuid": BEDROCK},
            {"name": "JavaFixture", "uuid": JAVA},
        ])
        self.assertEqual(self.properties.read_text(), "online-mode=true\nwhite-list=true\nenforce-whitelist=true\n")
        self.assertEqual(bootstrap(self.server, apply=True), result)

    def test_refuses_to_enable_when_login_has_no_local_uuid(self):
        self.active.write_text(
            "[00:00:00] [Server thread/INFO]: Missing[/127.0.0.1:1234] logged in with entity id 1 at (0, 0, 0)\n"
        )
        self.assertEqual(bootstrap(self.server, apply=True)["status"], "unresolved")
        self.assertIn("white-list=false", self.properties.read_text())
        self.assertEqual(json.loads(self.whitelist.read_text()), [])
