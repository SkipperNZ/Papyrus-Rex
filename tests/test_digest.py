from datetime import UTC, datetime

from papyrus_rex import db, digest, llm, repo
from papyrus_rex.config import Settings
from papyrus_rex.models import RawItem, Summary, Topic, Verdict


class _FakeSender:
    """Возвращает возрастающий message_id на каждый send() — так тесты могут
    проверить, что каждая топ-статья получает СВОЙ отдельный message_id."""

    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self._next_id = 1

    async def send(self, chat_id, text):
        self.sent.append((chat_id, text))
        message_id = self._next_id
        self._next_id += 1
        return message_id


def _settings() -> Settings:
    return Settings(_env_file=None)


def _topic(**overrides) -> Topic:
    defaults = dict(
        id="aicr",
        name="AI Code Review",
        description="desc",
        telegram_chat_id="-100",
        mode="digest",
        digest_top_n=2,
    )
    defaults.update(overrides)
    return Topic(**defaults)


def _raw_item(n: int) -> RawItem:
    return RawItem(
        source="arxiv",
        external_id=f"id-{n}",
        url=f"https://example.com/{n}",
        title=f"Item {n}",
        abstract="abstract",
        published_at=datetime(2026, 7, n, tzinfo=UTC),
    )


def _make_pending_items(conn, topic_id, count):
    ids = []
    for n in range(1, count + 1):
        item_id, _ = repo.upsert_item(conn, _raw_item(n))
        repo.register_new_topic_items(conn, topic_id, [item_id])
        repo.save_judge_verdict(
            conn, topic_id, item_id, Verdict(score=n, reason="ok", tags=[]), "pending_post"
        )
        ids.append(item_id)
    return ids


async def _fake_summarize(topic, item_row, settings):
    return Summary(
        overview="o",
        tldr=[f"tldr for {item_row['title']}"],
        how_to_apply="run an experiment",
    )


async def test_digest_sends_header_then_one_message_per_top_item_then_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(digest_top_n=2)
    _make_pending_items(conn, topic.id, count=5)  # scores 1..5
    sender = _FakeSender()

    count = await digest.build_and_send_digest(conn, topic, _settings(), sender)

    assert count == 5
    # header + топ-2 (каждый своим сообщением) + 1 сообщение-хвост
    assert len(sender.sent) == 4

    assert "Дайджест" in sender.sent[0][1]
    assert "tldr for Item 5" in sender.sent[1][1]
    assert "tldr for Item 4" in sender.sent[2][1]

    tail_text = sender.sent[3][1]
    assert "Ещё 3 материалов:" in tail_text
    assert "Item 3" in tail_text
    assert "Item 2" in tail_text
    assert "Item 1" in tail_text
    # хвост тоже несёт свою оценку релевантности
    assert "⭐ 3/10" in tail_text
    assert "⭐ 1/10" in tail_text


async def test_digest_top_items_get_distinct_message_ids_tail_shares_one(tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(digest_top_n=1)
    _make_pending_items(conn, topic.id, count=3)  # scores 1..3
    sender = _FakeSender()

    await digest.build_and_send_digest(conn, topic, _settings(), sender)

    rows = conn.execute(
        "SELECT item_id, status, tg_message_id, summary_json FROM topic_items WHERE topic = ?",
        (topic.id,),
    ).fetchall()
    assert len(rows) == 3
    assert all(row["status"] == "posted" for row in rows)

    top_rows = [r for r in rows if r["summary_json"] is not None]
    tail_rows_result = [r for r in rows if r["summary_json"] is None]
    assert len(top_rows) == 1  # digest_top_n=1
    assert len(tail_rows_result) == 2

    # топ-статья получила своё сообщение (id=2: header=1, статья=2)
    assert top_rows[0]["tg_message_id"] == 2
    # хвостовые статьи обе — в одном общем сообщении-хвосте (id=3)
    assert tail_rows_result[0]["tg_message_id"] == tail_rows_result[1]["tg_message_id"] == 3


async def test_build_and_send_digest_is_idempotent_on_second_call(tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "summarize_item", _fake_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(digest_top_n=2)
    _make_pending_items(conn, topic.id, count=2)
    sender = _FakeSender()

    first_count = await digest.build_and_send_digest(conn, topic, _settings(), sender)
    second_count = await digest.build_and_send_digest(conn, topic, _settings(), sender)

    assert first_count == 2
    assert second_count == 0  # больше нечего постить
    # header + 2 топ-статьи (хвоста нет, т.к. digest_top_n=2 покрывает обе)
    assert len(sender.sent) == 3


async def test_build_and_send_digest_returns_zero_when_nothing_pending(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    topic = _topic()
    sender = _FakeSender()

    count = await digest.build_and_send_digest(conn, topic, _settings(), sender)

    assert count == 0
    assert sender.sent == []  # даже заголовок не шлём, если постить нечего


async def test_summarize_failure_falls_back_to_tail(tmp_path, monkeypatch):
    async def failing_summarize(topic, item_row, settings):
        raise llm.LlmError("boom")

    monkeypatch.setattr(digest, "summarize_item", failing_summarize)

    conn = db.connect(tmp_path / "test.db")
    topic = _topic(digest_top_n=2)
    _make_pending_items(conn, topic.id, count=2)
    sender = _FakeSender()

    count = await digest.build_and_send_digest(conn, topic, _settings(), sender)

    assert count == 2
    # header + 1 хвост-сообщение (обе статьи упали в хвост из-за ошибки summarize)
    assert len(sender.sent) == 2
    tail_text = sender.sent[1][1]
    assert "Ещё 2 материалов:" in tail_text


async def test_run_digest_isolates_topic_errors(tmp_path, monkeypatch):
    async def broken_build(conn, topic, settings, sender):
        raise RuntimeError("boom")

    monkeypatch.setattr(digest, "build_and_send_digest", broken_build)

    conn = db.connect(tmp_path / "test.db")
    topics = [_topic(id="a"), _topic(id="b")]
    sender = _FakeSender()

    results = await digest.run_digest(conn, topics, _settings(), sender)

    assert results == {"a": -1, "b": -1}
