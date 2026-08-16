import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

from papyrus_rex import db, repo
from papyrus_rex.models import RawItem


def _raw_item(**overrides) -> RawItem:
    defaults = dict(
        source="arxiv",
        external_id="2607.01904",
        url="https://arxiv.org/abs/2607.01904v1",
        title="AI Writes Faster Than Humans Can Review",
        abstract="Some abstract text.",
        published_at=datetime(2026, 7, 2, tzinfo=UTC),
        extra={"categories": ["cs.SE"]},
    )
    defaults.update(overrides)
    return RawItem(**defaults)


def test_upsert_item_is_idempotent(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    raw = _raw_item()

    item_id_1, created_1 = repo.upsert_item(conn, raw)
    item_id_2, created_2 = repo.upsert_item(conn, raw)

    assert created_1 is True
    assert created_2 is False
    assert item_id_1 == item_id_2
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_upsert_item_different_external_id_creates_new_row(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    repo.upsert_item(conn, _raw_item(external_id="a"))
    repo.upsert_item(conn, _raw_item(external_id="b", url="https://arxiv.org/abs/b"))

    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 2


def test_source_state_round_trip(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    assert repo.get_source_state(conn, "arxiv:aicr") is None

    now = datetime(2026, 7, 6, 12, 0, tzinfo=UTC)
    repo.update_source_state(conn, "arxiv:aicr", last_run_at=now, cursor="abc")

    state = repo.get_source_state(conn, "arxiv:aicr")
    assert state is not None
    assert state.last_run_at == now
    assert state.cursor == "abc"


def test_register_new_topic_items_returns_only_inserted_ids(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    first_id, _ = repo.upsert_item(conn, _raw_item(external_id="first"))
    second_id, _ = repo.upsert_item(
        conn, _raw_item(external_id="second", url="https://example.com/second")
    )

    assert repo.register_new_topic_items(conn, "one", [first_id, second_id]) == {
        first_id,
        second_id,
    }
    assert repo.register_new_topic_items(conn, "one", [first_id, second_id]) == set()
    assert repo.register_new_topic_items(conn, "two", [first_id]) == {first_id}


def test_resolve_item_id_follows_dedup_chain(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    first_id, _ = repo.upsert_item(conn, _raw_item(external_id="first"))
    second_id, _ = repo.upsert_item(
        conn, _raw_item(external_id="second", url="https://example.com/second")
    )
    third_id, _ = repo.upsert_item(
        conn, _raw_item(external_id="third", url="https://example.com/third")
    )
    with conn:
        conn.execute("UPDATE items SET dup_of_item_id = ? WHERE id = ?", (second_id, first_id))
        conn.execute("UPDATE items SET dup_of_item_id = ? WHERE id = ?", (third_id, second_id))

    assert repo.resolve_item_id(conn, first_id) == third_id


def test_run_history_and_source_results(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    started = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)
    finished = datetime(2026, 7, 22, 10, 1, tzinfo=UTC)
    run_id = repo.start_run(conn, "run-once", topic_filter="aicr", started_at=started)
    repo.record_source_runs(
        conn,
        run_id,
        [
            SimpleNamespace(
                topic_id="aicr",
                source="arxiv",
                status="success",
                started_at=started,
                finished_at=finished,
                fetched_count=12,
                new_count=3,
                error=None,
            )
        ],
    )
    repo.finish_run(
        conn,
        run_id,
        "warning",
        new_count=3,
        judged_count=3,
        errors=["rss failed"],
        finished_at=finished,
    )

    run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert run["status"] == "warning"
    assert run["new_count"] == 3
    assert run["error_count"] == 1
    source = conn.execute("SELECT * FROM source_runs WHERE run_id = ?", (run_id,)).fetchone()
    assert source["source"] == "arxiv"
    assert source["fetched_count"] == 12


def test_dashboard_snapshot_is_consistent_and_not_wal(tmp_path):
    conn = db.connect(tmp_path / "live.db")
    repo.upsert_item(conn, _raw_item())
    destination = tmp_path / "dashboard.db"

    repo.export_dashboard_snapshot(conn, destination)

    snapshot = sqlite3.connect(destination)
    try:
        assert snapshot.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert snapshot.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        snapshot.close()


def test_mark_posted_registers_every_message_chunk_for_discussions(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    item_id, _ = repo.upsert_item(conn, _raw_item())
    repo.register_new_topic_items(conn, "topic", [item_id])
    repo.mark_posted(
        conn,
        "topic",
        item_id,
        None,
        [10, 11],
        datetime(2026, 8, 16, tzinfo=UTC),
        "@channel",
    )

    rows = conn.execute(
        "SELECT message_id, part_no, channel_chat_id FROM topic_item_messages ORDER BY part_no"
    ).fetchall()
    assert [(row["message_id"], row["part_no"]) for row in rows] == [(10, 0), (11, 1)]
    assert {row["channel_chat_id"] for row in rows} == {"@channel"}
