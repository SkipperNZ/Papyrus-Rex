"""Batch multi-label classification against the closed article taxonomy."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, field_validator

from papyrus_rex import llm, repo
from papyrus_rex.config import Settings
from papyrus_rex.taxonomy import TAG_IDS, TAGS, TAXONOMY_VERSION

MAX_ABSTRACT_CHARS = 2400


class TaggedArticle(BaseModel):
    item_id: int
    tags: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, tags: list[str]) -> list[str]:
        unique = list(dict.fromkeys(tags))
        unknown = set(unique) - TAG_IDS
        if unknown:
            raise ValueError(f"unknown taxonomy tags: {sorted(unknown)}")
        return unique


class TaggingResponse(BaseModel):
    items: list[TaggedArticle]


def build_tagging_prompt(item_rows: list[Any]) -> list[dict]:
    taxonomy = [
        {
            "id": tag.id,
            "facet": tag.facet,
            "meaning": tag.description,
        }
        for tag in TAGS
    ]
    articles = [
        {
            "item_id": row["id"],
            "title": row["title"],
            "abstract": (row["abstract"] or "")[:MAX_ABSTRACT_CHARS],
        }
        for row in item_rows
    ]
    content = (
        "/no_think\n"
        "Классифицируй научные статьи по закрытой multi-label таксономии. "
        "Для каждого входного item_id верни ровно одну запись и от 0 до 4 тегов. "
        "Используй только id из TAXONOMY. Выбирай главные предметы статьи, а не каждое "
        "случайное упоминание. Не придумывай новые теги. Если ни один тег не подходит, "
        "верни пустой список. Ответ — только валидный JSON вида "
        '{"items":[{"item_id":123,"tags":["agent_memory"]}]}.\n\n'
        f"TAXONOMY:\n{json.dumps(taxonomy, ensure_ascii=False)}\n\n"
        f"ARTICLES:\n{json.dumps(articles, ensure_ascii=False)}"
    )
    return [{"role": "user", "content": content}]


async def tag_items(item_rows: list[Any], settings: Settings) -> dict[int, list[str]]:
    if not item_rows:
        return {}
    expected_ids = [row["id"] for row in item_rows]
    response = await llm.call_json(
        endpoints=settings.llm_endpoints(settings.llm_tag_model),
        messages=build_tagging_prompt(item_rows),
        response_model=TaggingResponse,
        # A fully tagged row can be surprisingly token-heavy for models that
        # split snake_case tag IDs into many tokens.  Keep enough headroom for
        # four tags per article so a valid batch is not truncated mid-JSON.
        max_tokens=max(1200, len(item_rows) * 80),
    )
    actual_ids = [item.item_id for item in response.items]
    if len(actual_ids) != len(set(actual_ids)):
        raise llm.LlmError("tagger returned duplicate item_id values")
    if set(actual_ids) != set(expected_ids):
        missing = sorted(set(expected_ids) - set(actual_ids))
        unexpected = sorted(set(actual_ids) - set(expected_ids))
        raise llm.LlmError(f"tagger item_id mismatch: missing={missing}, unexpected={unexpected}")
    return {item.item_id: item.tags for item in response.items}


async def tag_and_store_resilient(
    conn,
    item_rows: list[Any],
    settings: Settings,
    budget: llm.LlmBudget | None = None,
) -> tuple[int, list[str]]:
    """Tag a batch, splitting failures so one bad item cannot block unrelated work."""
    if not item_rows:
        return 0, []
    if budget is not None:
        if not budget.has_room():
            return 0, [f"tag: LLM call budget exhausted for {len(item_rows)} items"]
        budget.consume()
    try:
        tagged = await tag_items(item_rows, settings)
    except llm.LlmError as exc:
        if len(item_rows) > 1:
            middle = len(item_rows) // 2
            left_count, left_errors = await tag_and_store_resilient(
                conn, item_rows[:middle], settings, budget
            )
            right_count, right_errors = await tag_and_store_resilient(
                conn, item_rows[middle:], settings, budget
            )
            return left_count + right_count, left_errors + right_errors
        item_id = item_rows[0]["id"]
        repo.save_item_tagging_error(conn, item_id, TAXONOMY_VERSION, str(exc))
        return 0, [f"tag:{item_id}: {exc}"]

    repo.save_item_tag_batch(conn, tagged, TAXONOMY_VERSION)
    return len(tagged), []
