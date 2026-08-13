"""Отправка в Telegram: только sendMessage (Bot API), без polling.
Лимит — не чаще одного сообщения в секунду на чат, retry учитывает retry_after."""

from __future__ import annotations

import asyncio
import time

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

API_BASE = "https://api.telegram.org"
REQUEST_TIMEOUT = 30.0
MIN_INTERVAL_SECONDS = 1.05
MAX_RATE_LIMIT_ATTEMPTS = 3


class TelegramSendError(Exception):
    """sendMessage не удался после retry."""


class TelegramSender:
    def __init__(self, bot_token: str) -> None:
        self._bot_token = bot_token
        self._last_sent_at: dict[str, float] = {}

    async def _throttle(self, chat_id: str) -> None:
        last = self._last_sent_at.get(chat_id)
        if last is not None:
            elapsed = time.monotonic() - last
            if elapsed < MIN_INTERVAL_SECONDS:
                await asyncio.sleep(MIN_INTERVAL_SECONDS - elapsed)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _post(self, client: httpx.AsyncClient, chat_id: str, text: str) -> httpx.Response:
        return await client.post(
            f"{API_BASE}/bot{self._bot_token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=REQUEST_TIMEOUT,
        )

    async def send(self, chat_id: str, text: str) -> int:
        """Отправить один текстовый чанк (<=4096 симв. — разбивает вызывающий
        код через tg.format.split_message). Возвращает message_id."""
        async with httpx.AsyncClient() as client:
            resp = None
            for _attempt in range(MAX_RATE_LIMIT_ATTEMPTS):
                await self._throttle(chat_id)
                resp = await self._post(client, chat_id, text)
                if resp.status_code != 429:
                    break
                retry_after = resp.json().get("parameters", {}).get("retry_after", 3)
                await asyncio.sleep(retry_after)
            else:
                raise TelegramSendError(
                    f"sendMessage got 429 {MAX_RATE_LIMIT_ATTEMPTS} times in a row"
                )

            self._last_sent_at[chat_id] = time.monotonic()
            data = resp.json()
            if not data.get("ok"):
                raise TelegramSendError(f"sendMessage failed: {data}")

            return data["result"]["message_id"]
