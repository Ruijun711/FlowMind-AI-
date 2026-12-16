"""SQLite storage for event drafts and their confirmation status."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone

from .models import EventDraft

PENDING, CONFIRMED, IGNORED = "pending", "confirmed", "ignored"


@dataclass
class StoredDraft:
    id: str
    user_id: str
    draft: EventDraft
    status: str
    calendar_link: str


class DraftStore:
    def __init__(self, path: str) -> None:
        self.path = path
        with closing(self._conn()) as conn, conn:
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

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def create(self, user_id: str, draft: EventDraft) -> str:
        draft_id = uuid.uuid4().hex
        with closing(self._conn()) as conn, conn:
            conn.execute(
                "INSERT INTO drafts (id, user_id, payload, status, created_at) VALUES (?, ?, ?, ?, ?)",
                (draft_id, user_id, json.dumps(draft.to_dict(), ensure_ascii=False), PENDING,
                 datetime.now(timezone.utc).isoformat()),
            )
        return draft_id

    def get(self, draft_id: str) -> StoredDraft | None:
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT id, user_id, payload, status, calendar_link FROM drafts WHERE id = ?",
                (draft_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredDraft(row[0], row[1], EventDraft.from_dict(json.loads(row[2])), row[3], row[4])

    def transition(self, draft_id: str, user_id: str, from_status: str, to_status: str) -> bool:
        """Atomically move a draft between states. False if it was not in from_status."""
        with closing(self._conn()) as conn, conn:
            cur = conn.execute(
                "UPDATE drafts SET status = ? WHERE id = ? AND user_id = ? AND status = ?",
                (to_status, draft_id, user_id, from_status),
            )
            return cur.rowcount == 1

    def set_link(self, draft_id: str, link: str) -> None:
        with closing(self._conn()) as conn, conn:
            conn.execute("UPDATE drafts SET calendar_link = ? WHERE id = ?", (link, draft_id))
