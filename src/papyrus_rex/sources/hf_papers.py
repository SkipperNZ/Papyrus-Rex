"""Hugging Face Daily Papers (§5.2): huggingface.co/api/daily_papers?date=YYYY-MM-DD.

Неофициальный, но стабильный endpoint. Даёт arXiv id, title, summary, upvotes —
заполняем arxiv_id для кросс-дедупа с источником arxiv (§5.8), upvotes/num_comments
в extra как сигнал.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from papyrus_rex.models import RawItem
from papyrus_rex.sources.base import BaseSource, FetchResult, SourceState, register

API_URL = "https://huggingface.co/api/daily_papers"
REQUEST_TIMEOUT = 30.0
USER_AGENT = "papyrus-rex/0.1"
REQUEST_DELAY_SECONDS = 0.5
MAX_DAYS_PER_FETCH = 30


@register
class HfPapersSource(BaseSource):
    name = "hf_papers"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _fetch_day(self, client: httpx.AsyncClient, date: str) -> list[dict]:
        resp = await client.get(
            API_URL,
            params={"date": date},
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        return resp.json()

    async def fetch(self, since: datetime, state: SourceState) -> FetchResult:
        return await self._fetch_range(since, datetime.now(UTC), state)

    async def _fetch_range(
        self, since: datetime, until: datetime, state: SourceState | None = None
    ) -> FetchResult:
        """Разбито на отдельный метод с явной верхней границей — так тесты
        не зависят от реального wall-clock "сейчас"."""
        items: list[RawItem] = []
        day = since.date()
        days_fetched = 0
        batching_enabled = state is not None

        cursor = _load_cursor(state.cursor if state else None)
        if cursor:
            since = datetime.fromisoformat(cursor["since"])
            day = datetime.fromisoformat(cursor["next_day"]).date()

        async with httpx.AsyncClient() as client:
            while day <= until.date():
                try:
                    entries = await self._fetch_day(client, day.isoformat())
                except Exception as exc:  # preserve completed days for the next run
                    return FetchResult(
                        items=items,
                        cursor=_dump_cursor(since, day),
                        complete=False,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                for entry in entries:
                    raw_item = _to_raw_item(self.name, entry)
                    if raw_item.published_at >= since:
                        items.append(raw_item)
                day += timedelta(days=1)
                days_fetched += 1
                if batching_enabled and day <= until.date() and days_fetched >= MAX_DAYS_PER_FETCH:
                    return FetchResult(
                        items=items,
                        cursor=_dump_cursor(since, day),
                        complete=False,
                    )
                if day <= until.date():
                    await asyncio.sleep(REQUEST_DELAY_SECONDS)

        return FetchResult(items=items, cursor=None)


def _load_cursor(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        cursor = json.loads(value)
    except (TypeError, ValueError):
        return None
    return cursor if cursor.get("kind") == "hf_backfill" else None


def _dump_cursor(since: datetime, next_day) -> str:
    return json.dumps(
        {
            "kind": "hf_backfill",
            "since": since.isoformat(),
            "next_day": next_day.isoformat(),
        },
        separators=(",", ":"),
    )


def _to_raw_item(source_name: str, entry: dict) -> RawItem:
    paper = entry["paper"]
    arxiv_id = paper["id"]
    published_at = datetime.fromisoformat(paper["publishedAt"].replace("Z", "+00:00"))
    return RawItem(
        source=source_name,
        external_id=arxiv_id,
        url=f"https://huggingface.co/papers/{arxiv_id}",
        title=paper["title"],
        abstract=paper.get("summary"),
        published_at=published_at,
        extra={
            "upvotes": paper.get("upvotes", 0),
            "num_comments": entry.get("numComments", 0),
        },
    )
