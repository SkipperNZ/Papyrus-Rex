"""Суммаризация прошедших judge item'ов с конкретным планом применения."""

from __future__ import annotations

from typing import Any

from papyrus_rex import llm
from papyrus_rex.config import Settings
from papyrus_rex.models import Summary, Topic

_INSTRUCTIONS = (
    "Ты составляешь выжимку материала для дайджеста по теме мониторинга. "
    "Ответь СТРОГО валидным JSON, без markdown-разметки, по схеме: "
    '{{"overview": "...", "tldr": ["буллет 1", "буллет 2", "буллет 3"], '
    '"how_to_apply": "..."}}. '
    "overview — связный текст-абзац на языке {language}, 100-200 слов, ОБЫЧНАЯ ПРОЗА "
    "(не список): о чём материал и что именно делают/предлагают авторы, простыми "
    "словами, для читателя, который ещё не в теме — без глубоких деталей метода. "
    "tldr — массив из 3-5 ОТДЕЛЬНЫХ элементов на языке {language} (не один длинный "
    "элемент со всей информацией!). Каждый элемент — ровно ОДИН конкретный факт "
    "(метод, результат, число), короткое предложение (не длиннее ~20 слов) — не "
    "смешивай несколько фактов в одном элементе. "
    "how_to_apply — 2-4 предложения на языке {language}: назови конкретный компонент "
    "или процесс проекта, предлагаемое изменение и проверяемый эксперимент или метрику. "
    "Не пиши общие фразы вроде «можно улучшить агента», «использовать RAG» или "
    "«улучшить prompt» без механизма и способа проверки."
)


def build_summary_prompt(topic: Topic, item_row: Any) -> list[dict]:
    application_instructions = (
        f"\nДополнительные требования к применению:\n{topic.application_instructions}\n"
        if topic.application_instructions
        else ""
    )
    content = (
        f"{_INSTRUCTIONS.format(language=topic.language)}\n\n"
        f"Описание темы:\n{topic.description}\n\n"
        f"{application_instructions}"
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
