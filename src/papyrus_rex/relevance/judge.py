"""LLM-судья (§6 ступень 2): строгий JSON-вердикт релевантности item'а теме."""

from __future__ import annotations

import json
from typing import Any

from papyrus_rex import llm
from papyrus_rex.config import Settings
from papyrus_rex.models import Topic, Verdict

_SIGNAL_KEYS = ("points", "upvotes", "num_comments", "categories")

_INSTRUCTIONS = (
    "Ты — судья релевантности для системы мониторинга статей по теме. "
    "Оцени, насколько материал релевантен теме, по шкале 0-10, и объясни почему. "
    "Ответь СТРОГО валидным JSON, без markdown-разметки, по схеме: "
    '{{"score": <int 0-10>, "reason": "<1-2 предложения на языке {language}>"}}. '
    "Тематические теги определяются отдельным классификатором — не добавляй их в ответ."
)


def build_judge_prompt(topic: Topic, item_row: Any) -> list[dict]:
    extra = json.loads(item_row["extra_json"] or "{}")
    signals = ", ".join(f"{key}={extra[key]}" for key in _SIGNAL_KEYS if key in extra)

    judge_instructions = (
        f"\nДополнительные критерии оценки:\n{topic.judge_instructions}\n"
        if topic.judge_instructions
        else ""
    )
    content = (
        f"{_INSTRUCTIONS.format(language=topic.language)}\n\n"
        f"Описание темы:\n{topic.description}\n\n"
        f"{judge_instructions}"
        "Материал:\n"
        f"Источник: {item_row['source']}\n"
        f"Title: {item_row['title']}\n"
        f"Abstract: {item_row['abstract'] or '(нет abstract)'}\n"
    )
    if signals:
        content += f"Сигналы: {signals}\n"

    return [{"role": "user", "content": content}]


async def judge_item(topic: Topic, item_row: Any, settings: Settings) -> Verdict:
    messages = build_judge_prompt(topic, item_row)
    return await llm.call_json(
        endpoints=settings.llm_endpoints(settings.llm_judge_model),
        messages=messages,
        response_model=Verdict,
        max_tokens=400,
    )
