from datetime import UTC, datetime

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
