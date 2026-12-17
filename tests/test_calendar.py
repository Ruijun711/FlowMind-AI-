"""GoogleCalendar.insert against a fake Calendar API service (no network)."""

import httplib2
import pytest
from googleapiclient.errors import HttpError

from flowmind.calendar_client import DRAFT_PROPERTY, CalendarConflict, GoogleCalendar, event_id_for
from flowmind.models import EventDraft, ExtractionOutput

DRAFT_ID = "0123456789abcdef0123456789abcdef"
EVENT_ID = event_id_for(DRAFT_ID)


def draft():
    return EventDraft.from_output(ExtractionOutput(
        is_event=True, title="聚餐", start="2026-12-23T19:00", end="", all_day=False,
        location="公館", confidence="high", reason=""), "原文")


def http_error(status):
    return HttpError(httplib2.Response({"status": status}), b"{}")


class Call:
    def __init__(self, result):
        self.result = result

    def execute(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeEvents:
    def __init__(self, insert_result, get_result=None):
        self.insert_result, self.get_result = insert_result, get_result
        self.inserted_bodies, self.got = [], []

    def insert(self, calendarId, body):
        self.inserted_bodies.append((calendarId, body))
        return Call(self.insert_result)

    def get(self, calendarId, eventId):
        self.got.append((calendarId, eventId))
        return Call(self.get_result)


def calendar(monkeypatch, events):
    cal = GoogleCalendar("unused-token.json", "test-cal")
    service = type("Service", (), {"events": lambda self: events})()
    monkeypatch.setattr(cal, "_service", lambda: service)
    return cal


def owned(**extra):
    return {"htmlLink": "https://cal/existing",
            "extendedProperties": {"private": {DRAFT_PROPERTY: DRAFT_ID}}, **extra}


def test_event_id_is_valid_base32hex():
    assert set(EVENT_ID) <= set("0123456789abcdefghijklmnopqrstuv") and 5 <= len(EVENT_ID) <= 1024


def test_insert_sends_fixed_id_and_draft_marker(monkeypatch):
    events = FakeEvents({"htmlLink": "https://cal/new"})
    assert calendar(monkeypatch, events).insert(draft(), DRAFT_ID) == "https://cal/new"
    calendar_id, body = events.inserted_bodies[0]
    assert calendar_id == "test-cal" and body["id"] == EVENT_ID
    assert body["extendedProperties"]["private"][DRAFT_PROPERTY] == DRAFT_ID
    assert body["summary"] == "聚餐" and events.got == []


def test_existing_event_of_same_draft_is_reported_not_duplicated(monkeypatch):
    events = FakeEvents(http_error(409), owned())
    assert calendar(monkeypatch, events).insert(draft(), DRAFT_ID) == "https://cal/existing"
    assert events.got == [("test-cal", EVENT_ID)] and len(events.inserted_bodies) == 1


@pytest.mark.parametrize("existing", [
    owned(status="cancelled"),
    {"htmlLink": "x", "extendedProperties": {"private": {DRAFT_PROPERTY: "someone-else"}}},
    {"htmlLink": "x"},
], ids=["deleted", "other_draft", "no_marker"])
def test_unverifiable_existing_event_raises_conflict(monkeypatch, existing):
    with pytest.raises(CalendarConflict):
        calendar(monkeypatch, FakeEvents(http_error(409), existing)).insert(draft(), DRAFT_ID)


def test_other_http_errors_propagate(monkeypatch):
    events = FakeEvents(http_error(503))
    with pytest.raises(HttpError):
        calendar(monkeypatch, events).insert(draft(), DRAFT_ID)
    assert events.got == []


@pytest.mark.parametrize("get_error", [http_error(404), http_error(410), http_error(503), TimeoutError()],
                         ids=["404", "410", "503", "timeout"])
def test_lookup_failure_after_409_is_never_success(monkeypatch, get_error):
    """Codex M3: if the existing event cannot be read back, the outcome stays unknown."""
    events = FakeEvents(http_error(409), get_error)
    with pytest.raises(type(get_error)) as info:  # the lookup error itself, never a result
        calendar(monkeypatch, events).insert(draft(), DRAFT_ID)
    assert info.value is get_error and not isinstance(info.value, CalendarConflict)
