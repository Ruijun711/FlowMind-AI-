"""LINE message builders (text and Flex confirmation card)."""

from __future__ import annotations

from datetime import date

from .models import EventDraft

CONFIDENCE_NOTE = {"medium": "⚠️ 時間有些不確定，請再確認", "low": "⚠️ 時間很不確定，請仔細確認"}
END_ADJUSTED_NOTE = "⚠️ 結束時間不晚於開始時間，已先改成一小時，請確認結束時間"


def text(message: str) -> dict:
    return {"type": "text", "text": message[:5000]}


def _line(content: str, **extra) -> dict:
    return {"type": "text", "text": content, "wrap": True, **extra}


def confirm_card(draft_id: str, draft: EventDraft, today: date | None = None) -> dict:
    when = draft.when_text(today)
    body = [
        _line("📅 偵測到新行程", weight="bold", color="#1DB446", size="sm"),
        _line(draft.title, weight="bold", size="lg"),
        _line(f"🕐 {when}", size="sm"),
    ]
    if draft.location:
        body.append(_line(f"📍 {draft.location}", size="sm"))
    notes = [CONFIDENCE_NOTE.get(draft.confidence), END_ADJUSTED_NOTE if draft.end_adjusted else None]
    for note in filter(None, notes):
        body.append(_line(note, size="xs", color="#D97706"))
    return {
        "type": "flex",
        "altText": f"偵測到行程：{draft.title}（{when}）"[:400],
        "contents": {
            "type": "bubble",
            "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
            "footer": {
                "type": "box",
                "layout": "horizontal",
                "spacing": "sm",
                "contents": [
                    _button("✅ 加入日曆", f"action=confirm&id={draft_id}", "加入日曆", "primary"),
                    _button("❌ 忽略", f"action=ignore&id={draft_id}", "忽略", "secondary"),
                ],
            },
        },
    }


def _button(label: str, data: str, display: str, style: str) -> dict:
    return {
        "type": "button",
        "style": style,
        "height": "sm",
        "action": {"type": "postback", "label": label, "data": data, "displayText": display},
    }
