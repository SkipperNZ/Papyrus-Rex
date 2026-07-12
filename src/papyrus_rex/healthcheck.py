"""Healthcheck-ping (§10, M5): опциональный пинг в конце успешного run-once.
Тишина (отсутствие пинга) — сигнал алерта на стороне healthchecks.io и т.п.
Best-effort: ошибка пинга не должна валить прогон, только залогироваться."""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 10.0


async def ping(url: str) -> None:
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(url, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001 — пинг best-effort, не должен валить прогон
        logger.warning("healthcheck ping to %s failed: %s", url, exc)
