"""arXiv source (§5.1): http://export.arxiv.org/api/query, Atom, feedparser."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime

import feedparser
import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from papyrus_rex.models import RawItem
from papyrus_rex.sources.base import BaseSource, FetchResult, SourceState, register

ARXIV_API_URL = "https://export.arxiv.org/api/query"
PAGE_SIZE = 100
RATE_LIMIT_SECONDS = 3.0
REQUEST_TIMEOUT = 30.0
USER_AGENT = "papyrus-rex/0.1"
MAX_PAGES_PER_FETCH = 5

_VERSION_SUFFIX_RE = re.compile(r"v\d+$")


def strip_version(arxiv_id: str) -> str:
    return _VERSION_SUFFIX_RE.sub("", arxiv_id)


@register
class ArxivSource(BaseSource):
    name = "arxiv"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _fetch_page(self, client: httpx.AsyncClient, query: str, start: int) -> str:
        params = {
            "search_query": query,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "start": start,
            "max_results": PAGE_SIZE,
        }
        resp = await client.get(
            ARXIV_API_URL,
            params=params,
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
        return resp.text

    async def fetch(self, since: datetime, state: SourceState) -> FetchResult:
        query = self.cfg["query"]
        items: list[RawItem] = []
        start = 0
        pages_fetched = 0

        cursor = _load_cursor(state.cursor, query)
        if cursor:
            since = datetime.fromisoformat(cursor["since"])
            start = cursor["next_start"]

        async with httpx.AsyncClient() as client:
            while True:
                try:
                    xml = await self._fetch_page(client, query, start)
                except Exception as exc:  # preserve completed pages for the next run
                    return FetchResult(
                        items=items,
                        cursor=_dump_cursor(query, since, start),
                        complete=False,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                entries = feedparser.parse(xml).entries
                if not entries:
                    break

                reached_since = False
                for entry in entries:
                    published_at = _entry_published_at(entry)
                    if published_at < since:
                        reached_since = True
                        break
                    items.append(_to_raw_item(self.name, entry, published_at))

                if reached_since or len(entries) < PAGE_SIZE:
                    break
                pages_fetched += 1
                start += PAGE_SIZE
                if pages_fetched >= MAX_PAGES_PER_FETCH:
                    return FetchResult(
                        items=items,
                        cursor=_dump_cursor(query, since, start),
                        complete=False,
                    )
                await asyncio.sleep(RATE_LIMIT_SECONDS)

        return FetchResult(items=items, cursor=None)


def _load_cursor(value: str | None, query: str) -> dict | None:
    if not value:
        return None
    try:
        cursor = json.loads(value)
    except (TypeError, ValueError):
        return None
    if cursor.get("kind") != "arxiv_backfill" or cursor.get("query") != query:
        return None
    return cursor


def _dump_cursor(query: str, since: datetime, next_start: int) -> str:
    return json.dumps(
        {
            "kind": "arxiv_backfill",
            "query": query,
            "since": since.isoformat(),
            "next_start": next_start,
        },
        separators=(",", ":"),
    )


def _entry_published_at(entry) -> datetime:
    return datetime(*entry.published_parsed[:6], tzinfo=UTC)


def _to_raw_item(source_name: str, entry, published_at: datetime) -> RawItem:
    external_id = strip_version(entry.id.rsplit("/", 1)[-1])
    categories = [tag["term"] for tag in entry.get("tags", [])]
    authors = [author.get("name") for author in entry.get("authors", []) if author.get("name")]
    return RawItem(
        source=source_name,
        external_id=external_id,
        url=entry.link,
        title=" ".join(entry.title.split()),
        abstract=entry.get("summary"),
        published_at=published_at,
        extra={"categories": categories, "authors": authors},
    )
