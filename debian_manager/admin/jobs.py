"""Durable plans and execution records. Only the broker can claim a plan."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from debian_manager.admin.policy import Operation, REQUEST_ID, validate

DATABASE = Path("/var/lib/dsm-admin/requests.sqlite3")
SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    service TEXT NOT NULL,
    action TEXT NOT NULL,
    arguments TEXT NOT NULL,
    state TEXT NOT NULL,
    created INTEGER NOT NULL,
    expires INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    result TEXT,
    owner TEXT,
    phase TEXT,
    retry_key TEXT,
    checkpoint TEXT
)
"""
PLANS = {"awaiting_console", "awaiting_confirmation"}


def timestamp(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat()


class JobStore:
    def __init__(self, path: Path = DATABASE):
        self.path = path

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        return db

    def initialize(self) -> None:
        # Called once by the single socket-activated broker, never by console clients.
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            columns = {record["name"] for record in db.execute("PRAGMA table_info(requests)")}
            for column in ("owner", "phase", "retry_key", "checkpoint"):
                if column not in columns:
                    db.execute(f"ALTER TABLE requests ADD COLUMN {column} TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS retry ON requests(owner, retry_key)")
            db.execute("""UPDATE requests SET state='expired'
                          WHERE state IN ('pending_confirmation','awaiting_confirmation','awaiting_console')""")
            db.execute("""UPDATE requests SET state='outcome_unknown', updated=?, result=?
                          WHERE state='running'""",
                       (int(time.time()), json.dumps({"error": "broker_interrupted"})))

    def create(self, operation: Operation, token_expires: int, owner: str,
               confirmation_id: str | None = None, retry_key: str | None = None) -> tuple[dict, bool]:
        """Return the bound record and whether this caller alone should execute it."""
        if confirmation_id is not None and (
            not operation.critical or not isinstance(confirmation_id, str) or not REQUEST_ID.fullmatch(confirmation_id)
        ):
            raise ValueError("invalid_confirmation")
        if retry_key is not None and (
            operation.critical or operation.service != "minecraft"
            or not isinstance(retry_key, str) or not REQUEST_ID.fullmatch(retry_key)
        ):
            raise ValueError("invalid_retry_key")
        args = json.dumps(operation.arguments, sort_keys=True)
        binding = (owner, operation.service, operation.action, args)
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            expires = min(token_expires, now + 300)
            if expires <= now:
                raise ValueError("authorization_expired")
            db.execute("""DELETE FROM requests WHERE updated < ?
                          AND state NOT IN ('running','outcome_unknown')""", (now - 86400,))
            if retry_key:
                replay = db.execute("SELECT * FROM requests WHERE owner=? AND retry_key=?", (owner, retry_key)).fetchone()
                if replay:
                    if (replay["service"], replay["action"], replay["arguments"]) != binding[1:]:
                        raise ValueError("retry_key_conflict")
                    return self._view(replay), False
            if confirmation_id:
                row = db.execute("""SELECT * FROM requests WHERE id=? AND owner=?
                                  AND service=? AND action=? AND arguments=?""", (confirmation_id, *binding)).fetchone()
                if not row:
                    raise ValueError("invalid_confirmation")
                if row["state"] != "awaiting_confirmation" or row["expires"] <= now:
                    return self._view(row), False
            else:
                existing = db.execute(
                    """SELECT * FROM requests WHERE owner=? AND service=? AND action=? AND arguments=?
                    AND (state IN ('running','outcome_unknown')
                      OR (state IN ('awaiting_console','awaiting_confirmation') AND expires>?)
                      OR (? AND state IN ('completed','failed') AND updated>=?))
                    ORDER BY updated DESC, rowid DESC LIMIT 1""",
                    (*binding, now, operation.action != "title" and not retry_key, now - 30),
                ).fetchone()
                if existing:
                    return self._view(existing), False

            # An interrupted critical action can have changed the host even if its reply was lost.
            for previous in db.execute("SELECT * FROM requests WHERE state='outcome_unknown'"):
                if (previous["service"] in {operation.service, "debian"} or operation.service == "debian"):
                    old = validate(previous["service"], previous["action"], json.loads(previous["arguments"]))
                    if old.critical:
                        raise ValueError("reconciliation_required")
            if confirmation_id:
                db.execute("""UPDATE requests SET state='running', updated=?, phase='accepted'
                              WHERE id=? AND state='awaiting_confirmation'""", (now, confirmation_id))
                return self._view(db.execute("SELECT * FROM requests WHERE id=?", (confirmation_id,)).fetchone()), True
            if operation.action == "prank":
                recent = db.execute("""SELECT arguments FROM requests WHERE service='minecraft'
                                      AND action='prank' AND updated>?""", (now - 60,))
                if any(json.loads(row["arguments"])["player"].casefold() == operation.arguments["player"].casefold()
                       for row in recent):
                    raise ValueError("prank_cooldown")
            if db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] >= 1000:
                raise ValueError("queue_full")
            request_id = secrets.token_urlsafe(18)
            state = "running"
            if operation.critical:
                state = "awaiting_console" if operation.console_approval else "awaiting_confirmation"
            db.execute(
                """INSERT INTO requests (id, service, action, arguments, state, created, expires, updated, owner, phase, retry_key)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (request_id, operation.service, operation.action, args, state, now, expires, now, owner,
                 "accepted" if state == "running" else "preview", retry_key),
            )
            row = db.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
            return self._view(row), state == "running"

    def cancel(self, request_id: str, owner: str, service: str) -> dict:
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            db.execute("""UPDATE requests SET state='cancelled', updated=? WHERE id=? AND owner=? AND service=?
                          AND state IN ('awaiting_confirmation','awaiting_console') AND expires>?""",
                       (now, request_id, owner, service, now))
            row = db.execute("SELECT * FROM requests WHERE id=? AND owner=? AND service=?",
                             (request_id, owner, service)).fetchone()
            if not row:
                return {"status": "not_found"}
            job = self._view(row)
            return {"status": job["status"], "request_id": request_id, "action": job["action"],
                    "cancelled": job["status"] == "cancelled"}

    def review(self, request_id: str, decision: str) -> dict:
        """Root console only. Never executes or extends a request."""
        now = int(time.time())
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if decision == "approve":
                changed = db.execute("""UPDATE requests SET state='awaiting_confirmation', updated=?
                    WHERE id=? AND state='awaiting_console' AND expires>?""", (now, request_id, now))
            elif decision == "resolve":
                changed = db.execute("""UPDATE requests SET state='reviewed', updated=?
                    WHERE id=? AND state='outcome_unknown'""", (now, request_id))
            else:
                raise ValueError("invalid_decision")
            if changed.rowcount != 1:
                raise ValueError("not_reviewable")
            return self._view(db.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone())

    def get(self, request_id: str, *, owner: str | None = None) -> dict | None:
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            return None
        with closing(self._open()) as db:
            row = db.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
            return self._view(row) if row and (owner is None or row["owner"] == owner) else None

    def recent(self, owner: str, service: str, limit: int) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 15:
            raise ValueError("invalid_limit")
        with closing(self._open()) as db:
            rows = db.execute("""SELECT * FROM requests WHERE owner=? AND service=?
                AND (updated>=? OR state IN ('running','outcome_unknown'))
                ORDER BY state='outcome_unknown' DESC, updated DESC, rowid DESC LIMIT ?""",
                              (owner, service, int(time.time()) - 86400, limit))
            fields = ("request_id", "action", "status", "created_at", "updated_at", "phase", "next_step")
            return [{key: job[key] for key in fields} for job in map(self._view, rows)]

    def progress(self, request_id: str, phase: str, checkpoint: dict | None = None) -> None:
        with closing(self._open()) as db, db:
            if db.execute("""UPDATE requests SET phase=?, updated=?, checkpoint=COALESCE(?, checkpoint)
                             WHERE id=? AND state='running'""",
                          (phase, int(time.time()), json.dumps(checkpoint) if checkpoint else None,
                           request_id)).rowcount != 1:
                raise ValueError("not_running")

    def finish(self, request_id: str, state: str, result: dict) -> None:
        if state not in {"completed", "failed", "outcome_unknown"}:
            raise ValueError("invalid_result")
        with closing(self._open()) as db, db:
            db.execute(
                "UPDATE requests SET state=?, updated=?, result=? WHERE id=? AND state='running'",
                (state, int(time.time()), json.dumps(result), request_id),
            )

    @staticmethod
    def _view(row: sqlite3.Row) -> dict:
        operation = validate(row["service"], row["action"], json.loads(row["arguments"]))
        status = row["state"]
        if status == "pending_confirmation" or (status in PLANS and row["expires"] <= time.time()):
            status = "expired"
        result = json.loads(row["result"]) if row["result"] else None
        next_step = {
            "awaiting_console": "owner_console_approval",
            "awaiting_confirmation": "ask_owner_before_confirming",
            "outcome_unknown": "inspect_before_console_resolution",
            "running": "poll_status", "failed": "inspect_result",
            "expired": "new_preview_required",
        }.get(status)
        if status == "completed" and result and result.get("status") == "scheduled":
            next_step = "verify_after_scheduled_time"
        return {
            "request_id": row["id"], "service": operation.service, "action": operation.action,
            "arguments": operation.arguments, "status": status, "phase": row["phase"],
            "checkpoint": json.loads(row["checkpoint"]) if row["checkpoint"] else None,
            "created_at": timestamp(row["created"]), "updated_at": timestamp(row["updated"]),
            "expires_at": timestamp(row["expires"]), "result": result, "next_step": next_step,
            **({"impact": operation.impact} if operation.critical else {}),
        }
