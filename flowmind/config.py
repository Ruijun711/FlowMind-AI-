"""Settings loaded from environment variables (or a local .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    line_channel_secret: str
    line_channel_access_token: str
    allowed_line_user_ids: frozenset[str]
    db_path: str = "flowmind.db"
    google_token_path: str = "token.json"
    google_calendar_id: str = "primary"
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "medium"


def load_settings() -> Settings:
    load_dotenv()
    allowed = os.getenv("ALLOWED_LINE_USER_IDS", "")
    return Settings(
        line_channel_secret=os.environ["LINE_CHANNEL_SECRET"],
        line_channel_access_token=os.environ["LINE_CHANNEL_ACCESS_TOKEN"],
        allowed_line_user_ids=frozenset(u.strip() for u in allowed.split(",") if u.strip()),
        db_path=os.getenv("FLOWMIND_DB_PATH", "flowmind.db"),
        google_token_path=os.getenv("GOOGLE_TOKEN_PATH", "token.json"),
        google_calendar_id=os.getenv("GOOGLE_CALENDAR_ID", "primary"),
        claude_model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5"),
        claude_effort=os.getenv("CLAUDE_EFFORT", "medium"),
    )
