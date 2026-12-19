"""LINE webhook: message -> Claude -> confirmation card -> Google Calendar."""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime
from typing import Callable, Protocol
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from . import cards
from .calendar_client import CalendarConflict
from .extractor import ExtractResult
from .line_api import verify_signature
from .models import TAIPEI, EventDraft
from .store import CONFIRMED, IGNORED, INSERTING, PENDING, WRITE_VERSION, DraftStore

log = logging.getLogger(__name__)

MSG_NO_EVENT = "沒有在這則訊息裡找到行程。可以再轉傳一次，或補上日期和時間。"
MSG_ERROR = "暫時無法辨識，請稍後再試一次。"
MSG_TEXT_ONLY = "目前只支援文字訊息，請轉傳文字內容。"
MSG_BAD_DATE = "這則訊息看起來有行程，但日期或時間無法辨識。請補上明確的日期和時間，再傳一次。"
MSG_CALENDAR_UNKNOWN = ("寫入 Google 日曆失敗或沒有回應，無法確定是否已經寫入。"
                        "請先到日曆查看；沒有這筆行程時，再按一次「加入日曆」。")
MSG_ADDED_AFTER_IGNORE = ("先前按下的「加入日曆」已在 Google 日曆建立這筆行程，但你之後選了忽略。"
                          "請到日曆查看，不需要的話直接刪除。")
MSG_IN_PROGRESS = ("這筆行程正在加入日曆，請稍候。"
                   "若幾分鐘後仍沒有結果，請先查看日曆；沒有這筆行程時，再按一次「加入日曆」。")
MSG_LEGACY_DRAFT = ("這張卡片是更新前建立的，為避免重複新增，不會自動加入日曆。"
                    "請先查看 Google 日曆，需要的話重新轉傳訊息。")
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
    # The tunnel makes this server public: expose only /callback and /healthz, no API docs.
    app = FastAPI(title="FlowMind", docs_url=None, redoc_url=None, openapi_url=None)

    def reply(token: str | None, *messages: dict) -> bool:
        if not token:
            return False
        try:
            line.reply(token, list(messages))
            return True
        except Exception as e:  # a failed reply must not crash the worker
            log.error("LINE reply failed: %s", _safe_error(e))
            return False

    def handle_text(user_id: str, token: str, text: str, line_timestamp_ms: int | None) -> None:
        started = time.perf_counter()
        try:
            result = extractor.extract(text, clock())
        except Exception as e:
            log.error("extraction failed: %s", _safe_error(e))
            result = None
        extract_ms = round((time.perf_counter() - started) * 1000)
        if result is None:
            outcome, message = "error", cards.text(MSG_ERROR)
        elif result.failed:
            outcome, message = "failed", cards.text(MSG_ERROR)
        elif result.draft is None and result.claimed_event:  # unusable date is not "no event"
            outcome, message = "bad_date", cards.text(MSG_BAD_DATE)
        elif result.draft is None:
            outcome, message = "no_event", cards.text(MSG_NO_EVENT)
        else:
            draft_id = store.create(user_id, result.draft)
            outcome = "card"
            message = cards.confirm_card(draft_id, result.draft, today=clock().date())
        reply_ok = reply(token, message)
        # FM-06 timing: durations and outcome only, never message text, user id or tokens.
        since_line = (round(clock().timestamp() * 1000) - line_timestamp_ms
                      if isinstance(line_timestamp_ms, int) else None)
        log.info("timing kind=text outcome=%s extract_ms=%d reply_ok=%s line_to_reply_ms=%s",
                 outcome, extract_ms, reply_ok, since_line)

    def handle_confirm(user_id: str, token: str, draft_id: str) -> None:
        # While a lease is valid only its holder calls Google, and a failing attempt cannot undo
        # another attempt's success. After a lease expires a new attempt may start while the old
        # request is still running in Google; the fixed event id then limits, not rules out, duplicates.
        attempt_id = uuid.uuid4().hex
        if not store.claim_insert(draft_id, user_id, attempt_id):
            reply(token, cards.text(_not_pending_message(store, draft_id, user_id)))
            return
        stored = store.get(draft_id)
        try:
            link = calendar.insert(stored.draft, draft_id)
        except Exception as e:
            conflict = isinstance(e, CalendarConflict)
            log.error("calendar insert failed: %s", _safe_error(e))
            if store.release_insert(draft_id, attempt_id) or store.get(draft_id).status == PENDING:
                reply(token, cards.text(MSG_CALENDAR_CONFLICT if conflict else MSG_CALENDAR_UNKNOWN))
            else:  # another attempt took over or finished: report the current state instead
                reply(token, cards.text(_not_pending_message(store, draft_id, user_id)))
            return
        if store.finish_insert(draft_id, link) == IGNORED:
            reply(token, cards.text(_added_after_ignore(store.get(draft_id))))
            return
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
                handle_text(user_id, token, message.get("text", ""), event.get("timestamp"))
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


def _safe_error(e: Exception) -> str:
    """Error type and HTTP status only: exception text may echo messages, ids or tokens."""
    status = getattr(getattr(e, "resp", None), "status", None) or getattr(
        getattr(e, "response", None), "status_code", None)
    if isinstance(status, int) and not isinstance(status, bool):
        code = status
    elif isinstance(status, str) and len(status) == 3 and status.isascii() and status.isdigit():
        code = int(status)
    else:
        code = None  # floats, other objects: never formatted into the log
    return type(e).__name__ + (f" status={code}" if code is not None and 100 <= code <= 599 else "")


def _added_after_ignore(stored) -> str:
    return MSG_ADDED_AFTER_IGNORE + (f"\n{stored.calendar_link}" if stored.calendar_link else "")


def _not_pending_message(store: DraftStore, draft_id: str, user_id: str) -> str:
    stored = store.get(draft_id)
    if stored is None or stored.user_id != user_id:
        return "找不到這筆行程，請重新轉傳訊息。"
    if stored.write_version < WRITE_VERSION and stored.status != IGNORED and not (
            stored.status == CONFIRMED and stored.calendar_link):
        return MSG_LEGACY_DRAFT
    if stored.status == INSERTING:
        return MSG_IN_PROGRESS
    if stored.status == CONFIRMED:
        return "這筆行程已經加入日曆了。"
    if stored.status == IGNORED and stored.calendar_written:
        return _added_after_ignore(stored)
    if stored.status == IGNORED:
        return "這筆行程已經忽略了，如需加入請重新轉傳訊息。"
    return "這筆行程目前無法處理，請重新轉傳訊息。"
