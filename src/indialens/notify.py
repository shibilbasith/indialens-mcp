"""Optional Telegram notifications for price alerts (the Telegram Bot API is free)."""

from __future__ import annotations

from collections.abc import Callable

import httpx


def telegram_notifier(client: httpx.Client, token: str | None, chat_id: str | None) -> Callable[[str], None] | None:
    if not (token and chat_id):
        return None

    def send(message: str) -> None:
        resp = client.post(f"https://api.telegram.org/bot{token}/sendMessage",
                           json={"chat_id": chat_id, "text": message})
        resp.raise_for_status()

    return send
