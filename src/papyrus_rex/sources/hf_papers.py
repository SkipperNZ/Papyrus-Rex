"""Hugging Face Daily Papers (§5.2): huggingface.co/api/daily_papers?date=YYYY-MM-DD.

Неофициальный, но стабильный endpoint. Даёт arXiv id, title, summary, upvotes —
заполняем arxiv_id для кросс-дедупа с источником arxiv (§5.8), upvotes/num_comments
в extra как сигнал.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from papyrus_rex.models import RawItem
from papyrus_rex.sources.base import BaseSource, FetchResult, SourceState, register

API_URL = "https://huggingface.co/api/daily_papers"
REQUEST_TIMEOUT = 30.0
USER_AGENT = "papyrus-rex/0.1"
REQUEST_DELAY_SECONDS = 0.5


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
        return await self._fetch_range(since, datetime.now(UTC))

    async def _fetch_range(self, since: datetime, until: datetime) -> FetchResult:
        """Разбито на отдельный метод с явной верхней границей — так тесты
        не зависят от реального wall-clock "сейчас"."""
        items: list[RawItem] = []
        day = since.date()

        async with httpx.AsyncClient() as client:
            while day <= until.date():
                entries = await self._fetch_day(client, day.isoformat())
                for entry in entries:
                    raw_item = _to_raw_item(self.name, entry)
                    if raw_item.published_at >= since:
                        items.append(raw_item)
                day += timedelta(days=1)
                if day <= until.date():
                    await asyncio.sleep(REQUEST_DELAY_SECONDS)

        return FetchResult(items=items, cursor=None)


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
