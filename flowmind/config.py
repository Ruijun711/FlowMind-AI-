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
    claude_model: str = "claude-haiku-5-5"
    claude_effort: str = "medium"


class MissingSetting(RuntimeError):
    """A required setting is unset or blank. The message names it, never its value."""


def _optional(name: str, default: str) -> str:
    """Unset, empty and whitespace-only values all mean "use the default"."""
    value = os.getenv(name, "").strip()
    return value or default


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise MissingSetting(f"{name} 未設定，請在 .env 填入後再啟動")
    return value


def normalize_anthropic_api_key() -> None:
    """Drop an ANTHROPIC_API_KEY that is empty or only whitespace.

    The SDK ignores an empty key but treats "   " as a real one, which would stop it
    from trying other credentials (such as `ant auth login`). Every entry point that
    builds a real Anthropic client calls this first, so it does not depend on the SDK.
    """
    if not os.getenv("ANTHROPIC_API_KEY", "").strip():
        os.environ.pop("ANTHROPIC_API_KEY", None)


def load_settings() -> Settings:
    load_dotenv()
    normalize_anthropic_api_key()
    allowed = os.getenv("ALLOWED_LINE_USER_IDS", "")
    return Settings(
        line_channel_secret=_required("LINE_CHANNEL_SECRET"),
        line_channel_access_token=_required("LINE_CHANNEL_ACCESS_TOKEN"),
        allowed_line_user_ids=frozenset(u.strip() for u in allowed.split(",") if u.strip()),
        db_path=_optional("FLOWMIND_DB_PATH", "flowmind.db"),
        google_token_path=_optional("GOOGLE_TOKEN_PATH", "token.json"),
        google_calendar_id=_optional("GOOGLE_CALENDAR_ID", "primary"),
        claude_model=_optional("CLAUDE_MODEL", "claude-haiku-5-5"),
        claude_effort=_optional("CLAUDE_EFFORT", "medium"),
    )
