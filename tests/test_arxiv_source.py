from datetime import UTC, datetime

import pytest

from papyrus_rex.sources.arxiv import ArxivSource, strip_version
from papyrus_rex.sources.base import SourceState


@pytest.fixture
def sample_xml(fixtures_dir) -> str:
    return (fixtures_dir / "arxiv" / "sample_response.xml").read_text(encoding="utf-8")


def _patched_source(monkeypatch, sample_xml: str) -> ArxivSource:
    source = ArxivSource({"query": 'cat:cs.SE AND abs:"code review"'})

    async def fake_fetch_page(self, client, query, start):
        return sample_xml if start == 0 else ""

    monkeypatch.setattr(ArxivSource, "_fetch_page", fake_fetch_page)
    return source


def test_strip_version():
    assert strip_version("2606.23130v2") == "2606.23130"
    assert strip_version("2607.01904v1") == "2607.01904"
    assert strip_version("2607.01904") == "2607.01904"


async def test_fetch_returns_all_entries_since_epoch(monkeypatch, sample_xml):
    source = _patched_source(monkeypatch, sample_xml)
    state = SourceState(source_key="arxiv:aicr")

    result = await source.fetch(since=datetime(2000, 1, 1, tzinfo=UTC), state=state)

    assert len(result.items) == 5
    external_ids = {item.external_id for item in result.items}
    assert "2606.23130" in external_ids  # версия v2 обрезана
    assert "2606.23130v2" not in external_ids
    assert all(item.source == "arxiv" for item in result.items)
    assert all(item.abstract for item in result.items)


async def test_fetch_stops_at_since(monkeypatch, sample_xml):
    source = _patched_source(monkeypatch, sample_xml)
    state = SourceState(source_key="arxiv:aicr")

    since = datetime(2026, 6, 24, tzinfo=UTC)
    result = await source.fetch(since=since, state=state)

    assert len(result.items) == 4
    assert all(item.published_at >= since for item in result.items)


async def test_fetch_extracts_categories(monkeypatch, sample_xml):
    source = _patched_source(monkeypatch, sample_xml)
    state = SourceState(source_key="arxiv:aicr")

    result = await source.fetch(since=datetime(2000, 1, 1, tzinfo=UTC), state=state)

    assert all("cs.SE" in item.extra["categories"] for item in result.items)
    assert result.items[0].extra["authors"] == [
        "Hao He",
        "Shyam Agarwal",
        "Yegor Denisov-Blanch",
        "Pavel Azaletskiy",
        "Sanmi Koyejo",
        "Bogdan Vasilescu",
    ]


async def test_fetch_checkpoints_and_resumes_pagination(monkeypatch, sample_xml):
    source = _patched_source(monkeypatch, sample_xml)
    monkeypatch.setattr("papyrus_rex.sources.arxiv.PAGE_SIZE", 5)
    monkeypatch.setattr("papyrus_rex.sources.arxiv.MAX_PAGES_PER_FETCH", 1)
    since = datetime(2000, 1, 1, tzinfo=UTC)

    first = await source.fetch(since, SourceState(source_key="arxiv:tihon"))
    second = await source.fetch(
        since,
        SourceState(source_key="arxiv:tihon", cursor=first.cursor),
    )

    assert first.complete is False
    assert '"next_start":5' in first.cursor
    assert len(first.items) == 5
    assert second.complete is True
    assert second.cursor is None
