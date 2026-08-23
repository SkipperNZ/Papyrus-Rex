import json

from papyrus_rex.sources.base import SourceState
from papyrus_rex.sources.hackernews import HackerNewsSource


def _page(fixtures_dir) -> dict:
    return json.loads(
        (fixtures_dir / "hackernews" / "search_by_date_page0.json").read_text("utf-8")
    )


def _patched_source(monkeypatch, page: dict) -> HackerNewsSource:
    source = HackerNewsSource({"queries": ["code review AI"]})

    async def fake_fetch_page(self, client, query, since_ts, page_num):
        return page if page_num == 0 else {"hits": [], "nbPages": 1}

    monkeypatch.setattr(HackerNewsSource, "_fetch_page", fake_fetch_page)
    return source


async def test_fetch_returns_all_hits(monkeypatch, fixtures_dir):
    page = _page(fixtures_dir)
    source = _patched_source(monkeypatch, page)
    state = SourceState(source_key="hackernews:aicr")

    from datetime import UTC, datetime

    result = await source.fetch(since=datetime(2020, 1, 1, tzinfo=UTC), state=state)

    assert len(result.items) == len(page["hits"])
    assert all(item.source == "hackernews" for item in result.items)


async def test_fetch_falls_back_to_discussion_url_when_no_story_url(monkeypatch, fixtures_dir):
    page = _page(fixtures_dir)
    source = _patched_source(monkeypatch, page)
    state = SourceState(source_key="hackernews:aicr")

    from datetime import UTC, datetime

    result = await source.fetch(since=datetime(2020, 1, 1, tzinfo=UTC), state=state)

    ask_hn = next(item for item in result.items if item.extra["story_url"] is None)
    assert ask_hn.url == ask_hn.extra["hn_discussion_url"]
    assert ask_hn.url.startswith("https://news.ycombinator.com/item?id=")


async def test_fetch_keeps_story_url_when_present(monkeypatch, fixtures_dir):
    page = _page(fixtures_dir)
    source = _patched_source(monkeypatch, page)
    state = SourceState(source_key="hackernews:aicr")

    from datetime import UTC, datetime

    result = await source.fetch(since=datetime(2020, 1, 1, tzinfo=UTC), state=state)

    with_url = [item for item in result.items if item.extra["story_url"]]
    assert with_url
    for item in with_url:
        assert item.url == item.extra["story_url"]


async def test_fetch_dedupes_across_queries(monkeypatch, fixtures_dir):
    page = _page(fixtures_dir)
    source = HackerNewsSource({"queries": ["code review AI", "AI code review agent"]})

    async def fake_fetch_page(self, client, query, since_ts, page_num):
        return page if page_num == 0 else {"hits": [], "nbPages": 1}

    monkeypatch.setattr(HackerNewsSource, "_fetch_page", fake_fetch_page)
    state = SourceState(source_key="hackernews:aicr")

    from datetime import UTC, datetime

    result = await source.fetch(since=datetime(2020, 1, 1, tzinfo=UTC), state=state)

    # два запроса вернули одни и те же hits — должны схлопнуться по objectID
    assert len(result.items) == len(page["hits"])


async def test_fetch_checkpoints_and_resumes_pages(monkeypatch, fixtures_dir):
    page = _page(fixtures_dir)
    page["nbPages"] = 2
    source = _patched_source(monkeypatch, page)
    monkeypatch.setattr("papyrus_rex.sources.hackernews.MAX_PAGES_PER_FETCH", 1)
    from datetime import UTC, datetime

    since = datetime(2020, 1, 1, tzinfo=UTC)
    first = await source.fetch(since, SourceState(source_key="hackernews:tihon"))
    second = await source.fetch(
        since,
        SourceState(source_key="hackernews:tihon", cursor=first.cursor),
    )

    assert first.complete is False
    assert '"page":1' in first.cursor
    assert len(first.items) == len(page["hits"])
    assert second.complete is True
    assert second.cursor is None
