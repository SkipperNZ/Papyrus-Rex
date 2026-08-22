import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from papyrus_rex import db, llm, pipeline, repo
from papyrus_rex.config import Settings
from papyrus_rex.models import RawItem, Summary, Topic, Verdict
from papyrus_rex.pipeline import run_topic
from papyrus_rex.sources.base import SOURCE_REGISTRY, BaseSource, FetchResult


class _FakeSource(BaseSource):
    name = "fake"
    calls: list[datetime] = []

    async def fetch(self, since, state):
        _FakeSource.calls.append(since)
        item = RawItem(
            source="fake",
            external_id=f"id-{len(_FakeSource.calls)}",
            url=f"https://example.com/{len(_FakeSource.calls)}",
            title="Fake item",
            abstract="abstract",
            published_at=since + timedelta(hours=1),
        )
        return FetchResult(items=[item], cursor=None)


@pytest.fixture(autouse=True)
def _register_fake_source():
    _FakeSource.calls = []
    SOURCE_REGISTRY["fake"] = _FakeSource
    yield
    del SOURCE_REGISTRY["fake"]


def _topic(**overrides) -> Topic:
    defaults = dict(
        id="t1",
        name="Test topic",
        description="desc",
        telegram_chat_id="-100",
        sources={"fake": {}},
        initial_backfill_days=30,
        poll_interval_hours=24,
    )
    defaults.update(overrides)
    return Topic(**defaults)


def _settings() -> Settings:
    return Settings(_env_file=None)


def _no_llm_budget() -> llm.LlmBudget:
    # limit=0: тесты в этом файле проверяют fetch/throttle, не relevance —
    # бюджет=0 гарантирует, что judge (реальный сетевой вызов) не будет вызван.
    return llm.LlmBudget(limit=0)


