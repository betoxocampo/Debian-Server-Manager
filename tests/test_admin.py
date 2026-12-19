import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import call, patch

from debian_manager.admin import console as admin
from debian_manager.admin import suspend
from debian_manager.admin.jobs import SCHEMA, JobStore
from debian_manager.admin.policy import MAX_SUSPEND_MINUTES, MIN_SUSPEND_MINUTES, validate


OWNER = "fixture-owner-binding"
BACKUP_NAME = "minecraft-20261126T120000Z-12345678.tar.gz"


class SuspendTests(unittest.TestCase):
    def test_duration_is_required_and_limited_to_whole_minutes(self):
        for duration in (MIN_SUSPEND_MINUTES, 720, MAX_SUSPEND_MINUTES):
            with self.subTest(duration=duration):
                request = validate("debian", "suspend", {"duration_minutes": duration})
                self.assertTrue(request.critical)
                self.assertEqual(request.arguments, {"duration_minutes": duration})
        for duration in (None, 19, MAX_SUSPEND_MINUTES + 1, True, "20", 20.0):
            with self.subTest(duration=duration), self.assertRaisesRegex(ValueError, "invalid_suspend_duration"):
                validate("debian", "suspend", {"duration_minutes": duration})
        with self.assertRaisesRegex(ValueError, "invalid_operation"):
            validate("debian", "poweroff", {"duration_minutes": 20})

    def test_console_and_broker_share_scheduler(self):
        args = admin.parser().parse_args(["power", "suspend", "720"])
        scheduled = {"status": "scheduled", "duration_minutes": 720, "delay_seconds": 60}
        with patch.object(suspend, "schedule", return_value=scheduled) as schedule:
            self.assertEqual(admin._execute(args), scheduled)
            self.assertEqual(admin.execute_remote(validate("debian", "suspend", {"duration_minutes": 720})), scheduled)
        self.assertEqual(schedule.call_args_list, [call(720), call(720)])

    def test_scheduler_waits_for_ack_and_rejects_concurrent_request(self):
        with patch.object(suspend, "availability_error", return_value=None), patch.object(
            suspend.system, "command", side_effect=[(4, ""), (0, ""), (0, "")],
        ) as command:
            self.assertEqual(suspend.schedule(20), {"status": "scheduled", "delay_seconds": 60, "duration_minutes": 20})
            self.assertEqual(suspend.schedule(40), {"status": "rejected", "reason": "suspend_already_pending"})
        self.assertIn("--on-active=60s", command.call_args_list[1].args[0])
        self.assertEqual(command.call_args_list[1].args[0][-1], "20")
        self.assertEqual(command.call_count, 3)

    def test_worker_requires_a_wake_timer_and_removes_it_when_suspend_is_refused(self):
        for outcome in ([(1, "")], [(0, ""), (1, ""), (0, "")], [(0, ""), (0, "")]):
            with self.subTest(outcome=outcome), patch.object(
                suspend, "availability_error", return_value=None,
            ), patch.object(suspend.system, "command", side_effect=outcome) as command:
                if len(outcome) == 2:
                    suspend.suspend_with_alarm(20)
                else:
                    with self.assertRaisesRegex(RuntimeError, "wake_timer_failed|suspend_failed"):
                        suspend.suspend_with_alarm(20)
                self.assertIn("--timer-property=WakeSystem=yes", command.call_args_list[0].args[0])
                self.assertIn("--on-active=20min", command.call_args_list[0].args[0])
                self.assertEqual(command.call_count, len(outcome))
                if len(outcome) == 3:
                    self.assertEqual(command.call_args_list[2].args[0][-2:], ["stop", "dsm-suspend-wake.timer"])

    def test_worker_keeps_the_alarm_when_suspend_request_times_out(self):
        with patch.object(suspend, "availability_error", return_value=None), patch.object(
            suspend.system, "command", side_effect=[(0, ""), (None, "")],
        ) as command, self.assertRaisesRegex(RuntimeError, "suspend_outcome_unknown"):
            suspend.suspend_with_alarm(20)
        self.assertEqual(command.call_count, 2)


class AdminJobsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = JobStore(Path(directory.name) / "jobs.sqlite3")
        self.store.initialize()

    def test_restore_plan_needs_owner_review_and_exact_confirmation(self):
        operation = validate("minecraft", "restore", {"name": BACKUP_NAME})
        different = validate("minecraft", "restore", {"name": BACKUP_NAME.replace("12345678", "87654321")})
        with patch("debian_manager.admin.jobs.time.time", return_value=100):
            job, fresh = self.store.create(operation, 160, OWNER)
            self.assertFalse(fresh)
            self.assertEqual(job["status"], "awaiting_console")
            self.assertEqual(job["expires_at"], "1970-01-01T00:02:40+00:00")
            self.assertEqual(self.store.create(operation, 500, OWNER), (job, False))
            key = job["request_id"]
            self.assertEqual(self.store.create(operation, 500, OWNER, key), (job, False))
            for op, owner in ((different, OWNER), (operation, "different-owner")):
                with self.assertRaisesRegex(ValueError, "invalid_confirmation"):
                    self.store.create(op, 500, owner, key)
            self.assertIsNone(self.store.get(key, owner="different-owner"))
            self.store.review(key, "approve")
            running, fresh = self.store.create(operation, 500, OWNER, key)
            self.assertTrue(fresh)
            self.assertEqual(running["status"], "running")
            self.assertEqual(self.store.create(operation, 500, OWNER, key), (running, False))
        with patch("debian_manager.admin.jobs.time.time", return_value=160):
            with self.assertRaisesRegex(ValueError, "authorization_expired"):
                self.store.create(operation, 160, OWNER)
            self.assertEqual(self.store.get(job["request_id"], owner=OWNER)["status"], "running")

    def test_pending_jobs_from_both_older_schemas_expire_on_startup(self):
        for old_owner_column in (False, True):
            with self.subTest(old_owner_column=old_owner_column):
                store = JobStore(self.store.path.with_name(f"old-{old_owner_column}.sqlite3"))
                request_id = "a" * 24
                with closing(sqlite3.connect(store.path)) as db, db:
                    schema = SCHEMA if old_owner_column else SCHEMA.replace("result TEXT,\n    owner TEXT", "result TEXT")
                    db.execute(schema)
                    db.execute(
                        "INSERT INTO requests (id, service, action, arguments, state, created, expires, updated) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (request_id, "debian", "reboot", "{}", "pending_confirmation", 100, 200, 100),
                    )
                    if old_owner_column:
                        db.execute("UPDATE requests SET owner=?", (OWNER,))
                with patch("debian_manager.admin.jobs.time.time", return_value=120):
                    store.initialize()
                    self.assertEqual(store.get(request_id)["status"], "expired")
                    fresh, created = store.create(validate("debian", "reboot", {}), 200, OWNER)
                    self.assertFalse(created)
                    self.assertEqual(fresh["status"], "awaiting_confirmation")
                    self.assertNotEqual(fresh["request_id"], request_id)

    def test_repeated_title_is_resent_only_after_its_previous_execution_finishes(self):
        operation = validate("minecraft", "title", {"text": "Bienvenidos"})
        with patch("debian_manager.admin.jobs.time.time", return_value=100):
            original, fresh = self.store.create(operation, 160, OWNER)
            self.assertTrue(fresh)
            self.assertEqual(self.store.create(operation, 160, OWNER), (original, False))
            self.store.finish(original["request_id"], "completed", {"status": "ok"})
            repeat, fresh = self.store.create(operation, 160, OWNER)
            self.assertTrue(fresh)
            self.assertNotEqual(repeat["request_id"], original["request_id"])

    def test_routine_policy_and_critical_operations(self):
        for service, action, args in (
            ("debian", "apt_refresh", {}),
            ("minecraft", "verify_backup", {"name": BACKUP_NAME}),
            ("minecraft", "ban", {"player": "Sample"}),
            ("noip", "refresh", {}),
            ("tailscale", "start", {}),
            ("codex", "start", {}),
        ):
            with self.subTest(service=service, action=action):
                self.assertFalse(validate(service, action, args).critical)
        for service, action, args in (
            ("debian", "apt_upgrade", {"packages": ["bash"]}),
            ("debian", "reboot", {}),
            ("minecraft", "backup", {}),
            ("minecraft", "restore", {"name": BACKUP_NAME}),
            ("minecraft", "stop", {}),
            ("noip", "restart", {}),
            ("tailscale", "stop", {}),
            ("codex", "restart", {}),
        ):
            with self.subTest(service=service, action=action):
                self.assertTrue(validate(service, action, args).critical)

    def test_remote_failure_records_only_sanitized_error(self):
        with patch("debian_manager.admin.jobs.time.time", return_value=100):
            job, _ = self.store.create(validate("minecraft", "save", {}), 200, OWNER)
            with patch.object(admin, "audit_remote"), patch.object(
                admin, "execute_remote", side_effect=RuntimeError("fixture only sensitive text"),
            ):
                result = admin.run_job(self.store, job, origin="oauth_owner")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["result"], {"error": "execution_failed"})

    def test_fixed_codex_units_and_power_scheduling_are_simulated(self):
        commands = [
            ("codex", "start", ["/usr/bin/systemctl", "start", "dsm-codex-start.service"], {}, "ok"),
            ("codex", "restart", [
                "/usr/bin/systemctl", "--user", "--machine=fixture@.host", "--no-ask-password",
                "restart", "--", "codex-remote-control.service",
            ], {}, "ok"),
            ("debian", "poweroff", ["/usr/sbin/shutdown", "--poweroff", "+1"], {"timeout": 10}, "scheduled"),
            ("debian", "reboot", ["/usr/sbin/shutdown", "--reboot", "+1"], {"timeout": 10}, "scheduled"),
        ]
        for service, action, argv, options, status in commands:
            with self.subTest(action=action), patch.object(admin, "OWNER", "fixture"), patch.object(admin, "operation") as run:
                result = admin.execute_remote(validate(service, action, {}))
                self.assertEqual(result["status"], status)
                run.assert_called_once_with(argv, **options)

    def test_apt_job_uses_existing_unit_and_removes_request_even_on_failure(self):
        apt_job = self.store.path.with_name("apt-job.json")
        with patch.object(admin, "APT_JOB", apt_job), patch.object(admin, "operation") as run:
            def simulate_start(*args, **kwargs):
                self.assertEqual(json.loads(apt_job.read_text())["arguments"], {"packages": ["bash"]})
                raise RuntimeError("fixture unit error")

            run.side_effect = simulate_start
            with self.assertRaisesRegex(RuntimeError, "fixture unit error"):
                admin.execute_remote(validate("debian", "apt_upgrade", {"packages": ["bash"]}))
            run.assert_called_once_with(
                ["/usr/bin/systemctl", "--no-ask-password", "start", "--", "dsm-apt-refresh.service"], timeout=970,
            )
            self.assertFalse(apt_job.exists())

    def test_apt_worker_consumes_request_and_validates_installed_packages(self):
        apt_job = self.store.path.with_name("apt-job.json")
        with (
            patch.object(admin, "APT_JOB", apt_job),
            patch.object(admin.time, "time", return_value=100),
            patch.object(admin.system, "command") as query,
            patch.object(admin, "operation") as run,
        ):
            job = {"action": "apt_upgrade", "arguments": {"packages": ["bash"]}, "expires": 130}
            apt_job.write_text(json.dumps({**job, "expires": 99}))
            with self.assertRaisesRegex(ValueError, "APT request expired"):
                admin.run_apt_worker()
            self.assertFalse(apt_job.exists())
            apt_job.write_text(json.dumps(job))
            query.return_value = (1, "")
            with self.assertRaisesRegex(ValueError, "package_not_installed"):
                admin.run_apt_worker()
            self.assertFalse(apt_job.exists())
            run.assert_not_called()
            apt_job.write_text(json.dumps(job))
            query.return_value = (0, "installed")
            admin.run_apt_worker()
            self.assertFalse(apt_job.exists())
            run.assert_called_once()
            argv = run.call_args.args[0]
            self.assertIn("--only-upgrade", argv)
            self.assertIn("--no-remove", argv)
            self.assertEqual(argv[-2:], ["--", "bash"])

    def test_remote_restore_passes_only_verified_archive_name_to_world_handler(self):
        with patch.object(admin, "_paper_state", return_value="inactive"), patch.object(
            admin.archives, "restore_world", return_value={"status": "restored"},
        ) as restore:
            result = admin.execute_remote(validate("minecraft", "restore", {"name": BACKUP_NAME}))
            self.assertEqual(result["status"], "restored")
            self.assertEqual(restore.call_args.args[0], BACKUP_NAME)

    def test_policy_refuses_escape_paths_and_contamination_between_actions(self):
        for service, action, args in (
            ("debian", "apt_upgrade", {"packages": ["--allow-remove-essential"]}),
            ("debian", "apt_upgrade", {"packages": ["bash-"]}),
            ("debian", "apt_upgrade", {"packages": ["./sample.deb"]}),
            ("debian", "apt_refresh", {"packages": []}),
            ("debian", "systemctl", {"unit": "ssh.service"}),
            ("minecraft", "command", {"command": "op friend"}),
            ("minecraft", "whitelist_add", {"player": "@a"}),
            ("minecraft", "announce", {"message": "line\nstop"}),
            ("minecraft", "verify_backup", {"name": "../archive"}),
            ("minecraft", "restore", {"name": "../archive"}),
            ("tailscale", "restart", {"command": "down"}),
            ("codex", "start", {"unit": "attacker.service"}),
        ):
            with self.subTest(service=service, action=action, args=args), self.assertRaises(ValueError):
                validate(service, action, args)


if __name__ == "__main__":
    unittest.main()
