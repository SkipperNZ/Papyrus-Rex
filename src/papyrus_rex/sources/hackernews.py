"""Hacker News (§5.3): HN Algolia search_by_date, несколько query на тему, merge.

Порог по points НЕ применяется здесь — это дело keyword-префильтра (§6),
конфиг `min_points` источник только пробрасывает дальше как сигнал в extra.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from papyrus_rex.models import RawItem
from papyrus_rex.sources.base import BaseSource, FetchResult, SourceState, register

API_URL = "https://hn.algolia.com/api/v1/search_by_date"
HITS_PER_PAGE = 100
REQUEST_TIMEOUT = 30.0
USER_AGENT = "papyrus-rex/0.1"
PAGE_DELAY_SECONDS = 0.3


@register
class HackerNewsSource(BaseSource):
    name = "hackernews"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _fetch_page(
        self, client: httpx.AsyncClient, query: str, since_ts: int, page: int
    ) -> dict:
        resp = await client.get(
            API_URL,
            params={
                "tags": "story",
                "query": query,
                "numericFilters": f"created_at_i>{since_ts}",
                "hitsPerPage": HITS_PER_PAGE,
                "page": page,
            },
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        return resp.json()

    async def fetch(self, since: datetime, state: SourceState) -> FetchResult:
        queries: list[str] = self.cfg["queries"]
        since_ts = int(since.timestamp())
        by_id: dict[str, RawItem] = {}

        async with httpx.AsyncClient() as client:
            for query in queries:
                page = 0
                while True:
                    result = await self._fetch_page(client, query, since_ts, page)
                    hits = result.get("hits", [])
                    for hit in hits:
                        raw_item = _to_raw_item(self.name, hit)
                        by_id[raw_item.external_id] = raw_item

                    page += 1
                    if page >= result.get("nbPages", 0) or not hits:
                        break
                    await asyncio.sleep(PAGE_DELAY_SECONDS)

        return FetchResult(items=list(by_id.values()), cursor=None)


def _to_raw_item(source_name: str, hit: dict) -> RawItem:
    object_id = hit["objectID"]
    discussion_url = f"https://news.ycombinator.com/item?id={object_id}"
    story_url = hit.get("url")
    return RawItem(
        source=source_name,
        external_id=object_id,
        url=story_url or discussion_url,
        title=hit["title"],
        abstract=hit.get("story_text"),
        published_at=datetime.fromtimestamp(hit["created_at_i"], tz=UTC),
        extra={
            "points": hit.get("points", 0),
            "num_comments": hit.get("num_comments", 0),
            "story_url": story_url,
            "hn_discussion_url": discussion_url,
        },
    )
