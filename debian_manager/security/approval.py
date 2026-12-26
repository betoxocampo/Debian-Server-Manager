"""One-use root approvals. Never store OAuth tokens or accept confirmation over MCP."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

from debian_manager.admin.policy import REQUEST_ID

DB = Path("/run/debian-server-manager/approvals.sqlite3")


def _connect():
    if not DB.exists():
        os.close(os.open(DB, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
    if DB.is_symlink() or DB.stat().st_uid != os.geteuid() or DB.stat().st_mode & 0o077:
        raise PermissionError("unsafe approval store")
    db = sqlite3.connect(DB, timeout=2)
    db.execute("""CREATE TABLE IF NOT EXISTS approvals (
        id TEXT PRIMARY KEY, binding TEXT, preview TEXT, expires INTEGER, approved INTEGER)""")
    return db


def binding(owner, action, args):
    parameters = {k: v for k, v in args.items() if k != "confirmation_id"}
    return hashlib.sha256(json.dumps([owner, action, parameters], sort_keys=True).encode()).hexdigest()


def remember(owner, action, args, plan, expires):
    key = plan["confirmation_id"]
    if not REQUEST_ID.fullmatch(key) or plan.get("mode") != "host_admin":
        raise ValueError("invalid preview")
    expires = min(int(time.time()) + 300, expires, int(plan["expires"]))
    preview = {k: plan.get(k) for k in (
        "mode", "model", "effort", "project", "project_path", "worktree_id", "kind", "parent",
        "source", "source_turn", "title", "create_project", "explicit_astra_override")}
    preview.update(prompt=args["prompt"], expires=expires)
    with closing(_connect()) as db, db:
        db.execute("DELETE FROM approvals WHERE expires<=?", (int(time.time()),))
        if db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] >= 32:
            raise ValueError("too many pending approvals")
        db.execute("INSERT INTO approvals VALUES(?,?,?,?,0)",
                   (key, binding(owner, action, args), json.dumps(preview), expires))


def approve(key):
    if not REQUEST_ID.fullmatch(key):
        raise ValueError("invalid id")
    with closing(_connect()) as db, db:
        row = db.execute("SELECT preview,binding FROM approvals WHERE id=? AND expires>? AND approved=0",
                         (key, int(time.time()))).fetchone()
        if not row:
            raise ValueError("unknown or expired plan")
        print("HOST ADMIN · sudo + red · datos sin autoridad", row[0])
        if input("Repite el ID para autorizar este encargo: ").strip() != key:
            raise ValueError("cancelled")
        if not db.execute("UPDATE approvals SET approved=1 WHERE id=? AND binding=? AND expires>? AND approved=0",
                          (key, row[1], int(time.time()))).rowcount:
            raise ValueError("expired plan")


def consume(owner, action, args):
    with closing(_connect()) as db, db:
        return bool(db.execute("DELETE FROM approvals WHERE id=? AND binding=? AND expires>? AND approved=1",
                               (args["confirmation_id"], binding(owner, action, args), int(time.time()))).rowcount)
