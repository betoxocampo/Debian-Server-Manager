import unittest
from unittest.mock import patch

from debian_manager.admin import console as admin
from debian_manager.integrations.minecraft import operations as minecraft
from debian_manager.admin.policy import validate


class MinecraftTitleTests(unittest.TestCase):
    def test_unicode_snbt_escaping_timing_and_subtitle_order(self):
        options = {
            "text": 'Hola "mundo" \\ y 👩\u200d💻', "subtitle": "¡Bienvenidos!",
            "color": "#aBc123", "subtitle_color": "gold", "bold": True, "duration": 10.0,
        }
        with patch.object(minecraft, "rcon_command", side_effect=[
            {"response": "Changed title display times for 2 players"},
            {"response": "Showing new subtitle for 2 players"},
            {"response": "Showing new title for 2 players"},
        ]) as send:
            result = minecraft.display_title(options)
        self.assertEqual(result["status"], "ok")
        commands = [call.args[0] for call in send.call_args_list]
        self.assertEqual(commands[0], "title @a times 10 200 20")
        self.assertIn('subtitle {text:"¡Bienvenidos!",color:"gold"', commands[1])
        self.assertIn('text:"Hola \\"mundo\\" \\\\ y 👩\u200d💻"', commands[2])
        self.assertIn("bold:true", commands[2])
        self.assertEqual(result["text"], options["text"])
        self.assertEqual(result["recipients"], "all")

    def test_rejection_is_not_reported_as_success(self):
        with patch.object(minecraft, "rcon_command", return_value={"response": "No player was found"}) as send:
            result = minecraft.display_title({"text": "Hola", "players": ["Example"]})
        self.assertEqual(result["status"], "rejected")
        self.assertFalse(result["responses"][0]["accepted"])
        self.assertFalse(result["timing"]["applied"])
        self.assertEqual(result["responses"][0]["response"], "No player was found")
        self.assertEqual(send.call_count, 1)
        with patch.object(admin.minecraft, "display_title", return_value=result):
            op = validate("minecraft", "title", {"text": "Hola", "players": ["Example"]})
            self.assertEqual(admin.execute_remote(op)["status"], "rejected")

    def test_targets_reset_and_actionbar(self):
        with patch.object(minecraft, "rcon_command", side_effect=[
            {"response": "Reset title options for Example"},
            {"response": "Reset title options for .Bedrock"},
        ]) as send:
            result = minecraft.display_title({"action": "reset", "players": ["Example", ".Bedrock"]})
        self.assertEqual(result["status"], "ok")
        self.assertEqual([c.args[0] for c in send.call_args_list], [
            'title @a[name="Example"] reset', 'title @a[name=".Bedrock"] reset',
        ])
        with patch.object(minecraft, "rcon_command", return_value={
            "response": "Showing new actionbar title for Example",
        }) as send:
            result = minecraft.display_title({"text": "Hola", "location": "actionbar", "players": ["Example"]})
        self.assertTrue(result["status"] == "ok" and not result["timing"]["applied"])
        self.assertEqual(send.call_count, 1)

    def test_clears_actionbar_and_keeps_trying_other_recipients_on_rejection(self):
        with patch.object(minecraft, "rcon_command", side_effect=[
            {"response": "No player was found"},
            {"response": "Showing new actionbar title for .Bedrock"},
        ]) as send:
            result = minecraft.display_title({
                "action": "clear", "location": "actionbar", "players": ["Example", ".Bedrock"],
            })
        self.assertEqual(result["status"], "rejected")
        self.assertEqual([item["accepted"] for item in result["responses"]], [False, True])
        self.assertEqual([call.args[0] for call in send.call_args_list], [
            'title @a[name="Example"] actionbar {text:""}',
            'title @a[name=".Bedrock"] actionbar {text:""}',
        ])

    def test_subtitle_is_sent_before_title_and_old_subtitle_cleared(self):
        responses = [
            {"response": "Changed title display times for Example"},
            {"response": "Showing new subtitle for Example"},
            {"response": "Showing new title for Example"},
        ]
        for options in (
            {"text": "Centro", "players": ["Example"]},
            {"text": "Subtítulo", "location": "subtitle", "players": ["Example"]},
        ):
            with self.subTest(options=options), patch.object(minecraft, "rcon_command", side_effect=responses) as send:
                result = minecraft.display_title(options)
            self.assertEqual(result["status"], "ok")
            commands = [c.args[0] for c in send.call_args_list]
            if options.get("location") == "subtitle":
                self.assertIn('subtitle {text:"Subtítulo"', commands[1])
                self.assertTrue(commands[2].endswith('title {text:""}'))
            else:
                self.assertIn('subtitle {text:""', commands[1])
                self.assertIn('title {text:"Centro"', commands[2])

    def test_maximum_unicode_content_fits_rcon_command_limit(self):
        with patch.object(minecraft, "rcon_command", side_effect=[
            {"response": "Changed title display times for Example"},
            {"response": "Showing new subtitle for Example"},
            {"response": "Showing new title for Example"},
        ]) as send:
            result = minecraft.display_title({
                "text": "🌍" * 256, "subtitle": "🧭" * 256, "players": [".Floodgate"],
            })
        self.assertEqual(result["status"], "ok")
        self.assertTrue(all(len(call.args[0].encode("utf-8")) <= 4096 for call in send.call_args_list))

    def test_rejects_injection_and_invalid_values(self):
        for options in (
            {"text": "ok\nstop"}, {"text": "bad\0"}, {"text": "x", "players": ["@a"]},
            {"text": "x", "players": ["player;stop"]}, {"text": "x", "color": "red} stop"},
            {"text": "x", "bold": "true"}, {"text": "x", "duration": float("nan")},
            {"text": "x", "subtitle": "y", "location": "actionbar"},
            {"action": "clear", "text": "x"}, {"action": []},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate("minecraft", "title", options)


if __name__ == "__main__":
    unittest.main()
