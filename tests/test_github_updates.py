import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from debian_manager.config.settings import parse
from debian_manager.lifecycle import github as gh
from debian_manager.lifecycle.host import render
from debian_manager.lifecycle.manager import source_hashes

ROOT = Path(__file__).resolve().parents[1]


class GithubUpdates(unittest.TestCase):
    def test_inventory_matches_checkout(self):
        self.assertEqual(source_hashes(ROOT), json.loads((ROOT / ".github/runtime.json").read_bytes()))
        self.assertEqual(hashlib.sha256((ROOT / ".github/workflows/ci.yml").read_bytes()).hexdigest(),
                         gh.WORKFLOW_HASH)

    def test_explicit_opt_in(self):
        base = f'schema_version=1\n[updates]\nrepository="{gh.REPO}"\n'
        unit = "dsm-update-check.service"
        self.assertIn(b"--check", render(ROOT, parse(base))[unit])
        auto = base + "github_auto=true\n"
        self.assertIn(b"--automatic", render(ROOT, parse(auto))[unit])
        for bad in (auto.replace(gh.REPO, "other/repo"), auto + "check_daily=false"):
            with self.assertRaises(ValueError):
                parse(bad)

    def test_clean_review_must_match_bot_and_head(self):
        review = dict(status="completed", commit_sha="current", has_any_findings=False,
                      has_unresolved_findings=False)
        def comment(user=gh.BOT):
            return [dict(user={"id": user}, body="<!-- codex-review-state:v1 " +
                         json.dumps(dict(code_review=review)) + " -->")]
        self.assertTrue(gh.reviewed(comment(), "current"))
        self.assertFalse(gh.reviewed(comment(1), "current"))
        self.assertFalse(gh.reviewed(comment(), "stale"))
        review["has_unresolved_findings"] = True
        self.assertFalse(gh.reviewed(comment(), "current"))

    def test_skipped_suite_or_missing_ci_blocks_update(self):
        repo = dict(id=gh.REPO_ID)
        run = dict(head_sha="abc", workflow_id=gh.WORKFLOW, event="push", path=".github/workflows/ci.yml",
                   head_repository=repo, repository=repo, status="completed", conclusion="success",
                   id=1, run_attempt=1)
        with patch.object(gh, "api", return_value=dict(workflow_runs=[])), self.assertRaises(ValueError):
            gh.ci("abc", "push")
        job = dict(name="DSM checks", conclusion="success",
                   steps=[dict(name="Check tracked files", conclusion="success"),
                          dict(name="Run regression suite", conclusion="skipped")])
        with patch.object(gh, "api", side_effect=[dict(workflow_runs=[run]), dict(jobs=[job])]):
            with self.assertRaises(ValueError):
                gh.ci("abc", "push")

    def test_archive_rejects_modified_missing_and_duplicate_files(self):
        manifest = {name: hashlib.sha256(b"a").hexdigest() for name in gh.REQUIRED}
        def unpack(names, payload=b"a"):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as archive:
                for name in names:
                    entry = tarfile.TarInfo(gh.REPO.split("/")[1] + "-abc/" + name)
                    entry.size = 1
                    archive.addfile(entry, io.BytesIO(payload))
            with tempfile.TemporaryDirectory() as folder:
                gh.extract(buf.getvalue(), "abc", manifest, Path(folder))
        unpack(gh.REQUIRED)
        for names, content in ((gh.REQUIRED, b"b"), (gh.REQUIRED[:-1], b"a"),
                               (gh.REQUIRED + ("LICENSE",), b"a")):
            with self.assertRaises(ValueError):
                unpack(names, content)

    def test_unprotected_branch_and_other_repo_refused(self):
        with patch.object(gh, "api", return_value={"protected": False, "commit": {"sha": "a"*40}}):
            with self.assertRaises(ValueError):
                gh.approved_main()
        with self.assertRaises(ValueError):
            gh.latest_github("other/project", ROOT, "0.0.0")
