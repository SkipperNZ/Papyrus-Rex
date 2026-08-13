import json
from datetime import UTC, datetime

import pytest

from papyrus_rex.sources import rss as rss_module
from papyrus_rex.sources.base import SourceState
from papyrus_rex.sources.rss import RssSource, _full_text_error_is_retryable, _strip_html


class FakeResponse:
    def __init__(self, status_code=200, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def github_xml(fixtures_dir) -> str:
    return (fixtures_dir / "rss" / "github_engineering.xml").read_text("utf-8")


@pytest.fixture
def feeds_file(tmp_path) -> str:
    path = tmp_path / "aicr.yaml"
    path.write_text(
        "feeds:\n  - name: github_engineering\n    url: https://github.blog/engineering/feed/\n",
        encoding="utf-8",
    )
    return str(path)


def _source(feeds_file: str) -> RssSource:
    return RssSource({"feeds_file": feeds_file})


def test_strip_html_removes_tags():
    assert _strip_html("<p>Hello <b>world</b></p>") == "Hello  world"


def test_full_text_retry_policy_retries_transport_and_5xx_not_4xx():
    request = rss_module.httpx.Request("GET", "https://example.com/article")
    response_429 = rss_module.httpx.Response(429, request=request)
    response_503 = rss_module.httpx.Response(503, request=request)

    assert _full_text_error_is_retryable(rss_module.httpx.ReadTimeout("timeout"))
    assert not _full_text_error_is_retryable(
        rss_module.httpx.HTTPStatusError("rate limited", request=request, response=response_429)
    )
    assert _full_text_error_is_retryable(
        rss_module.httpx.HTTPStatusError("unavailable", request=request, response=response_503)
    )


async def test_fetch_parses_entries_and_filters_by_since(monkeypatch, github_xml, feeds_file):
    monkeypatch.setattr(rss_module, "THIN_SUMMARY_THRESHOLD", 0)  # без скрейпа
    source = _source(feeds_file)

    async def fake_fetch_feed(self, client, url, cached):
        return FakeResponse(200, text=github_xml)

    monkeypatch.setattr(RssSource, "_fetch_feed", fake_fetch_feed)
    state = SourceState(source_key="rss:aicr")

    result = await source.fetch(since=datetime(2000, 1, 1, tzinfo=UTC), state=state)

    assert len(result.items) == 2
    assert all(item.source == "rss" for item in result.items)
    assert all(item.extra["feed_name"] == "github_engineering" for item in result.items)


async def test_fetch_filters_out_entries_before_since(monkeypatch, github_xml, feeds_file):
    monkeypatch.setattr(rss_module, "THIN_SUMMARY_THRESHOLD", 0)
    source = _source(feeds_file)

    async def fake_fetch_feed(self, client, url, cached):
        return FakeResponse(200, text=github_xml)

    monkeypatch.setattr(RssSource, "_fetch_feed", fake_fetch_feed)
    state = SourceState(source_key="rss:aicr")

    # оба фикстурных entry опубликованы в мае 2026
    result = await source.fetch(since=datetime(2026, 6, 1, tzinfo=UTC), state=state)

    assert result.items == []


async def test_conditional_get_304_skips_feed(monkeypatch, feeds_file):
    source = _source(feeds_file)

    async def fake_fetch_feed(self, client, url, cached):
        return FakeResponse(304)

    monkeypatch.setattr(RssSource, "_fetch_feed", fake_fetch_feed)
    state = SourceState(source_key="rss:aicr")

    result = await source.fetch(since=datetime(2000, 1, 1, tzinfo=UTC), state=state)

    assert result.items == []


async def test_thin_summary_triggers_full_text_scrape(monkeypatch, github_xml, feeds_file):
    monkeypatch.setattr(rss_module, "THIN_SUMMARY_THRESHOLD", 100_000)  # всегда скрейпим
    source = _source(feeds_file)

    async def fake_fetch_feed(self, client, url, cached):
        return FakeResponse(200, text=github_xml)

    async def fake_fetch_full_text(self, client, url):
        return "Полный текст статьи, вытащенный trafilatura из HTML-страницы."

    monkeypatch.setattr(RssSource, "_fetch_feed", fake_fetch_feed)
    monkeypatch.setattr(RssSource, "_fetch_full_text", fake_fetch_full_text)
    state = SourceState(source_key="rss:aicr")

    result = await source.fetch(since=datetime(2000, 1, 1, tzinfo=UTC), state=state)

    assert all(
        item.abstract == "Полный текст статьи, вытащенный trafilatura из HTML-страницы."
        for item in result.items
    )


async def test_full_text_failure_falls_back_without_dropping_feed_entries(
    monkeypatch, github_xml, feeds_file
):
    monkeypatch.setattr(rss_module, "THIN_SUMMARY_THRESHOLD", 100_000)
    source = _source(feeds_file)

    async def fake_fetch_feed(self, client, url, cached):
        return FakeResponse(200, text=github_xml, headers={"ETag": '"new"'})

    async def broken_fetch_full_text(self, client, url):
        raise RuntimeError("HTTP 429")

    monkeypatch.setattr(RssSource, "_fetch_feed", fake_fetch_feed)
    monkeypatch.setattr(RssSource, "_fetch_full_text", broken_fetch_full_text)

    result = await source.fetch(
        since=datetime(2000, 1, 1, tzinfo=UTC),
        state=SourceState(source_key="rss:tihon"),
    )

    assert len(result.items) == 2
    assert all(item.abstract for item in result.items)
    cursor = json.loads(result.cursor)
    assert cursor["https://github.blog/engineering/feed/"]["etag"] == '"new"'


async def test_cursor_stores_etag_and_last_modified(monkeypatch, github_xml, feeds_file):
    monkeypatch.setattr(rss_module, "THIN_SUMMARY_THRESHOLD", 0)
    source = _source(feeds_file)

    async def fake_fetch_feed(self, client, url, cached):
        return FakeResponse(200, text=github_xml, headers={"ETag": '"abc"', "Last-Modified": "x"})

    monkeypatch.setattr(RssSource, "_fetch_feed", fake_fetch_feed)
    state = SourceState(source_key="rss:aicr")

    result = await source.fetch(since=datetime(2000, 1, 1, tzinfo=UTC), state=state)

    cursor = json.loads(result.cursor)
    saved = cursor["https://github.blog/engineering/feed/"]
    assert saved["etag"] == '"abc"'
    assert saved["last_modified"] == "x"
