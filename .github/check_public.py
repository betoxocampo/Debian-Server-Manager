"""Inspect the Git index before publishing. Never print matched content."""
from pathlib import PurePosixPath
import re
import subprocess
import sys


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], timeout=30)


private = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{35,}"
    rb"|github_pat_[A-Za-z0-9_]{40,}|sk-(?:proj-)?[A-Za-z0-9_-]{36,}"
    rb"|/home/[a-z][\w.-]+/|/Users/[\w.-]+/|[\w-]+\.ts\.net\b"
    rb"|https?://[^/\s:@]+:[^/\s@]+@|\bAKIA[A-Z0-9]{16}\b"
)
blocked = {"auth.json", "config.json", "config.toml", "session.enc", "key", "id_rsa", "id_ed25519"}
failed = False
for item in git("ls-files", "--stage", "-z").split(b"\0"):
    if not item:
        continue
    metadata, path = item.split(b"\t", 1)
    mode, oid, stage = metadata.split()
    name = PurePosixPath(path.decode("utf-8", "replace")).name.lower()
    if (mode not in (b"100644", b"100755") or stage != b"0"
            or name in blocked or name.startswith(".env")
            or name.endswith((".pem", ".key", ".p12", ".db", ".sqlite", ".har", ".log", ".zip"))
            or int(git("cat-file", "-s", oid.decode())) > 2_000_000
            or private.search(path) or private.search(git("cat-file", "blob", oid.decode()))):
        print(f"Review staged file {path!r}", file=sys.stderr)
        failed = True
sys.exit(int(failed))
