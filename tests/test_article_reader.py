import json
from datetime import UTC, datetime

from papyrus_rex import article_reader, db, repo
from papyrus_rex.models import RawItem, Summary, Verdict


def _item_row(tmp_path):
    conn = db.connect(tmp_path / "reader.db")
    item_id, _ = repo.upsert_item(
        conn,
        RawItem(
            source="arxiv",
            external_id="2608.12345",
            url="https://arxiv.org/abs/2608.12345",
            title="Paper",
            abstract="abstract text",
            published_at=datetime(2026, 8, 1, tzinfo=UTC),
            extra={"authors": ["Stored Author"]},
        ),
    )
    repo.register_new_topic_items(conn, "topic", [item_id])
    repo.save_judge_verdict(conn, "topic", item_id, Verdict(score=9, reason="yes"), "pending_post")
    repo.mark_posted(
        conn,
        "topic",
        item_id,
        Summary(overview="overview", tldr=["fact"], how_to_apply="experiment"),
        42,
        datetime(2026, 8, 2, tzinfo=UTC),
        "@channel",
    )
    return conn, repo.get_discussion_item(conn, "topic", item_id)


async def test_full_article_is_extracted_and_cached(tmp_path, monkeypatch):
    conn, item = _item_row(tmp_path)
    calls = []

    async def fake_download(client, url):
        calls.append(url)
        body = " ".join(["full technical article text"] * 100)
        return (
            '<html><head><meta name="citation_author" content="Ada Researcher">'
            '<meta name="citation_author" content="Lin Scientist"></head>'
            '<body><span class="ltx_personname">Arxiv Author</span>'
            f"<article><p>{body}</p></article></body></html>",
            url,
        )

    monkeypatch.setattr(article_reader, "_download_html", fake_download)

    first = await article_reader.load_article_context(conn, item, 2000)
    second = await article_reader.load_article_context(conn, item, 2000)

    assert first.quality == "full"
    assert len(first.text) == 2000
    assert "Authors: Stored Author, Ada Researcher, Lin Scientist, Arxiv Author" in first.text
    assert "Article body:" in first.text
    assert second.text == first.text
    assert calls == ["https://arxiv.org/html/2608.12345"]


async def test_fetch_failure_falls_back_to_abstract_and_summary(tmp_path, monkeypatch):
    conn, item = _item_row(tmp_path)

    async def fail_download(client, url):
        raise RuntimeError("offline")

    monkeypatch.setattr(article_reader, "_download_html", fail_download)
    context = await article_reader.load_article_context(conn, item, 5000)

    assert context.quality == "abstract"
    assert context.text.startswith(article_reader.CONTEXT_MARKER)
    assert "Authors: Stored Author" in context.text
    assert "abstract text" in context.text
    assert "overview" in context.text
    cached = repo.get_article_context(conn, item["id"])
    assert json.loads(item["summary_json"])["how_to_apply"] == "experiment"
    assert "offline" in cached["error_text"]
