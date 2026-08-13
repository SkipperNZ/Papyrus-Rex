"""RSS/Atom блоги (§5.4): feedparser + httpx, ETag/Last-Modified per feed,
список фидов per topic в config/feeds/<topic>.yaml. Для фидов с короткой
выжимкой (типичный WordPress-тизер) — докачка страницы и trafilatura.

Один упавший фид (таймаут, 5xx, redirect-петля) не должен губить остальные —
изоляция ошибок тут per-feed, а не только per-source (§4).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path

import feedparser
import httpx
import trafilatura
import yaml
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from papyrus_rex.models import RawItem
from papyrus_rex.sources.base import BaseSource, FetchResult, SourceState, register

REQUEST_TIMEOUT = 30.0
USER_AGENT = "papyrus-rex/0.1"
THIN_SUMMARY_THRESHOLD = 200  # символов после снятия HTML-тегов
SCRAPED_TEXT_LIMIT = 3000
_TAG_RE = re.compile(r"<[^>]+>")
logger = logging.getLogger(__name__)


def _full_text_error_is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


def _strip_html(text: str) -> str:
    return _TAG_RE.sub(" ", text or "").strip()


def _load_feeds(feeds_file: str) -> list[dict]:
    data = yaml.safe_load(Path(feeds_file).read_text(encoding="utf-8")) or {}
    return data.get("feeds", [])


def _entry_published_at(entry) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime(*parsed[:6], tzinfo=UTC)


@register
class RssSource(BaseSource):
    name = "rss"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception(_full_text_error_is_retryable),
        reraise=True,
    )
    async def _fetch_feed(
        self, client: httpx.AsyncClient, url: str, cached: dict
    ) -> httpx.Response:
        headers = {"User-Agent": USER_AGENT}
        if cached.get("etag"):
            headers["If-None-Match"] = cached["etag"]
        if cached.get("last_modified"):
            headers["If-Modified-Since"] = cached["last_modified"]
        return await client.get(url, timeout=REQUEST_TIMEOUT, headers=headers)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    async def _fetch_full_text(self, client: httpx.AsyncClient, url: str) -> str | None:
        resp = await client.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
        extracted = trafilatura.extract(resp.text)
        return extracted[:SCRAPED_TEXT_LIMIT] if extracted else None

    async def fetch(self, since: datetime, state: SourceState) -> FetchResult:
        feeds = _load_feeds(self.cfg["feeds_file"])
        cursor_state: dict = json.loads(state.cursor) if state.cursor else {}
        new_cursor_state = dict(cursor_state)
        items: list[RawItem] = []

        async with httpx.AsyncClient(follow_redirects=True) as client:
            for feed in feeds:
                feed_name, feed_url = feed["name"], feed["url"]
                try:
                    await self._fetch_one_feed(
                        client,
                        feed_name,
                        feed_url,
                        cursor_state.get(feed_url, {}),
                        since,
                        items,
                        new_cursor_state,
                    )
                except Exception:  # noqa: BLE001 — один упавший фид не валит остальные
                    logger.exception("rss feed %s (%s) failed", feed_name, feed_url)

        return FetchResult(items=items, cursor=json.dumps(new_cursor_state))

    async def _fetch_one_feed(
        self,
        client: httpx.AsyncClient,
        feed_name: str,
        feed_url: str,
        cached: dict,
        since: datetime,
        items: list[RawItem],
        new_cursor_state: dict,
    ) -> None:
        resp = await self._fetch_feed(client, feed_url, cached)
        if resp.status_code == 304:
            return
        resp.raise_for_status()

        new_cursor_state[feed_url] = {
            "etag": resp.headers.get("ETag"),
            "last_modified": resp.headers.get("Last-Modified"),
        }

        parsed = feedparser.parse(resp.text)
        for entry in parsed.entries:
            published_at = _entry_published_at(entry)
            if published_at is None or published_at < since:
                continue
            items.append(await self._to_raw_item(client, feed_name, entry, published_at))

    async def _to_raw_item(
        self, client: httpx.AsyncClient, feed_name: str, entry, published_at: datetime
    ) -> RawItem:
        abstract = _strip_html(entry.get("summary", ""))
        if len(abstract) < THIN_SUMMARY_THRESHOLD:
            try:
                scraped = await self._fetch_full_text(client, entry.link)
            except Exception as exc:  # RSS summary is a usable per-entry fallback
                logger.warning(
                    "rss full-text fetch failed for %s; using feed summary: %s",
                    entry.link,
                    exc,
                )
            else:
                if scraped:
                    abstract = scraped

        return RawItem(
            source=self.name,
            external_id=entry.get("id") or entry.link,
            url=entry.link,
            title=" ".join(entry.title.split()),
            abstract=abstract or None,
            published_at=published_at,
            extra={"feed_name": feed_name},
        )
