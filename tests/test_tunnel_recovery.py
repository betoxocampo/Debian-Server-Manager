import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import tunnel_recovery as recovery


def health(*, state="backoff", failures=4, uptime=600, **details):
    return {
        "schema_version": 1,
        "ready": True,
        "snapshot_at": "2026-11-27T20:05:00.123456789Z",
        "runtime": {"uptime_seconds": uptime},
        "components": {
            "control-plane": {
                "state": state,
                "details": {
                    "consecutive_failures": failures,
                    "current_poll_age_seconds": 0,
                    "deadline_seconds": 35,
                    **details,
                },
            },
        },
    }


class RecoveryReasonTests(unittest.TestCase):
    def test_ready_tunnel_can_lose_control_plane(self):
        self.assertIsNotNone(recovery.recovery_reason(health()))
        self.assertIsNotNone(recovery.recovery_reason(health(
            last_success="2026-11-27T20:01:59Z",
        )))

    def test_waits_for_repeated_failures_and_stale_success(self):
        for sample in (
            health(uptime=170),
            health(failures=2),
            health(last_success="2026-11-27T20:02:01Z"),
            health(deadline_seconds=200),
            health(state="backpressured"),
            health(state="polling", failures=0, current_poll_age_seconds=34),
            health(http_status=401),
            health(http_status=403),
            health(http_status=429),
        ):
            with self.subTest(sample=sample):
                self.assertIsNone(recovery.recovery_reason(sample))

    def test_hung_poll_can_be_detected_before_failure_is_reported(self):
        self.assertIsNotNone(recovery.recovery_reason(
            health(state="polling", failures=0, current_poll_age_seconds=181),
        ))


class RecoveryScriptTests(unittest.TestCase):
    def test_direct_execution_checks_service_without_starting_it(self):
        with patch("subprocess.check_output", return_value="ActiveState=inactive\nInvocationID=\n") as command:
            runpy.run_path(recovery.__file__, run_name="__main__")
        command.assert_called_once_with(
            ["/usr/bin/systemctl", "show", "-p", "ActiveState", "-p", "InvocationID", recovery.TUNNEL],
            text=True, timeout=4,
        )


class RecoveryActionTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.stamp = Path(home) / "last-restart"
        self.enterContext(patch.object(recovery, "RESTART_STAMP", self.stamp))
        self.clock = self.enterContext(patch.object(recovery.time, "monotonic", return_value=1000))
        self.invocation = self.enterContext(patch.object(recovery, "active_invocation", return_value="a"))
        self.probe = self.enterContext(patch.object(recovery, "read_health", return_value=health()))
        self.systemctl = self.enterContext(patch.object(recovery, "systemctl"))
        self.enterContext(patch("builtins.print"))

    def test_only_restarts_active_invocation_and_limits_restarts(self):
        recovery.check()
        self.systemctl.assert_called_once_with("try-restart", "--no-block", "openai-tunnel.service")
        self.assertEqual(self.stamp.read_text(), "1000")

        self.systemctl.reset_mock()
        self.invocation.return_value = "b"
        self.clock.return_value = 1599
        recovery.check()
        self.systemctl.assert_not_called()

        self.clock.return_value = 1600
        recovery.check()
        self.systemctl.assert_called_once()

    def test_keeps_stopped_tunnel_stopped_and_ignores_replaced_invocation(self):
        self.invocation.return_value = None
        recovery.check()
        self.probe.assert_not_called()
        self.invocation.side_effect = ["a", "b"]
        recovery.check()
        self.systemctl.assert_not_called()
        self.assertFalse(self.stamp.exists())

    def test_unknown_diagnostics_do_not_trigger_restart(self):
        self.probe.return_value = {"ready": True}
        recovery.check()
        self.probe.side_effect = TimeoutError()
        recovery.check()
        self.systemctl.assert_not_called()
