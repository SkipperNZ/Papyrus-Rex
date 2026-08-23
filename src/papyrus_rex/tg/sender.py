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
    async def _post(
        self,
        client: httpx.AsyncClient,
        chat_id: str,
        text: str,
        options: dict | None = None,
    ) -> httpx.Response:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if options:
            payload.update(options)
            if options.get("parse_mode") is None:
                payload.pop("parse_mode", None)
        return await client.post(
            f"{API_BASE}/bot{self._bot_token}/sendMessage",
            json=payload,
            timeout=REQUEST_TIMEOUT,
        )

    async def send(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        message_thread_id: int | None = None,
        parse_mode: str | None = "HTML",
    ) -> int:
        """Отправить один текстовый чанк (<=4096 симв. — разбивает вызывающий
        код через tg.format.split_message). Возвращает message_id."""
        chat_key = str(chat_id)
        options: dict = {}
        if reply_to_message_id is not None:
            options["reply_parameters"] = {
                "message_id": reply_to_message_id,
                "allow_sending_without_reply": True,
            }
        if message_thread_id is not None:
            options["message_thread_id"] = message_thread_id
        if parse_mode != "HTML":
            options["parse_mode"] = parse_mode

        async with httpx.AsyncClient() as client:
            resp = None
            for _attempt in range(MAX_RATE_LIMIT_ATTEMPTS):
                await self._throttle(chat_key)
                if options:
                    resp = await self._post(client, chat_key, text, options)
                else:
                    resp = await self._post(client, chat_key, text)
                if resp.status_code != 429:
                    break
                retry_after = resp.json().get("parameters", {}).get("retry_after", 3)
                await asyncio.sleep(retry_after)
            else:
                raise TelegramSendError(
                    f"sendMessage got 429 {MAX_RATE_LIMIT_ATTEMPTS} times in a row"
                )

            self._last_sent_at[chat_key] = time.monotonic()
            data = resp.json()
            if not data.get("ok"):
                raise TelegramSendError(f"sendMessage failed: {data}")

            return data["result"]["message_id"]

    async def send_chat_action(self, chat_id: str | int, action: str = "typing") -> None:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{API_BASE}/bot{self._bot_token}/sendChatAction",
                json={"chat_id": chat_id, "action": action},
                timeout=REQUEST_TIMEOUT,
            )
        data = response.json()
        if not data.get("ok"):
            raise TelegramSendError(f"sendChatAction failed: {data}")
