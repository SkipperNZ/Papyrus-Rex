import json
from datetime import UTC, datetime

import pytest

from papyrus_rex.sources.base import SourceState
from papyrus_rex.sources.hf_papers import HfPapersSource


@pytest.fixture
def sample_day(fixtures_dir) -> list[dict]:
    return json.loads((fixtures_dir / "hf_papers" / "daily_2026-07-01.json").read_text("utf-8"))


def _patched_source(monkeypatch, sample_day: list[dict]) -> HfPapersSource:
    source = HfPapersSource({})

    async def fake_fetch_day(self, client, date):
        return sample_day if date == "2026-07-01" else []

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(HfPapersSource, "_fetch_day", fake_fetch_day)
    monkeypatch.setattr("papyrus_rex.sources.hf_papers.asyncio.sleep", no_sleep)
    return source


async def test_fetch_range_single_day_returns_all_entries(monkeypatch, sample_day):
    source = _patched_source(monkeypatch, sample_day)
    day = datetime(2026, 7, 1, tzinfo=UTC)

    result = await source._fetch_range(since=datetime(2026, 6, 1, tzinfo=UTC), until=day)

    assert len(result.items) == len(sample_day)
    assert all(item.source == "hf_papers" for item in result.items)


async def test_fetch_extracts_arxiv_id_and_upvotes(monkeypatch, sample_day):
    source = _patched_source(monkeypatch, sample_day)
    day = datetime(2026, 7, 1, tzinfo=UTC)

    result = await source._fetch_range(since=datetime(2026, 6, 1, tzinfo=UTC), until=day)

    first = result.items[0]
    assert first.external_id == sample_day[0]["paper"]["id"]
    assert first.url == f"https://huggingface.co/papers/{first.external_id}"
    assert first.extra["upvotes"] == sample_day[0]["paper"]["upvotes"]


async def test_fetch_filters_out_items_before_since(monkeypatch, sample_day):
    source = _patched_source(monkeypatch, sample_day)
    day = datetime(2026, 7, 1, tzinfo=UTC)

    since_after_all_papers = datetime(2026, 6, 30, tzinfo=UTC)
    result = await source._fetch_range(since=since_after_all_papers, until=day)

    assert result.items == []


async def test_fetch_range_spans_multiple_days(monkeypatch, sample_day):
    source = _patched_source(monkeypatch, sample_day)

    result = await source._fetch_range(
        since=datetime(2026, 6, 20, tzinfo=UTC),
        until=datetime(2026, 7, 2, tzinfo=UTC),
    )

    # только 2026-07-01 отдаёт непустой ответ (fake), остальные дни — []
    assert len(result.items) == len(sample_day)


async def test_fetch_range_checkpoints_and_resumes_days(monkeypatch, sample_day):
    source = _patched_source(monkeypatch, sample_day)
    monkeypatch.setattr("papyrus_rex.sources.hf_papers.MAX_DAYS_PER_FETCH", 1)

    async def fake_fetch_day(self, client, date):
        return sample_day if date == "2026-06-01" else []

    monkeypatch.setattr(HfPapersSource, "_fetch_day", fake_fetch_day)
    since = datetime(2026, 6, 1, tzinfo=UTC)
    until = datetime(2026, 6, 2, tzinfo=UTC)

    first = await source._fetch_range(since, until, SourceState(source_key="hf_papers:tihon"))
    second = await source._fetch_range(
        since,
        until,
        SourceState(source_key="hf_papers:tihon", cursor=first.cursor),
    )

    assert first.complete is False
    assert '"next_day":"2026-06-02"' in first.cursor
    assert len(first.items) == len(sample_day)
    assert second.complete is True
    assert second.cursor is None
