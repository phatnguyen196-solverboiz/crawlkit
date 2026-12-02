"""Alerts. Telegram if TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID are set, otherwise log only."""
from __future__ import annotations

import logging
import os

import httpx

log = logging.getLogger("crawlkit.notify")


def notify(text: str) -> bool:
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        log.info("notify (no channel configured): %s", text)
        return False
    try:
        r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                       json={"chat_id": chat, "text": text[:4000]}, timeout=10)
        return r.status_code == 200
    except httpx.HTTPError as e:
        log.warning("telegram notify failed: %s", e)
        return False
