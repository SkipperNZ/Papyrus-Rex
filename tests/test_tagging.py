import json

import pytest
from pydantic import ValidationError

from papyrus_rex import db, llm, repo
from papyrus_rex.config import Settings
from papyrus_rex.models import RawItem
from papyrus_rex.tagging import (
    TaggedArticle,
    TaggingResponse,
    build_tagging_prompt,
    tag_items,
)
from papyrus_rex.taxonomy import TAG_IDS, TAGS, TAXONOMY_VERSION


def _row(item_id=7):
    return {
        "id": item_id,
        "title": "Persistent memory for coding agents",
        "abstract": "An episodic memory layer improves long-horizon software tasks.",
    }


def test_taxonomy_ids_and_hashtags_are_unique():
    assert len(TAGS) == 30
    assert len(TAG_IDS) == len(TAGS)
    assert len({tag.hashtag for tag in TAGS}) == len(TAGS)


def test_build_tagging_prompt_contains_closed_taxonomy_and_articles():
    content = build_tagging_prompt([_row()])[0]["content"]
    assert content.startswith("/no_think")
    assert "agent_memory" in content
    assert "Persistent memory for coding agents" in content
    assert "от 0 до 4 тегов" in content


def test_tagged_article_rejects_unknown_tag():
    with pytest.raises(ValidationError, match="unknown taxonomy tags"):
        TaggedArticle(item_id=1, tags=["invented_tag"])


async def test_tag_items_calls_llm_and_validates_all_ids(monkeypatch):
    captured = {}

    async def fake_call_json(*, endpoints, messages, response_model, max_tokens):
        captured["response_model"] = response_model
        captured["max_tokens"] = max_tokens
        return TaggingResponse(items=[TaggedArticle(item_id=7, tags=["agent_memory"])])

    monkeypatch.setattr(llm, "call_json", fake_call_json)
    result = await tag_items([_row()], Settings(_env_file=None))

    assert result == {7: ["agent_memory"]}
    assert captured["response_model"] is TaggingResponse
    assert captured["max_tokens"] >= 1200


async def test_tag_items_rejects_missing_ids(monkeypatch):
    async def fake_call_json(**kwargs):
        return TaggingResponse(items=[])

    monkeypatch.setattr(llm, "call_json", fake_call_json)
    with pytest.raises(llm.LlmError, match=r"missing=\[7\]"):
        await tag_items([_row()], Settings(_env_file=None))


def test_repo_persists_versioned_item_tags_and_exposes_them_for_posting(tmp_path):
    conn = db.connect(tmp_path / "tags.db")
    raw = RawItem.model_validate(
        {
            "source": "test",
            "external_id": "one",
            "url": "https://example.com/one",
            "title": "Memory",
            "abstract": "Agent memory",
            "published_at": "2026-08-22T00:00:00Z",
        }
    )
    item_id, _ = repo.upsert_item(conn, raw)
    repo.register_new_topic_items(conn, "aicr", [item_id])

    assert [row["id"] for row in repo.get_items_needing_tagging(conn, TAXONOMY_VERSION)] == [
        item_id
    ]

    repo.save_item_tags(
        conn,
        item_id,
        ["agent_memory", "agent_reliability"],
        TAXONOMY_VERSION,
    )
    assert repo.get_item_tags(conn, item_id) == ["agent_memory", "agent_reliability"]
    assert repo.get_items_needing_tagging(conn, TAXONOMY_VERSION) == []

    repo.update_topic_item_status(conn, "aicr", item_id, "pending_post")
    row = repo.get_items_pending_post(conn, "aicr", TAXONOMY_VERSION)[0]
    assert set(json.loads(row["tags_json"])) == {"agent_memory", "agent_reliability"}
