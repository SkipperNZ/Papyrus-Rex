from datetime import UTC, datetime

from fastapi.testclient import TestClient

from papyrus_rex import db, repo, web
from papyrus_rex.article_reader import ArticleContext
from papyrus_rex.config import Settings
from papyrus_rex.models import RawItem, Verdict
from papyrus_rex.taxonomy import TAXONOMY_VERSION


def _item(external_id: str, title: str, day: int) -> RawItem:
    return RawItem(
        source="arxiv",
        external_id=external_id,
        url=f"https://arxiv.org/abs/{external_id}",
        title=title,
        abstract=f"Abstract for {title}",
        published_at=datetime(2026, 8, day, tzinfo=UTC),
        extra={"authors": ["Ada Lovelace"]},
    )


def _app(tmp_path):
    db_path = tmp_path / "prex.db"
    topics_path = tmp_path / "topics.yaml"
    topics_path.write_text(
        """
topics:
  - id: test
    name: Test Research
    description: Test articles
    telegram_chat_id: "@test_digest"
    sources: {}
""".strip(),
        encoding="utf-8",
    )
    instances_path = tmp_path / "instances.yaml"
    instances_path.write_text(
        f"instances:\n  - id: test\n    db_path: {db_path.as_posix()}\n"
        f"    topics_path: {topics_path.as_posix()}\n",
        encoding="utf-8",
    )

    conn = db.connect(db_path)
    older_id, _ = repo.upsert_item(conn, _item("old", "Memory for agents", 1))
    newer_id, _ = repo.upsert_item(conn, _item("new", "Secure code review", 20))
    repo.register_new_topic_items(conn, "test", [older_id, newer_id])
    repo.save_judge_verdict(conn, "test", older_id, Verdict(score=7, reason="useful"), "judged_out")
    repo.save_judge_verdict(
        conn, "test", newer_id, Verdict(score=10, reason="excellent"), "pending_post"
    )
    repo.save_item_tags(conn, older_id, ["agent_memory"], TAXONOMY_VERSION)
    repo.save_item_tags(conn, newer_id, ["code_review", "agent_security"], TAXONOMY_VERSION)
    repo.mark_posted(
        conn,
        "test",
        newer_id,
        None,
        42,
        datetime(2026, 8, 21, tzinfo=UTC),
        "@test_digest",
    )
    repo.save_discussion_thread(
        conn,
        chat_id=-1001,
        thread_id=84,
        topic="test",
        item_id=newer_id,
        channel_chat_id="@test_digest",
        channel_message_id=42,
    )
    conn.close()

    settings = Settings(_env_file=None, web_instances_file=str(instances_path))
    return web.create_app(settings), newer_id


def test_catalog_filters_sorts_and_builds_telegram_link(tmp_path):
    app, newer_id = _app(tmp_path)
    client = TestClient(app)

    instances = client.get("/api/instances").json()
    assert instances["instances"] == [{"id": "test", "name": "Test Research", "article_count": 2}]

    response = client.get(
        "/api/instances/test/articles",
        params=[("tags", "agent_security"), ("min_score", "9"), ("sort", "rating_desc")],
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1
    assert payload["items"][0]["id"] == newer_id
    assert payload["items"][0]["score"] == 10

    detail = client.get(f"/api/instances/test/articles/{newer_id}").json()
    assert detail["authors"] == ["Ada Lovelace"]
    assert detail["telegram_url"] == "https://t.me/test_digest/42?comment=84"
    assert {tag["id"] for tag in detail["tags"]} == {"code_review", "agent_security"}

    ascending = client.get("/api/instances/test/articles", params={"sort": "rating_asc"}).json()
    assert [item["score"] for item in ascending["items"]] == [7, 10]


def test_web_question_uses_article_context_and_persists_history(tmp_path, monkeypatch):
    app, item_id = _app(tmp_path)
    calls = []

    async def fake_context(conn, item_row, max_chars):
        return ArticleContext("Full article text", "full", item_row["url"])

    async def fake_call_text(*, endpoints, messages, max_tokens):
        calls.append(messages)
        return "Grounded answer"

    monkeypatch.setattr(web, "load_article_context", fake_context)
    monkeypatch.setattr(web.llm, "call_text", fake_call_text)
    client = TestClient(app)

    first = client.post(
        f"/api/instances/test/articles/{item_id}/questions",
        json={"text": "What was measured?"},
    )
    assert first.status_code == 200
    first_payload = first.json()
    assert first_payload["answer"] == "Grounded answer"
    assert [message["role"] for message in first_payload["messages"]] == [
        "user",
        "assistant",
    ]

    second = client.post(
        f"/api/instances/test/articles/{item_id}/questions",
        json={
            "text": "And the limitations?",
            "conversation_id": first_payload["conversation_id"],
        },
    )
    assert second.status_code == 200
    assert len(second.json()["messages"]) == 4
    assert any(message["content"] == "Grounded answer" for message in calls[1])

    restored = client.get(
        f"/api/instances/test/articles/{item_id}/conversations/{first_payload['conversation_id']}"
    )
    assert restored.status_code == 200
    assert len(restored.json()["messages"]) == 4