async def test_first_run_uses_initial_backfill(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    topic = _topic()
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(conn, topic, _settings(), _no_llm_budget(), now=now)

    assert len(report.new_items) == 1
    assert _FakeSource.calls == [now - timedelta(days=30)]
    assert report.source_results[0].status == "success"
    assert report.source_results[0].fetched_count == 1
    assert report.source_results[0].new_count == 1


async def test_second_run_within_poll_interval_is_skipped(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    topic = _topic()
    first_run = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)
    await run_topic(conn, topic, _settings(), _no_llm_budget(), now=first_run)

    second_run = first_run + timedelta(hours=1)
    report = await run_topic(conn, topic, _settings(), _no_llm_budget(), now=second_run)

    assert report.new_items == []
    assert report.source_results[0].status == "skipped"
    assert len(_FakeSource.calls) == 1  # второй fetch не произошёл


async def test_run_after_poll_interval_elapsed_fetches_with_overlap(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    topic = _topic()
    first_run = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)
    await run_topic(conn, topic, _settings(), _no_llm_budget(), now=first_run)

    third_run = first_run + timedelta(hours=25)
    await run_topic(conn, topic, _settings(), _no_llm_budget(), now=third_run)

    assert len(_FakeSource.calls) == 2
    assert _FakeSource.calls[1] == first_run - timedelta(hours=6)


async def test_source_error_is_isolated(tmp_path):
    class _BrokenSource(BaseSource):
        name = "broken"

        async def fetch(self, since, state):
            raise RuntimeError("boom")

    SOURCE_REGISTRY["broken"] = _BrokenSource
    try:
        conn = db.connect(tmp_path / "test.db")
        topic = _topic(sources={"fake": {}, "broken": {}})
        report = await run_topic(conn, topic, _settings(), _no_llm_budget(), now=datetime.now(UTC))

        assert len(report.new_items) == 1
        assert len(report.errors) == 1
        assert "broken" in report.errors[0]
        broken = next(result for result in report.source_results if result.source == "broken")
        assert broken.status == "failed"
        assert broken.error == "boom"
    finally:
        del SOURCE_REGISTRY["broken"]


async def test_partial_source_fetch_persists_cursor_and_resumes_immediately(tmp_path):
    class _PagedSource(BaseSource):
        name = "paged"
        calls = 0

        async def fetch(self, since, state):
            _PagedSource.calls += 1
            if _PagedSource.calls == 1:
                item = RawItem(
                    source=self.name,
                    external_id="page-1",
                    url="https://example.com/page-1",
                    title="First page",
                    published_at=since + timedelta(hours=1),
                )
                return FetchResult(items=[item], cursor="next-page", complete=False)
            assert state.cursor == "next-page"
            return FetchResult(items=[])

    SOURCE_REGISTRY["paged"] = _PagedSource
    try:
        conn = db.connect(tmp_path / "test.db")
        topic = _topic(sources={"paged": {}})
        first_run = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

        first = await run_topic(conn, topic, _settings(), _no_llm_budget(), now=first_run)
        state = conn.execute(
            "SELECT last_run_at, cursor FROM source_state WHERE source_key = 'paged:t1'"
        ).fetchone()
        assert first.source_results[0].status == "partial"
        assert state["last_run_at"] is None
        assert state["cursor"] == "next-page"

        second_run = first_run + timedelta(minutes=1)
        second = await run_topic(conn, topic, _settings(), _no_llm_budget(), now=second_run)
        state = conn.execute(
            "SELECT last_run_at, cursor FROM source_state WHERE source_key = 'paged:t1'"
        ).fetchone()
        assert second.source_results[0].status == "success"
        assert state["last_run_at"] == second_run.isoformat()
        assert state["cursor"] is None
        assert _PagedSource.calls == 2
    finally:
        del SOURCE_REGISTRY["paged"]


async def test_relevance_stage_judges_and_persists_status(tmp_path, monkeypatch):
    async def fake_judge_item(topic, item_row, settings):
        return Verdict(score=8, reason="ok", tags=["t"])

    monkeypatch.setattr(pipeline, "judge_item", fake_judge_item)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(judge_threshold=6)
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(conn, topic, _settings(), llm.LlmBudget(limit=10), now=now)

    assert len(report.judged) == 1
    assert report.judged[0].status == "pending_post"
    assert report.judged[0].score == 8

    row = conn.execute(
        "SELECT status, relevance FROM topic_items WHERE topic = ? AND item_id = ?",
        (topic.id, report.new_items[0].item_id),
    ).fetchone()
    assert row["status"] == "pending_post"
    assert row["relevance"] == 8


async def test_runtime_tagging_persists_tags_before_relevance(tmp_path, monkeypatch):
    async def fake_tag_and_store(conn, item_rows, settings, budget):
        budget.consume()
        repo.save_item_tag_batch(
            conn,
            {item_rows[0]["id"]: ["agent_memory"]},
            pipeline.TAXONOMY_VERSION,
        )
        return 1, []

    async def fake_judge_item(topic, item_row, settings):
        return Verdict(score=8, reason="ok")

    monkeypatch.setattr(pipeline.tagging, "tag_and_store_resilient", fake_tag_and_store)
    monkeypatch.setattr(pipeline, "judge_item", fake_judge_item)
    conn = db.connect(tmp_path / "runtime-tags.db")

    report = await run_topic(
        conn,
        _topic(),
        Settings(_env_file=None, article_tagging_enabled=True),
        llm.LlmBudget(limit=10),
        now=datetime(2026, 7, 6, 12, 0, tzinfo=UTC),
    )

    assert report.tagged_count == 1
    assert repo.get_item_tags(conn, report.new_items[0].item_id) == ["agent_memory"]


async def test_relevance_stage_prefilter_rejects_without_calling_judge(tmp_path, monkeypatch):
    called = False

    async def fake_judge_item(topic, item_row, settings):
        nonlocal called
        called = True
        return Verdict(score=10, reason="unused", tags=[])

    monkeypatch.setattr(pipeline, "judge_item", fake_judge_item)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(keywords=["nonexistent keyword xyz"])
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(conn, topic, _settings(), llm.LlmBudget(limit=10), now=now)

    assert not called
    assert report.judged[0].status == "prefiltered_out"


async def test_relevance_stage_below_threshold_is_judged_out(tmp_path, monkeypatch):
    async def fake_judge_item(topic, item_row, settings):
        return Verdict(score=2, reason="not relevant", tags=[])

    monkeypatch.setattr(pipeline, "judge_item", fake_judge_item)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(judge_threshold=6)
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(conn, topic, _settings(), llm.LlmBudget(limit=10), now=now)

    assert report.judged[0].status == "judged_out"


async def test_relevance_stage_skips_when_budget_exhausted(tmp_path, monkeypatch):
    called = False

    async def fake_judge_item(topic, item_row, settings):
        nonlocal called
        called = True
        return Verdict(score=10, reason="unused", tags=[])

    monkeypatch.setattr(pipeline, "judge_item", fake_judge_item)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic()
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(conn, topic, _settings(), llm.LlmBudget(limit=0), now=now)

    assert not called
    assert report.judged == []
    row = conn.execute(
        "SELECT status FROM topic_items WHERE topic = ? AND item_id = ?",
        (topic.id, report.new_items[0].item_id),
    ).fetchone()
    assert row["status"] == "new"  # осталось на следующий прогон


async def test_relevance_stage_uses_bounded_concurrency(tmp_path, monkeypatch):
    class _ManySource(BaseSource):
        name = "many"

        async def fetch(self, since, state):
            return FetchResult(
                items=[
                    RawItem(
                        source=self.name,
                        external_id=f"item-{index}",
                        url=f"https://example.com/item-{index}",
                        title=f"Item {index}",
                        abstract="agent evaluation",
                        published_at=since + timedelta(hours=index),
                    )
                    for index in range(1, 5)
                ]
            )

    active = 0
    peak = 0

    async def fake_judge_item(topic, item_row, settings):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            if item_row["title"] == "Item 2":
                raise llm.LlmError("one failed verdict")
            return Verdict(score=2, reason="not relevant", tags=[])
        finally:
            active -= 1

    SOURCE_REGISTRY["many"] = _ManySource
    monkeypatch.setattr(pipeline, "judge_item", fake_judge_item)
    try:
        conn = db.connect(tmp_path / "test.db")
        settings = Settings(_env_file=None, llm_concurrency=3)
        report = await run_topic(
            conn,
            _topic(sources={"many": {}}),
            settings,
            llm.LlmBudget(limit=10),
            now=datetime(2026, 7, 6, 12, 0, tzinfo=UTC),
        )

        assert peak == 3
        assert len(report.judged) == 3
        assert len(report.errors) == 1
        assert "one failed verdict" in report.errors[0]
        assert (
            conn.execute("SELECT COUNT(*) FROM topic_items WHERE status = 'new'").fetchone()[0] == 1
        )
    finally:
        del SOURCE_REGISTRY["many"]


class _FakeSender:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    async def send(self, chat_id, text):
        self.sent.append((chat_id, text))
        return 999


async def _fake_judge_high_score(topic, item_row, settings):
    return Verdict(score=9, reason="ok", tags=[])


async def _fake_summarize(topic, item_row, settings):
    return Summary(overview="o", tldr=["a"], how_to_apply="b")


async def test_posting_stage_uses_bounded_summary_concurrency(tmp_path, monkeypatch):
    class _ManyPostingSource(BaseSource):
        name = "many_posting"

        async def fetch(self, since, state):
            return FetchResult(
                items=[
                    RawItem(
                        source=self.name,
                        external_id=f"post-{index}",
                        url=f"https://example.com/post-{index}",
                        title=f"Post {index}",
                        abstract="agent evaluation",
                        published_at=since + timedelta(hours=index),
                    )
                    for index in range(1, 5)
                ]
            )

    active = 0
    peak = 0

    async def concurrent_summarize(topic, item_row, settings):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            return Summary(overview="o", tldr=["a"], how_to_apply="b")
        finally:
            active -= 1

    SOURCE_REGISTRY["many_posting"] = _ManyPostingSource
    monkeypatch.setattr(pipeline, "judge_item", _fake_judge_high_score)
    monkeypatch.setattr(pipeline, "summarize_item", concurrent_summarize)
    try:
        sender = _FakeSender()
        report = await run_topic(
            db.connect(tmp_path / "test.db"),
            _topic(sources={"many_posting": {}}),
            Settings(_env_file=None, llm_concurrency=3),
            llm.LlmBudget(limit=10),
            sender=sender,
            now=datetime(2026, 7, 6, 12, 0, tzinfo=UTC),
        )

        assert peak == 3
        assert len(report.posted) == 4
        assert len(sender.sent) == 4
    finally:
        del SOURCE_REGISTRY["many_posting"]


async def test_existing_global_item_is_registered_for_second_topic(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    first_report = await run_topic(conn, _topic(id="first"), _settings(), _no_llm_budget(), now=now)
    _FakeSource.calls = []
    second_report = await run_topic(
        conn,
        _topic(id="second"),
        _settings(),
        _no_llm_budget(),
        now=now,
    )

    assert len(first_report.new_items) == 1
    assert len(second_report.new_items) == 1
    assert first_report.new_items[0].item_id == second_report.new_items[0].item_id
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM topic_items").fetchone()[0] == 2


async def test_existing_item_is_not_reprocessed_for_same_topic(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    topic = _topic()
    first_run = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)
    first_report = await run_topic(conn, topic, _settings(), _no_llm_budget(), now=first_run)
    _FakeSource.calls = []
    second_report = await run_topic(
        conn,
        topic,
        _settings(),
        _no_llm_budget(),
        now=first_run + timedelta(hours=25),
    )

    assert len(first_report.new_items) == 1
    assert second_report.new_items == []
    assert conn.execute("SELECT COUNT(*) FROM topic_items").fetchone()[0] == 1


async def test_posting_stage_posts_pending_items_in_stream_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "judge_item", _fake_judge_high_score)
    monkeypatch.setattr(pipeline, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(mode="stream")
    sender = _FakeSender()
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(
        conn, topic, _settings(), llm.LlmBudget(limit=10), sender=sender, now=now
    )

    assert len(report.posted) == 1
    assert report.posted[0].tg_message_id == 999
    assert len(sender.sent) == 1
    assert sender.sent[0][0] == topic.telegram_chat_id

    row = conn.execute(
        "SELECT status, tg_message_id, summary_json FROM topic_items "
        "WHERE topic = ? AND item_id = ?",
        (topic.id, report.new_items[0].item_id),
    ).fetchone()
    assert row["status"] == "posted"
    assert row["tg_message_id"] == 999
    assert json.loads(row["summary_json"])["tldr"] == ["a"]


async def test_posting_stage_does_not_repost_on_second_run(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "judge_item", _fake_judge_high_score)
    monkeypatch.setattr(pipeline, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(mode="stream")
    sender = _FakeSender()
    first_run = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    await run_topic(conn, topic, _settings(), llm.LlmBudget(limit=10), sender=sender, now=first_run)
    assert len(sender.sent) == 1

    second_run = first_run + timedelta(hours=1)
    report = await run_topic(
        conn, topic, _settings(), llm.LlmBudget(limit=10), sender=sender, now=second_run
    )

    assert len(sender.sent) == 1  # повторной отправки не было
    assert report.posted == []


async def test_posting_stage_skipped_in_digest_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "judge_item", _fake_judge_high_score)
    monkeypatch.setattr(pipeline, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(mode="digest")
    sender = _FakeSender()
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(
        conn, topic, _settings(), llm.LlmBudget(limit=10), sender=sender, now=now
    )

    assert sender.sent == []
    assert report.posted == []
    row = conn.execute(
        "SELECT status FROM topic_items WHERE topic = ? AND item_id = ?",
        (topic.id, report.new_items[0].item_id),
    ).fetchone()
    assert row["status"] == "pending_post"


async def test_dry_run_skips_posting_even_in_stream_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "judge_item", _fake_judge_high_score)
    monkeypatch.setattr(pipeline, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(mode="stream")
    sender = _FakeSender()
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(
        conn, topic, _settings(), llm.LlmBudget(limit=10), sender=sender, now=now, dry_run=True
    )

    assert sender.sent == []
    assert report.posted == []
    row = conn.execute(
        "SELECT status FROM topic_items WHERE topic = ? AND item_id = ?",
        (topic.id, report.new_items[0].item_id),
    ).fetchone()
    assert row["status"] == "pending_post"


async def test_posting_stage_no_sender_configured_is_isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "judge_item", _fake_judge_high_score)
    monkeypatch.setattr(pipeline, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(mode="stream")
    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)

    report = await run_topic(conn, topic, _settings(), llm.LlmBudget(limit=10), now=now)

    assert report.posted == []
    assert report.errors == []
