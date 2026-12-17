"""Google Calendar writer (uses token.json from scripts/authorize_google.py).

Inserts are idempotent: every draft maps to a fixed Google event id, so a retry after a
timeout either creates the event or finds the one the earlier attempt already wrote.
"""

from __future__ import annotations

from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .models import EventDraft

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
DRAFT_PROPERTY = "flowmind_draft_id"


class CalendarConflict(Exception):
    """The event id is taken by something we cannot report as this draft's event."""


def event_id_for(draft_id: str) -> str:
    """Google event ids allow base32hex (a-v, 0-9); a uuid hex draft id already fits."""
    return "fm" + draft_id


class GoogleCalendar:
    def __init__(self, token_path: str, calendar_id: str = "primary") -> None:
        self.token_path = Path(token_path)
        self.calendar_id = calendar_id

    def _service(self):
        if not self.token_path.exists():
            raise RuntimeError(f"找不到 {self.token_path}，請先執行 scripts/authorize_google.py")
        creds = Credentials.from_authorized_user_file(str(self.token_path), SCOPES)
        if not creds.valid and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            self.token_path.write_text(creds.to_json(), encoding="utf-8")
        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    def insert(self, draft: EventDraft, draft_id: str) -> str:
        """Create the draft's event (or find it if already created) and return its link."""
        events = self._service().events()
        event_id = event_id_for(draft_id)
        body = draft.to_google_event()
        body["id"] = event_id
        body["extendedProperties"] = {"private": {DRAFT_PROPERTY: draft_id}}
        try:
            return events.insert(calendarId=self.calendar_id, body=body).execute().get("htmlLink", "")
        except HttpError as e:
            if e.resp.status != 409:
                raise
        # 409: the id exists, e.g. an earlier attempt wrote it but its response was lost.
        existing = events.get(calendarId=self.calendar_id, eventId=event_id).execute()
        owner = (existing.get("extendedProperties") or {}).get("private", {}).get(DRAFT_PROPERTY)
        if owner != draft_id:
            raise CalendarConflict(f"event {event_id} does not belong to draft {draft_id}")
        if existing.get("status") == "cancelled":
            raise CalendarConflict(f"event {event_id} was deleted from the calendar")
        return existing.get("htmlLink", "")
