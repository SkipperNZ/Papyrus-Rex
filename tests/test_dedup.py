import json
from datetime import UTC, datetime, timedelta

from papyrus_rex import db, dedup, repo
from papyrus_rex.models import RawItem


def _item(**overrides) -> RawItem:
    defaults = dict(
        source="arxiv",
        external_id="2607.01904",
        url="https://arxiv.org/abs/2607.01904v1",
        title="AI Writes Faster Than Humans Can Review",
        abstract="A fairly long abstract with plenty of detail about the study.",
        published_at=datetime(2026, 7, 2, tzinfo=UTC),
        extra={},
    )
    defaults.update(overrides)
    return RawItem(**defaults)


def test_canonicalize_url_strips_tracking_and_www():
    assert dedup.canonicalize_url("https://www.Example.com/Post/?utm_source=x&b=2") == (
        "https://example.com/Post?b=2"
    )


def test_normalize_title_lowercases_and_strips_punctuation():
    assert dedup.normalize_title("  AI Writes Faster!  Than Humans?  ") == (
        "ai writes faster than humans"
    )


def test_extract_arxiv_id_strips_version():
    assert dedup.extract_arxiv_id("https://arxiv.org/abs/2607.01904v2") == "2607.01904"
    assert dedup.extract_arxiv_id(None, "no id here", "2606.12345") == "2606.12345"
    assert dedup.extract_arxiv_id(None, None) is None


def test_collapse_by_arxiv_id_prefers_arxiv_and_merges_extra(tmp_path):
    conn = db.connect(tmp_path / "test.db")

    arxiv_id, _ = repo.upsert_item(conn, _item(source="arxiv", extra={}))
    hf_id, _ = repo.upsert_item(
        conn,
        _item(
            source="hf_papers",
            external_id="2607.01904",
            url="https://huggingface.co/papers/2607.01904",
            abstract="short",
            extra={"upvotes": 42},
        ),
    )

    collapsed = dedup.collapse_new_items(conn, [arxiv_id, hf_id])

    survivor_id = conn.execute(
        "SELECT dup_of_item_id FROM items WHERE id = ?", (hf_id,)
    ).fetchone()[0]
    assert survivor_id == arxiv_id
    assert collapsed == {hf_id: arxiv_id}

    survivor_extra = json.loads(
        conn.execute("SELECT extra_json FROM items WHERE id = ?", (arxiv_id,)).fetchone()[0]
    )
    assert survivor_extra["merged"] == [
        {
            "source": "hf_papers",
            "url": "https://huggingface.co/papers/2607.01904",
            "upvotes": 42,
        }
    ]


def test_collapse_by_canonical_url(tmp_path):
    conn = db.connect(tmp_path / "test.db")

    a_id, _ = repo.upsert_item(
        conn,
        _item(
            source="rss",
            external_id="a",
            url="https://blog.example.com/post?utm_source=twitter",
            title="Some Blog Post",
        ),
    )
    b_id, _ = repo.upsert_item(
        conn,
        _item(
            source="hackernews",
            external_id="b",
            url="https://blog.example.com/post",
            title="Some Blog Post (different case)",
            extra={"points": 55},
        ),
    )

    collapsed = dedup.collapse_new_items(conn, [a_id, b_id])
    assert b_id in collapsed


def test_collapse_by_title_within_14_days_but_not_outside(tmp_path):
    conn = db.connect(tmp_path / "test.db")

    a_id, _ = repo.upsert_item(
        conn,
        _item(
            source="rss",
            external_id="a",
            url="https://a.example.com/x",
            title="Exact Same Title Here",
            published_at=datetime(2026, 7, 1, tzinfo=UTC),
        ),
    )
    b_id, _ = repo.upsert_item(
        conn,
        _item(
            source="hackernews",
            external_id="b",
            url="https://b.example.com/y",
            title="Exact Same Title Here",
            published_at=datetime(2026, 7, 1, tzinfo=UTC) + timedelta(days=10),
        ),
    )
    c_id, _ = repo.upsert_item(
        conn,
        _item(
            source="hackernews",
            external_id="c",
            url="https://c.example.com/z",
            title="Exact Same Title Here",
            published_at=datetime(2026, 7, 1, tzinfo=UTC) + timedelta(days=30),
        ),
    )

    collapsed = dedup.collapse_new_items(conn, [a_id, b_id, c_id])
    assert b_id in collapsed
    assert c_id not in collapsed


def test_no_duplicate_found_returns_none(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    item_id, _ = repo.upsert_item(conn, _item())
    assert dedup.find_duplicate_of(conn, item_id) is None
    assert dedup.collapse_new_items(conn, [item_id]) == {}


def test_fuzzy_dedup_disabled_by_default_does_not_collapse_reordered_titles(tmp_path):
    conn = db.connect(tmp_path / "test.db")

    a_id, _ = repo.upsert_item(
        conn,
        _item(
            source="rss",
            external_id="a",
            url="https://a.example.com/x",
            title="AI Code Review Tools Improve Developer Productivity Significantly",
        ),
    )
    b_id, _ = repo.upsert_item(
        conn,
        _item(
            source="hackernews",
            external_id="b",
            url="https://b.example.com/y",
            title="AI Code Review Tools Significantly Improve Developer Productivity",
        ),
    )

    collapsed = dedup.collapse_new_items(conn, [a_id, b_id])  # fuzzy_enabled=False (дефолт)
    assert collapsed == {}


def test_fuzzy_dedup_enabled_collapses_reordered_titles(tmp_path):
    conn = db.connect(tmp_path / "test.db")

    a_id, _ = repo.upsert_item(
        conn,
        _item(
            source="rss",
            external_id="a",
            url="https://a.example.com/x",
            title="AI Code Review Tools Improve Developer Productivity Significantly",
        ),
    )
    b_id, _ = repo.upsert_item(
        conn,
        _item(
            source="hackernews",
            external_id="b",
            url="https://b.example.com/y",
            title="AI Code Review Tools Significantly Improve Developer Productivity",
        ),
    )

    collapsed = dedup.collapse_new_items(conn, [a_id, b_id], fuzzy_enabled=True)
    assert b_id in collapsed


def test_fuzzy_dedup_enabled_does_not_collapse_dissimilar_titles(tmp_path):
    conn = db.connect(tmp_path / "test.db")

    a_id, _ = repo.upsert_item(
        conn,
        _item(
            source="rss",
            external_id="a",
            url="https://a.example.com/x",
            title="A Completely Unrelated Article About Gardening",
        ),
    )
    b_id, _ = repo.upsert_item(
        conn,
        _item(
            source="hackernews",
            external_id="b",
            url="https://b.example.com/y",
            title="Some Other Story About Deep Sea Fishing",
        ),
    )

    collapsed = dedup.collapse_new_items(conn, [a_id, b_id], fuzzy_enabled=True)
    assert collapsed == {}
