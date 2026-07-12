"""Суммаризация (§6 ступень 3) — только для item'ов, прошедших judge
(status=pending_post). TL;DR + "почему релевантно" привязаны к описанию темы."""

from __future__ import annotations

from typing import Any

from papyrus_rex import llm
from papyrus_rex.config import Settings
from papyrus_rex.models import Summary, Topic

_INSTRUCTIONS = (
    "Ты составляешь выжимку материала для дайджеста по теме мониторинга. "
    "Ответь СТРОГО валидным JSON, без markdown-разметки, по схеме: "
    '{{"overview": "...", "tldr": ["буллет 1", "буллет 2", "буллет 3"], "why_relevant": "..."}}. '
    "overview — связный текст-абзац на языке {language}, 100-200 слов, ОБЫЧНАЯ ПРОЗА "
    "(не список): о чём материал и что именно делают/предлагают авторы, простыми "
    "словами, для читателя, который ещё не в теме — без глубоких деталей метода. "
    "tldr — массив из 3-5 ОТДЕЛЬНЫХ элементов на языке {language} (не один длинный "
    "элемент со всей информацией!). Каждый элемент — ровно ОДИН конкретный факт "
    "(метод, результат, число), короткое предложение (не длиннее ~20 слов) — не "
    "смешивай несколько фактов в одном элементе. "
    "why_relevant — 1-2 предложения на языке {language}, привязка к описанию темы."
)


def build_summary_prompt(topic: Topic, item_row: Any) -> list[dict]:
    content = (
        f"{_INSTRUCTIONS.format(language=topic.language)}\n\n"
        f"Описание темы:\n{topic.description}\n\n"
        "Материал:\n"
        f"Title: {item_row['title']}\n"
        f"Abstract: {item_row['abstract'] or '(нет abstract)'}\n"
    )
    return [{"role": "user", "content": content}]


async def summarize_item(topic: Topic, item_row: Any, settings: Settings) -> Summary:
    messages = build_summary_prompt(topic, item_row)
    return await llm.call_json(
        model=settings.llm_summary_model,
        api_key=settings.llm_api_key,
        api_base=settings.llm_base_url,
        messages=messages,
        response_model=Summary,
        max_tokens=900,
    )
