from datetime import UTC, datetime, timedelta

from papyrus_rex import db, repo
from papyrus_rex.models import RawItem, Verdict


def _raw_item(**overrides) -> RawItem:
    defaults = dict(
        source="arxiv",
        external_id="2607.01904",
        url="https://arxiv.org/abs/2607.01904",
        title="Some Paper",
        abstract="Some abstract.",
        published_at=datetime(2026, 7, 2, tzinfo=UTC),
        extra={},
    )
    defaults.update(overrides)
    return RawItem(**defaults)


def test_register_new_topic_items_is_idempotent(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    item_id, _ = repo.upsert_item(conn, _raw_item())

    repo.register_new_topic_items(conn, "aicr", [item_id])
    repo.register_new_topic_items(conn, "aicr", [item_id])  # повторный вызов не дублирует

    rows = conn.execute(
        "SELECT status FROM topic_items WHERE topic = ? AND item_id = ?", ("aicr", item_id)
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["status"] == "new"


def test_register_new_topic_items_empty_list_noop(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    repo.register_new_topic_items(conn, "aicr", [])
    assert conn.execute("SELECT COUNT(*) FROM topic_items").fetchone()[0] == 0


def test_get_pending_topic_items_returns_only_new_status(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    item_id, _ = repo.upsert_item(conn, _raw_item())
    repo.register_new_topic_items(conn, "aicr", [item_id])

    pending = repo.get_pending_topic_items(conn, "aicr")
    assert len(pending) == 1
    assert pending[0]["id"] == item_id
    assert pending[0]["title"] == "Some Paper"

    repo.update_topic_item_status(conn, "aicr", item_id, "prefiltered_out")
    assert repo.get_pending_topic_items(conn, "aicr") == []


def test_save_judge_verdict_persists_score_reason_and_tags(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    item_id, _ = repo.upsert_item(conn, _raw_item())
    repo.register_new_topic_items(conn, "aicr", [item_id])

    verdict = Verdict(score=8, reason="Прямо в тему", tags=["rag", "code-review"])
    repo.save_judge_verdict(conn, "aicr", item_id, verdict, "pending_post")

    row = conn.execute(
        "SELECT status, relevance, judge_reason, judge_tags FROM topic_items "
        "WHERE topic = ? AND item_id = ?",
        ("aicr", item_id),
    ).fetchone()
    assert row["status"] == "pending_post"
    assert row["relevance"] == 8
    assert row["judge_reason"] == "Прямо в тему"
    assert row["judge_tags"] == '["rag", "code-review"]'

    assert repo.get_pending_topic_items(conn, "aicr") == []


def test_get_pending_topic_items_scoped_to_topic(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    item_id, _ = repo.upsert_item(conn, _raw_item())
    repo.register_new_topic_items(conn, "topic-a", [item_id])

    assert len(repo.get_pending_topic_items(conn, "topic-a")) == 1
    assert repo.get_pending_topic_items(conn, "topic-b") == []


def test_get_stats_groups_by_topic_and_status(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    id_a, _ = repo.upsert_item(conn, _raw_item(external_id="a"))
    id_b, _ = repo.upsert_item(conn, _raw_item(external_id="b"))
    repo.register_new_topic_items(conn, "aicr", [id_a, id_b])
    repo.update_topic_item_status(conn, "aicr", id_a, "prefiltered_out")

    since = datetime.now(UTC) - timedelta(days=1)
    rows = {(r["topic"], r["status"]): r["count"] for r in repo.get_stats(conn, None, since)}

    assert rows[("aicr", "prefiltered_out")] == 1
    assert rows[("aicr", "new")] == 1


def test_get_stats_filters_by_topic(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    id_a, _ = repo.upsert_item(conn, _raw_item(external_id="a"))
    repo.register_new_topic_items(conn, "topic-a", [id_a])

    since = datetime.now(UTC) - timedelta(days=1)
    assert len(repo.get_stats(conn, "topic-a", since)) == 1
    assert repo.get_stats(conn, "topic-b", since) == []


def test_get_stats_excludes_items_fetched_before_since(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    id_a, _ = repo.upsert_item(conn, _raw_item(external_id="a"))
    repo.register_new_topic_items(conn, "aicr", [id_a])

    future = datetime.now(UTC) + timedelta(days=1)
    assert repo.get_stats(conn, "aicr", future) == []
