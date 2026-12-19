import pytest

from flowmind import config

KEYS = ["LINE_CHANNEL_SECRET", "LINE_CHANNEL_ACCESS_TOKEN", "ALLOWED_LINE_USER_IDS",
        "FLOWMIND_DB_PATH", "GOOGLE_TOKEN_PATH", "GOOGLE_CALENDAR_ID",
        "CLAUDE_MODEL", "CLAUDE_EFFORT", "ANTHROPIC_API_KEY"]


@pytest.fixture
def env(monkeypatch):
    # Never read a real .env from the working directory.
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "s3cret")
    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", "t0ken")
    return monkeypatch


DEFAULTS = {"db_path": "flowmind.db", "google_token_path": "token.json",
            "google_calendar_id": "primary", "claude_model": "claude-opus-5-5",
            "claude_effort": "medium"}
NAMES = {"db_path": "FLOWMIND_DB_PATH", "google_token_path": "GOOGLE_TOKEN_PATH",
         "google_calendar_id": "GOOGLE_CALENDAR_ID", "claude_model": "CLAUDE_MODEL",
         "claude_effort": "CLAUDE_EFFORT"}


@pytest.mark.parametrize("field", list(DEFAULTS))
@pytest.mark.parametrize("raw", [None, "", "   ", "\t"])
def test_blank_optional_setting_uses_default(env, field, raw):
    if raw is not None:
        env.setenv(NAMES[field], raw)
    assert getattr(config.load_settings(), field) == DEFAULTS[field]


def test_filled_settings_are_used_and_trimmed(env):
    env.setenv("CLAUDE_MODEL", " claude-haiku-5-5 ")
    env.setenv("CLAUDE_EFFORT", "low")
    env.setenv("GOOGLE_CALENDAR_ID", "test@group.calendar.google.com")
    env.setenv("ALLOWED_LINE_USER_IDS", " U1 , ,U2 ")
    s = config.load_settings()
    assert (s.claude_model, s.claude_effort) == ("claude-haiku-5-5", "low")
    assert s.google_calendar_id == "test@group.calendar.google.com"
    assert s.allowed_line_user_ids == {"U1", "U2"}
    assert (s.line_channel_secret, s.line_channel_access_token) == ("s3cret", "t0ken")


@pytest.mark.parametrize("name", ["LINE_CHANNEL_SECRET", "LINE_CHANNEL_ACCESS_TOKEN"])
@pytest.mark.parametrize("raw", [None, "", "  "])
def test_blank_line_secret_refuses_to_start(env, name, raw):
    # An empty channel secret would let anyone forge a valid webhook signature.
    if raw is None:
        env.delenv(name)
    else:
        env.setenv(name, raw)
    with pytest.raises(config.MissingSetting, match=name):
        config.load_settings()


def test_missing_setting_message_never_contains_other_values(env):
    env.setenv("LINE_CHANNEL_SECRET", "")
    with pytest.raises(config.MissingSetting) as info:
        config.load_settings()
    assert "t0ken" not in str(info.value)


def test_blank_api_key_is_removed_so_sdk_can_use_other_credentials(env):
    env.setenv("ANTHROPIC_API_KEY", "  ")
    config.load_settings()
    assert "ANTHROPIC_API_KEY" not in config.os.environ


def test_filled_api_key_is_kept(env):
    env.setenv("ANTHROPIC_API_KEY", "sk-test")
    config.load_settings()
    assert config.os.environ["ANTHROPIC_API_KEY"] == "sk-test"
