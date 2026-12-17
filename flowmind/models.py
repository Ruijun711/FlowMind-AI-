"""Event data structures and validation of the model's output."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

TZ_NAME = "Asia/Taipei"
TAIPEI = ZoneInfo(TZ_NAME)
WEEKDAYS_ZH = "一二三四五六日"
DEFAULT_DURATION = timedelta(hours=1)


class ExtractionOutput(BaseModel):
    """Schema Claude must fill (structured output)."""

    is_event: bool = Field(description="訊息是否包含一個可放進行事曆的行程或期限")
    title: str = Field(description="簡短行程標題（繁體中文，20 字內）；不是行程時為空字串")
    start: str = Field(description="開始時間：有時間用 YYYY-MM-DDTHH:MM，全天用 YYYY-MM-DD；不是行程時為空字串")
    end: str = Field(description="結束時間，格式同 start；訊息沒寫結束時間時為空字串")
    all_day: bool = Field(description="只有日期、沒有具體時間時為 true")
    location: str = Field(description="地點；沒有時為空字串")
    confidence: Literal["high", "medium", "low"] = Field(description="對日期時間判斷的信心")
    reason: str = Field(description="一句話說明判斷依據")


@dataclass
class EventDraft:
    title: str
    start: str  # ISO: datetime with offset, or YYYY-MM-DD when all_day
    end: str
    all_day: bool
    location: str
    confidence: str
    source_text: str
    end_adjusted: bool = False  # model's end was not after start; replaced by the default hour

    # ---- construction -------------------------------------------------
    @classmethod
    def from_output(cls, out: ExtractionOutput, source_text: str) -> "EventDraft | None":
        """Validate Claude's output. Returns None when there is no usable event."""
        if not out.is_event or not out.start.strip():
            return None
        title = out.title.strip() or "未命名行程"
        try:
            if out.all_day:
                start_d = _parse_date(out.start)
                end_d = _parse_date(out.end) if out.end.strip() else start_d
                if end_d < start_d:
                    end_d = start_d
                # Google Calendar all-day end date is exclusive.
                return cls(title, start_d.isoformat(), (end_d + timedelta(days=1)).isoformat(),
                           True, out.location.strip(), out.confidence, source_text)
            start_dt = _parse_datetime(out.start)
            end_dt = _parse_datetime(out.end) if out.end.strip() else start_dt + DEFAULT_DURATION
            end_adjusted = end_dt <= start_dt
            if end_adjusted:
                end_dt = start_dt + DEFAULT_DURATION
        except ValueError:
            return None
        return cls(title, start_dt.isoformat(), end_dt.isoformat(), False,
                   out.location.strip(), out.confidence, source_text, end_adjusted)

    # ---- serialisation ------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "EventDraft":
        return cls(**data)

    def to_google_event(self) -> dict:
        body: dict = {
            "summary": self.title,
            "description": f"由 FlowMind 從 LINE 訊息建立\n\n原文：\n{self.source_text}",
        }
        if self.location:
            body["location"] = self.location
        if self.all_day:
            body["start"] = {"date": self.start}
            body["end"] = {"date": self.end}
        else:
            body["start"] = {"dateTime": self.start, "timeZone": TZ_NAME}
            body["end"] = {"dateTime": self.end, "timeZone": TZ_NAME}
        return body

    # ---- display ------------------------------------------------------
    def when_text(self, today: date | None = None) -> str:
        """Display text. Dates outside today's year show the year (e.g. 2027/1/8)."""
        if self.all_day:
            s = date.fromisoformat(self.start)
            last = date.fromisoformat(self.end) - timedelta(days=1)
            text = _fmt_day(s, today)
            if last != s:
                text += f" – {_fmt_day(last, today)}"
            return text + " 全天"
        s = datetime.fromisoformat(self.start)
        e = datetime.fromisoformat(self.end)
        if s.date() == e.date():
            return f"{_fmt_day(s.date(), today)} {s:%H:%M}–{e:%H:%M}"
        return f"{_fmt_day(s.date(), today)} {s:%H:%M} – {_fmt_day(e.date(), today)} {e:%H:%M}"


def _fmt_day(d: date, today: date | None = None) -> str:
    year = f"{d.year}/" if today is not None and d.year != today.year else ""
    return f"{year}{d.month}/{d.day}（{WEEKDAYS_ZH[d.weekday()]}）"


def _parse_date(value: str) -> date:
    return date.fromisoformat(value.strip()[:10])


def _parse_datetime(value: str) -> datetime:
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TAIPEI)
    return dt.astimezone(TAIPEI)
