"""LINE webhook: message -> Claude -> confirmation card -> Google Calendar."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Callable, Protocol
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from . import cards
from .calendar_client import CalendarConflict
from .extractor import ExtractResult
from .line_api import verify_signature
from .models import TAIPEI, EventDraft
from .store import CONFIRMED, IGNORED, PENDING, DraftStore

log = logging.getLogger(__name__)

MSG_NO_EVENT = "沒有在這則訊息裡找到行程。可以再轉傳一次，或補上日期和時間。"
MSG_ERROR = "暫時無法辨識，請稍後再試一次。"
MSG_TEXT_ONLY = "目前只支援文字訊息，請轉傳文字內容。"
MSG_CALENDAR_UNKNOWN = ("寫入 Google 日曆失敗或沒有回應，無法確定是否已經寫入。"
                        "請先到日曆查看；再按一次「加入日曆」不會重複新增。")
MSG_CALENDAR_CONFLICT = ("Google 日曆裡這筆行程已被刪除或無法核對，所以沒有再次新增。"
                         "請到日曆確認，需要的話重新轉傳訊息。")


class Extractor(Protocol):
    def extract(self, text: str, now: datetime) -> ExtractResult: ...


class Replier(Protocol):
    def reply(self, reply_token: str, messages: list[dict]) -> None: ...


class Calendar(Protocol):
    def insert(self, draft: EventDraft, draft_id: str) -> str:
        """Idempotent per draft_id. Raises CalendarConflict if the id is taken by a
        deleted or foreign event; any other exception means the outcome is unknown."""
        ...


def create_app(
    *,
    channel_secret: str,
    allowed_user_ids: frozenset[str],
    extractor: Extractor,
    line: Replier,
    calendar: Calendar,
    store: DraftStore,
    clock: Callable[[], datetime] = lambda: datetime.now(TAIPEI),
) -> FastAPI:
    app = FastAPI(title="FlowMind")

    def reply(token: str | None, *messages: dict) -> None:
        if not token:
            return
        try:
            line.reply(token, list(messages))
        except Exception:  # a failed reply must not crash the worker
            log.exception("LINE reply failed")

    def handle_text(user_id: str, token: str, text: str) -> None:
        try:
            result = extractor.extract(text, clock())
        except Exception:
            log.exception("extraction failed")
            reply(token, cards.text(MSG_ERROR))
            return
        if result.failed:
            reply(token, cards.text(MSG_ERROR))
            return
        if result.draft is None:
            reply(token, cards.text(MSG_NO_EVENT))
            return
        draft_id = store.create(user_id, result.draft)
        reply(token, cards.confirm_card(draft_id, result.draft, today=clock().date()))

    def handle_confirm(user_id: str, token: str, draft_id: str) -> None:
        if not store.transition(draft_id, user_id, PENDING, CONFIRMED):
            stored = store.get(draft_id)
            # Confirmed but no link saved: an earlier attempt stopped part-way. The insert is
            # idempotent (fixed event id), so finishing it cannot create a second event.
            unfinished = (stored is not None and stored.user_id == user_id
                          and stored.status == CONFIRMED and not stored.calendar_link)
            if not unfinished:
                reply(token, cards.text(_not_pending_message(store, draft_id, user_id)))
                return
        stored = store.get(draft_id)
        try:
            link = calendar.insert(stored.draft, draft_id)
        except CalendarConflict:
            log.exception("calendar event id taken by an event we cannot verify")
            store.transition(draft_id, user_id, CONFIRMED, PENDING)
            reply(token, cards.text(MSG_CALENDAR_CONFLICT))
            return
        except Exception:
            log.exception("calendar insert failed")
            store.transition(draft_id, user_id, CONFIRMED, PENDING)  # allow retry
            reply(token, cards.text(MSG_CALENDAR_UNKNOWN))
            return
        store.set_link(draft_id, link)
        msg = f"✅ 已加入日曆：{stored.draft.title}\n🕐 {stored.draft.when_text(clock().date())}"
        reply(token, cards.text(msg + (f"\n{link}" if link else "")))

    def handle_ignore(user_id: str, token: str, draft_id: str) -> None:
        if store.transition(draft_id, user_id, PENDING, IGNORED):
            reply(token, cards.text("已忽略這筆行程。"))
        else:
            reply(token, cards.text(_not_pending_message(store, draft_id, user_id)))

    def handle_event(event: dict) -> None:
        source = event.get("source") or {}
        token = event.get("replyToken")
        if source.get("type") != "user":
            return  # v0.1: one-to-one chats only
        user_id = source.get("userId", "")
        if user_id not in allowed_user_ids:
            if event.get("type") in ("message", "postback"):
                reply(token, cards.text(
                    f"這個助理目前只開放測試帳號。\n你的 LINE 使用者 ID：{user_id}"))
            return

        etype = event.get("type")
        if etype == "message":
            message = event.get("message") or {}
            if message.get("type") == "text":
                handle_text(user_id, token, message.get("text", ""))
            else:
                reply(token, cards.text(MSG_TEXT_ONLY))
        elif etype == "postback":
            data = parse_qs((event.get("postback") or {}).get("data", ""))
            action = data.get("action", [""])[0]
            draft_id = data.get("id", [""])[0]
            if action == "confirm":
                handle_confirm(user_id, token, draft_id)
            elif action == "ignore":
                handle_ignore(user_id, token, draft_id)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.post("/callback")
    async def callback(request: Request, background: BackgroundTasks) -> dict:
        body = await request.body()
        if not verify_signature(body, request.headers.get("x-line-signature"), channel_secret):
            raise HTTPException(status_code=400, detail="invalid signature")
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid body")
        for event in payload.get("events", []):
            background.add_task(handle_event, event)  # answer LINE fast, work after
        return {"ok": True}

    return app


def _not_pending_message(store: DraftStore, draft_id: str, user_id: str) -> str:
    stored = store.get(draft_id)
    if stored is None or stored.user_id != user_id:
        return "找不到這筆行程，請重新轉傳訊息。"
    if stored.status == CONFIRMED:
        return "這筆行程已經加入日曆了。"
    if stored.status == IGNORED:
        return "這筆行程已經忽略了，如需加入請重新轉傳訊息。"
    return "這筆行程目前無法處理，請重新轉傳訊息。"
