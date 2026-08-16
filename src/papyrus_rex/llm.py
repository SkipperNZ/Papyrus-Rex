"""Единственная точка LLM-вызовов: обёртка над litellm.acompletion.

Всегда отключает reasoning/thinking (`extra_body={"reasoning": {"enabled": False}}`) —
без этого некоторые thinking-модели тратят весь max_tokens на
скрытые reasoning-токены вместо ответа. Строгий
JSON-выход валидируется pydantic, при ошибке парсинга — 1 retry с указанием,
что именно не так.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

import litellm
from pydantic import BaseModel, ValidationError
from tenacity import retry, stop_after_attempt, wait_exponential

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class LlmError(Exception):
    """LLM не вернул валидный JSON даже после retry, либо вызов провалился."""


@dataclass
class LlmBudget:
    """Предохранитель от неожиданного счёта — лимит LLM-вызовов на прогон (§6)."""

    limit: int
    used: int = 0

    def has_room(self) -> bool:
        return self.used < self.limit

    def consume(self) -> None:
        self.used += 1


def _strip_fences(text: str) -> str:
    return _FENCE_RE.sub("", text).strip()


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=True,
)
async def _acompletion(
    *, model: str, api_key: str | None, api_base: str | None, messages: list[dict], max_tokens: int
):
    return await litellm.acompletion(
        model=model,
        api_key=api_key,
        api_base=api_base or None,
        messages=messages,
        max_tokens=max_tokens,
        extra_body={"reasoning": {"enabled": False}},
    )


async def call_json[T: BaseModel](
    *,
    model: str,
    api_key: str | None,
    api_base: str | None,
    messages: list[dict],
    response_model: type[T],
    max_tokens: int = 500,
) -> T:
    """Вызвать LLM и распарсить строгий JSON-ответ в pydantic-модель response_model.
    При некорректном JSON/схеме — один retry с сообщением об ошибке в диалоге."""
    conversation = list(messages)
    last_error: Exception | None = None

    for attempt in range(2):
        try:
            response = await _acompletion(
                model=model,
                api_key=api_key,
                api_base=api_base,
                messages=conversation,
                max_tokens=max_tokens,
            )
        except Exception as exc:  # noqa: BLE001 — сетевые/API-ошибки тоже уходят в LlmError,
            # это единая точка отказа для вызывающего кода (pipeline ловит только LlmError)
            last_error = exc
            logger.warning("LLM call failed (attempt %d): %s", attempt + 1, exc)
            continue  # ретрай с тем же диалогом — это не про формат ответа

        content = response.choices[0].message.content or ""
        try:
            return response_model.model_validate_json(_strip_fences(content))
        except (json.JSONDecodeError, ValidationError) as exc:
            last_error = exc
            logger.warning(
                "LLM returned invalid %s JSON (attempt %d): %s",
                response_model.__name__,
                attempt + 1,
                exc,
            )
            conversation = [
                *conversation,
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": (
                        f"Твой предыдущий ответ не распарсился как валидный JSON: {exc}. "
                        "Верни ТОЛЬКО валидный JSON без markdown-разметки, строго по схеме."
                    ),
                },
            ]

    raise LlmError(
        f"LLM call for {response_model.__name__} failed after retry: {last_error}"
    ) from last_error


async def call_text(
    *,
    model: str,
    api_key: str | None,
    api_base: str | None,
    messages: list[dict],
    max_tokens: int = 1000,
) -> str:
    """Call an LLM for a non-JSON conversational answer with bounded retries."""
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            response = await _acompletion(
                model=model,
                api_key=api_key,
                api_base=api_base,
                messages=messages,
                max_tokens=max_tokens,
            )
            content = (response.choices[0].message.content or "").strip()
            if content:
                return content
            last_error = ValueError("empty response")
        except Exception as exc:  # noqa: BLE001 - normalized to LlmError below
            last_error = exc
        logger.warning("LLM text call failed (attempt %d): %s", attempt + 1, last_error)

    raise LlmError(f"LLM text call failed after retry: {last_error}") from last_error
