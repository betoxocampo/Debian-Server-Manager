import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from debian_manager.collectors import debian, network
from debian_manager.collectors import security_status
from debian_manager.collectors import storage_health


class DiagnosticsTests(unittest.TestCase):
    def test_health_only_recommends_configured_monitors(self):
        for timers in ({}, {"host": "host.timer"}):
            states = {k: {"ActiveState": "active"} for k in debian.SERVICES}
            states.update({k: {} for k in debian.WORKERS})
            states.update({k: {"ActiveState": "inactive", "UnitFileState": "enabled"} for k in timers})
            with (patch.object(debian, "TIMERS", timers),
                  patch.object(debian, "units", return_value=states),
                  patch.object(debian, "reboot_info", return_value=dict(
                      reboot_marker=False, kernel_matches_link=True, shutdown_scheduled=False)),
                  patch.object(debian, "pressure", return_value={}),
                  patch.object(debian.system, "json_command", return_value=("ok", [])),
                  patch.object(debian.system, "command", return_value=(0, "running")),
                  patch.object(debian.system, "load_report", return_value={})):
                self.assertEqual(debian.health()["resumable_monitors"], list(timers))

    def test_wifi_fallback_reports_configured_and_actual_interfaces(self):
        sample = {"interfaces": [{"name": "eth0", "kind": "ethernet"}, {"name": "wlan0", "kind": "wifi"}],
                  "service_ipv4": {"addresses": [{"interface": "wlan0"}]},
                  "routes": {"ipv4": {"effective": {"interface": "wlan0"}}}}
        with patch.object(network.system, "local_unit", return_value={"ActiveState": "active"}):
            state = network.failover(sample)
            self.assertEqual(state["status"], "on_wifi")
            self.assertEqual(state["preferred_interface"], "eth0")
            self.assertEqual(state["effective_ipv4_interface"], "wlan0")
            sample["routes"]["ipv4"]["effective"]["interface"] = "eth0"
            self.assertEqual(network.failover(sample)["status"], "route_mismatch")

    def test_link_flap_without_a_changed_final_carrier(self):
        sample = {
            "sampled_at": "2026-12-04T20:00:00Z", "status": "ok",
            "routes": {"ipv4": {"effective": {"interface": "eth0"}}},
            "interfaces": [
                {"name": "eth0", "kind": "ethernet", "carrier": True, "carrier_up_count": 6,
                 "carrier_down_count": 4},
            ],
        }
        previous = {"baseline": {"boot": "boot", "routes": {"ipv4": "wlan0"}, "links": {"eth0": [True, 5, 3]}}}
        result = network.history_sample(sample, previous, "boot")
        self.assertEqual([row["event"] for row in result["events"]], ["egress_changed", "carrier_changed"])
        self.assertEqual(result["events"][1]["observed_downs"], 1)
        self.assertIsNone(network.history_sample(sample, result, "boot"))

    def test_public_observation_requires_independent_vantage_and_named_protocol(self):
        sample = {"sampled_at": "2026-01-01T00:01:00Z", "family": "ipv4", "endpoint": "java",
                  "interface": "wifi", "result": "reachable", "vantage": "independent_network"}
        observations = network.public_observations({
            "observations": [{**sample, "vantage": "local"}, {**sample, "endpoint": "unmanaged"},
                             {**sample, "player": "private"}],
        })
        self.assertEqual(observations["status"], "recorded_observations")
        self.assertEqual(len(observations["observations"]), 1)
        self.assertNotIn("player", observations["observations"][0])
        self.assertEqual(network.public_observations({})["status"], "not_verified")

    def test_smart_inconsistent_temperature_uses_plain_celsius_only(self):
        row = {"id": 194, "name": "Temperature_Celsius", "raw": {"value": 33, "string": "33"}}
        temp = {"current": 0, "power_cycle_min": 28}
        sample = {"temperature": temp, "ata_smart_attributes": {"table": [row]}}
        self.assertEqual(storage_health.smart_details(sample, 64)["temperature_celsius"], 33)
        for raw in (True, 65569, 255, "33", None):
            with self.subTest(raw=raw):
                row["raw"]["value"] = raw
                self.assertIsNone(storage_health.smart_details(sample, 0)["temperature_celsius"])
        row["raw"]["value"] = 33
        row["name"] = "Vendor_Specific"
        self.assertIsNone(storage_health.smart_details(sample, 0)["temperature_celsius"])

    def test_smart_preserves_consistent_readings_including_zero(self):
        sample = {"ata_smart_attributes": {"table": [
            {"id": 194, "name": "Temperature_Celsius", "raw": {"value": 33}}]}}
        for current in (0, 29, -2):
            sample["temperature"] = {"current": current, "power_cycle_min": -3}
            self.assertEqual(storage_health.smart_details(sample, 0)["temperature_celsius"], current)

    def test_smart_ata_error_is_preserved_when_health_passes(self):
        sample = {
            "serial_number": "private", "wwn": {"id": 123}, "smart_status": {"passed": True},
            "ata_smart_error_log": {"extended": {"count": 65535, "table": [
                {"error_number": 65535, "lifetime_hours": 8260, "error_description": "UNC at LBA",
                 "device_state": {"string": "active or idle"}},
            ]}},
        }
        result = storage_health.smart_details(sample, 64)
        self.assertTrue(result["health_passed"])
        self.assertEqual(result["ata_error_log"]["entries"][0]["classes"], ["UNC"])
        self.assertIn("uncorrectable_read_in_ata_log", result["warnings"])
        self.assertIn("ata_error_counter_at_or_above_65535", result["warnings"])
        self.assertNotIn("serial_number", result)
        self.assertNotIn("wwn", result)

    def test_smartd_history_only_uses_matching_device(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage_health, "SMARTD", Path(directory)):
            (Path(directory) / "other.csv").write_text("2026-12-04 13:49:23;\t5;100;42;\n")
            (Path(directory) / "chosen.csv").write_text("2026-12-04 13:49:23;\t5;100;2112;\t187;100;33;\n")
            self.assertEqual(storage_health.smartd_history("chosen")[0]["attributes_raw"], {"5": 2112, "187": 33})
            self.assertEqual(storage_health.smartd_history("missing"), [])

    def test_firewall_omits_free_text_and_flags_unsupported_expressions(self):
        rules = [{"log": {"prefix": "private"}}, {"future": "unparsed"}, {"drop": None}]
        self.assertEqual(security_status._nft_expression(rules),
                         [{"log": {}}, {"unrepresented": True}, {"drop": None}])
