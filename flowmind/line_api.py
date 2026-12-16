"""Minimal LINE Messaging API helpers: webhook signature check and reply."""

from __future__ import annotations

import base64
import hashlib
import hmac

import httpx

REPLY_URL = "https://api.line.me/v2/bot/message/reply"


def verify_signature(body: bytes, signature: str | None, channel_secret: str) -> bool:
    """x-line-signature = base64(HMAC-SHA256(channel_secret, raw body))."""
    if not signature:
        return False
    digest = hmac.new(channel_secret.encode("utf-8"), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode("ascii"), signature)


class LineClient:
    def __init__(self, access_token: str, http: httpx.Client | None = None) -> None:
        self.access_token = access_token
        self.http = http or httpx.Client(timeout=10)

    def reply(self, reply_token: str, messages: list[dict]) -> None:
        resp = self.http.post(
            REPLY_URL,
            headers={"Authorization": f"Bearer {self.access_token}"},
            json={"replyToken": reply_token, "messages": messages[:5]},
        )
        resp.raise_for_status()
