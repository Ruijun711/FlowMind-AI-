"""SQLite storage for event drafts and their confirmation status."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .models import EventDraft

PENDING, CONFIRMED, IGNORED = "pending", "confirmed", "ignored"
INSERTING = "inserting"  # one attempt holds a lease to write the Google event
# Drafts created before idempotent writes (version 0) may already have an event under a
# Google-assigned id, so they are never written automatically.
WRITE_VERSION = 1
INSERT_LEASE = timedelta(minutes=5)
_MIGRATIONS = {
    "attempt_id": "TEXT NOT NULL DEFAULT ''",
    "attempt_started": "TEXT NOT NULL DEFAULT ''",
    "write_version": "INTEGER NOT NULL DEFAULT 0",
    # 1 once Google confirmed the event exists, kept even if the draft stays ignored
    "calendar_written": "INTEGER NOT NULL DEFAULT 0",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class StoredDraft:
    id: str
    user_id: str
    draft: EventDraft
    status: str
    calendar_link: str
    write_version: int = WRITE_VERSION
    calendar_written: bool = False


class DraftStore:
    def __init__(self, path: str) -> None:
        self.path = path
        with closing(self._conn()) as conn:
            conn.isolation_level = None  # explicit transaction: check and migrate under one lock
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS drafts (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    calendar_link TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )"""
            )
            existing = {row[1] for row in conn.execute("PRAGMA table_info(drafts)")}
            for column, decl in _MIGRATIONS.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE drafts ADD COLUMN {column} {decl}")
            conn.execute("COMMIT")

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def create(self, user_id: str, draft: EventDraft) -> str:
        draft_id = uuid.uuid4().hex
        with closing(self._conn()) as conn, conn:
            conn.execute(
                "INSERT INTO drafts (id, user_id, payload, status, created_at, write_version)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (draft_id, user_id, json.dumps(draft.to_dict(), ensure_ascii=False), PENDING,
                 _utcnow().isoformat(), WRITE_VERSION),
            )
        return draft_id

    def get(self, draft_id: str) -> StoredDraft | None:
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT id, user_id, payload, status, calendar_link, write_version, calendar_written"
                " FROM drafts WHERE id = ?",
                (draft_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredDraft(row[0], row[1], EventDraft.from_dict(json.loads(row[2])), row[3], row[4],
                           row[5], bool(row[6]))

    def transition(self, draft_id: str, user_id: str, from_status: str, to_status: str) -> bool:
        """Atomically move a draft between states. False if it was not in from_status."""
        with closing(self._conn()) as conn, conn:
            cur = conn.execute(
                "UPDATE drafts SET status = ? WHERE id = ? AND user_id = ? AND status = ?",
                (to_status, draft_id, user_id, from_status),
            )
            return cur.rowcount == 1

    # ---- Google write protocol ------------------------------------------
    def claim_insert(self, draft_id: str, user_id: str, attempt_id: str,
                     now: datetime | None = None) -> bool:
        """Take the write lease: from pending, or from an inserting attempt whose lease expired
        (the server stopped mid-write). Only current-version drafts can be claimed."""
        now = now or _utcnow()
        with closing(self._conn()) as conn, conn:
            cur = conn.execute(
                """UPDATE drafts SET status = ?, attempt_id = ?, attempt_started = ?
                   WHERE id = ? AND user_id = ? AND write_version = ?
                     AND (status = ? OR (status = ? AND attempt_started < ?))""",
                (INSERTING, attempt_id, _stamp(now), draft_id, user_id, WRITE_VERSION,
                 PENDING, INSERTING, _stamp(now - INSERT_LEASE)),
            )
            return cur.rowcount == 1

    def finish_insert(self, draft_id: str, link: str) -> str:
        """Record that the event exists in Google; returns the draft's resulting status.

        Any attempt may finish, even one whose lease expired: the event really exists, so a
        pending or in-progress draft becomes confirmed. A confirmed draft keeps its first link.
        An ignored draft stays ignored but is marked calendar_written, so later clicks on the
        card still say the event exists even if this reply never reaches the user."""
        with closing(self._conn()) as conn, conn:
            conn.execute(
                """UPDATE drafts SET calendar_written = 1, attempt_id = '',
                       status = CASE WHEN status = ? THEN status ELSE ? END,
                       calendar_link = CASE WHEN calendar_link = '' THEN ? ELSE calendar_link END
                   WHERE id = ? AND status IN (?, ?, ?, ?)""",
                (IGNORED, CONFIRMED, link, draft_id, PENDING, INSERTING, CONFIRMED, IGNORED),
            )
            return conn.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()[0]

    def release_insert(self, draft_id: str, attempt_id: str) -> bool:
        """Failed attempt: back to pending, unless another attempt has taken over or finished."""
        with closing(self._conn()) as conn, conn:
            cur = conn.execute(
                "UPDATE drafts SET status = ?, attempt_id = '' WHERE id = ? AND status = ? AND attempt_id = ?",
                (PENDING, draft_id, INSERTING, attempt_id),
            )
            return cur.rowcount == 1


def _stamp(moment: datetime) -> str:
    """Fixed-width UTC text, so SQLite string comparison orders lease times correctly."""
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")
