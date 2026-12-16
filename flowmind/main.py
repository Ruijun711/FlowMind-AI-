"""Production entry point: uvicorn flowmind.main:app"""

import logging

from .app import create_app
from .calendar_client import GoogleCalendar
from .config import load_settings
from .extractor import ClaudeExtractor
from .line_api import LineClient
from .store import DraftStore

logging.basicConfig(level=logging.INFO)

settings = load_settings()
app = create_app(
    channel_secret=settings.line_channel_secret,
    allowed_user_ids=settings.allowed_line_user_ids,
    extractor=ClaudeExtractor(model=settings.claude_model, effort=settings.claude_effort),
    line=LineClient(settings.line_channel_access_token),
    calendar=GoogleCalendar(settings.google_token_path, settings.google_calendar_id),
    store=DraftStore(settings.db_path),
)
