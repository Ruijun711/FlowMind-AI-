"""Google Calendar writer (uses token.json from scripts/authorize_google.py)."""

from __future__ import annotations

from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from .models import EventDraft

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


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

    def insert(self, draft: EventDraft) -> str:
        event = (
            self._service()
            .events()
            .insert(calendarId=self.calendar_id, body=draft.to_google_event())
            .execute()
        )
        return event.get("htmlLink", "")
