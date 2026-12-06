"""Persistent run state in SQLite.

Every write a running agent makes goes through `fenced`, which re-checks in the same
transaction that the run is still running, still owned by this worker's lease, and
not past its deadline. Cancelling a run, or a newer attempt, revokes the lease, so a
stale worker can't write a draft afterwards.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from review_agent.schemas import RunLimits
from review_agent.tools import snapshot

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id               INTEGER PRIMARY KEY,
    request_key      TEXT NOT NULL UNIQUE,
    request_hash     TEXT NOT NULL,
    goal             TEXT NOT NULL,
    sources_json     TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('pending', 'running', 'awaiting_review',
                         'approved', 'failed', 'interrupted', 'cancelled')),
    attempt          INTEGER NOT NULL DEFAULT 1,
    lease_token      TEXT NOT NULL DEFAULT '',
    max_steps        INTEGER NOT NULL,
    timeout_seconds  INTEGER NOT NULL,
    token_budget     INTEGER NOT NULL,
    reserved_tokens  INTEGER NOT NULL DEFAULT 0,
    reported_tokens  INTEGER NOT NULL DEFAULT 0,
    deadline_at      TEXT,
    model            TEXT NOT NULL DEFAULT '',
    draft_json       TEXT,
    draft_hash       TEXT,
    error            TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES runs(id),
    attempt       INTEGER NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('model', 'tool')),
    name          TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
    id           INTEGER PRIMARY KEY,
    run_id       INTEGER NOT NULL UNIQUE REFERENCES runs(id),
    draft_json   TEXT NOT NULL,
    approved_at  TEXT NOT NULL
);
"""

RETRYABLE = ("failed", "interrupted", "cancelled")


class StoreError(Exception):
    pass


class LostLease(Exception):
    """The run was cancelled, timed out, or taken over. Stop without writing."""


def now() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds")


def dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # --- lifecycle ----------------------------------------------------------------

    def create_run(
        self, request_key: str, goal: str, items: list[dict], limits: RunLimits | None = None
    ) -> int:
        """Idempotent on request_key. The source snapshot is frozen here, so every
        attempt of this run sees exactly the same data."""
        limits = limits or RunLimits()
        if not 2 <= len(items) <= 6 or len({i["id"] for i in items}) != len(items):
            raise StoreError("select 2 to 6 distinct items")
        sources = [snapshot(i) for i in sorted(items, key=lambda i: i["id"])]
        request = dumps({"goal": goal, "items": items, "limits": limits.model_dump()})
        stamp = iso(now())
        with self.tx() as conn:
            row = conn.execute(
                "SELECT id, request_hash FROM runs WHERE request_key = ?", (request_key,)
            ).fetchone()
            if row:
                if row["request_hash"] != digest(request):
                    raise StoreError("request_key already used for a different request")
                return int(row["id"])
            return int(
                conn.execute(
                    """INSERT INTO runs (request_key, request_hash, goal, sources_json, status,
                           max_steps, timeout_seconds, token_budget, created_at, updated_at)
                       VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)""",
                    (
                        request_key,
                        digest(request),
                        goal,
                        dumps(sources),
                        limits.max_steps,
                        limits.timeout_seconds,
                        limits.token_budget,
                        stamp,
                        stamp,
                    ),
                ).lastrowid
            )

    def claim(self, run_id: int) -> str | None:
        """Take a pending run. Returns the lease token, or None if it wasn't pending."""
        token = secrets.token_hex(16)
        moment = now()
        with self.tx() as conn:
            row = conn.execute(
                "SELECT timeout_seconds FROM runs WHERE id = ? AND status = 'pending'", (run_id,)
            ).fetchone()
            if row is None:
                return None
            deadline = iso(moment + timedelta(seconds=row["timeout_seconds"]))
            conn.execute(
                "UPDATE runs SET status = 'running', lease_token = ?, deadline_at = ?,"
                " updated_at = ? WHERE id = ?",
                (token, deadline, iso(moment), run_id),
            )
        return token

    @contextmanager
    def fenced(self, run_id: int, token: str) -> Iterator[tuple[sqlite3.Connection, sqlite3.Row]]:
        with self.tx() as conn:
            stamp = iso(now())
            changed = conn.execute(
                "UPDATE runs SET updated_at = ? WHERE id = ? AND status = 'running'"
                " AND lease_token = ? AND deadline_at > ?",
                (stamp, run_id, token, stamp),
            ).rowcount
            if not changed:
                raise LostLease
            yield conn, conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()

    def finish(self, run_id: int, token: str, status: str, error: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, error = ?, lease_token = '', updated_at = ?"
                " WHERE id = ? AND status = 'running' AND lease_token = ?",
                (status, error, iso(now()), run_id, token),
            )

    def cancel(self, run_id: int) -> bool:
        with self.tx() as conn:
            return bool(
                conn.execute(
                    "UPDATE runs SET status = 'cancelled', lease_token = '', error = ?,"
                    " updated_at = ? WHERE id = ? AND status IN ('pending', 'running')",
                    ("Cancelled by user.", iso(now()), run_id),
                ).rowcount
            )

    def retry(self, run_id: int, expected_attempt: int) -> int:
        """Start a new attempt on the original snapshot. Usage stays cumulative, so
        retries cannot get around the budget. expected_attempt guards double clicks."""
        with self.tx() as conn:
            changed = conn.execute(
                f"""UPDATE runs SET status = 'pending', attempt = attempt + 1, error = NULL,
                        draft_json = NULL, draft_hash = NULL, lease_token = '', updated_at = ?
                    WHERE id = ? AND attempt = ? AND status IN {RETRYABLE}""",
                (iso(now()), run_id, expected_attempt),
            ).rowcount
        if not changed:
            raise StoreError("run is not retryable, or the attempt number is stale")
        return expected_attempt + 1

    def approve(self, run_id: int, draft_hash: str) -> int:
        """Human approval. Saves exactly the draft the reviewer saw (by hash), once."""
        with self.tx() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None:
                raise StoreError("run not found")
            existing = conn.execute("SELECT id FROM reports WHERE run_id = ?", (run_id,)).fetchone()
            if run["draft_hash"] != draft_hash:
                raise StoreError("draft changed since it was reviewed")
            if existing:
                return int(existing["id"])
            if run["status"] != "awaiting_review":
                raise StoreError("run is not awaiting review")
            report_id = conn.execute(
                "INSERT INTO reports (run_id, draft_json, approved_at) VALUES (?, ?, ?)",
                (run_id, run["draft_json"], iso(now())),
            ).lastrowid
            conn.execute(
                "UPDATE runs SET status = 'approved', updated_at = ? WHERE id = ?",
                (iso(now()), run_id),
            )
        return int(report_id)

    # --- reads --------------------------------------------------------------------

    def get(self, run_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None:
                raise StoreError("run not found")
            steps = conn.execute(
                "SELECT attempt, kind, name, payload_json FROM steps WHERE run_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        finally:
            conn.close()
        return {
            "id": run["id"],
            "goal": run["goal"],
            "status": run["status"],
            "attempt": run["attempt"],
            "model": run["model"],
            "error": run["error"],
            "limits": {
                "max_steps": run["max_steps"],
                "timeout_seconds": run["timeout_seconds"],
                "token_budget": run["token_budget"],
            },
            "reserved_tokens": run["reserved_tokens"],
            "reported_tokens": run["reported_tokens"],
            "sources": json.loads(run["sources_json"]),
            "draft": json.loads(run["draft_json"]) if run["draft_json"] else None,
            "draft_hash": run["draft_hash"],
            "steps": [
                {
                    "attempt": s["attempt"],
                    "kind": s["kind"],
                    "name": s["name"],
                    "payload": json.loads(s["payload_json"]),
                }
                for s in steps
            ],
        }
