"""Единственная точка LLM-вызовов: обёртка над litellm.acompletion.

Всегда отключает reasoning/thinking (`extra_body={"reasoning": {"enabled": False}}`) —
без этого некоторые thinking-модели тратят весь max_tokens на
скрытые reasoning-токены вместо ответа. Строгий
JSON-выход валидируется pydantic, при ошибке парсинга — 1 retry с указанием,
что именно не так. Вызовы принимают упорядоченный список endpoint'ов и переходят
к следующему, если основной недоступен или не смог вернуть валидный ответ.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

import httpx
import litellm
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


class LlmError(Exception):
    """LLM не вернул валидный JSON даже после retry, либо вызов провалился."""


@dataclass(frozen=True)
class LlmEndpoint:
    """Один OpenAI-compatible LLM endpoint в упорядоченном failover route."""

    name: str
    model: str
    api_key: str | None = None
    api_base: str | None = None
    timeout_seconds: float = 300.0
    connect_timeout_seconds: float = 5.0
    disable_thinking: bool = False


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


def _clean_json(text: str) -> str:
    """Repair harmless local-model syntax noise without weakening schema validation."""
    candidate = _strip_fences(text).strip("`").strip()
    start = candidate.find("{")
    if start >= 0:
        depth = 0
        in_string = False
        escaped = False
        for index, char in enumerate(candidate[start:], start=start):
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    candidate = candidate[start : index + 1]
                    break
    return _TRAILING_COMMA_RE.sub(r"\1", candidate)


async def _acompletion(
    *,
    model: str,
    api_key: str | None,
    api_base: str | None,
    messages: list[dict],
    max_tokens: int,
    timeout_seconds: float = 300.0,
    connect_timeout_seconds: float = 5.0,
    disable_thinking: bool = False,
):
    extra_body = {"reasoning": {"enabled": False}}
    if disable_thinking:
        extra_body["chat_template_kwargs"] = {"enable_thinking": False}
    return await litellm.acompletion(
        model=model,
        api_key=api_key,
        api_base=api_base or None,
        messages=messages,
        max_tokens=max_tokens,
        timeout=httpx.Timeout(timeout_seconds, connect=connect_timeout_seconds),
        max_retries=0,
        extra_body=extra_body,
    )


def _resolve_endpoints(
    *,
    endpoints: Sequence[LlmEndpoint] | None,
    model: str | None,
    api_key: str | None,
    api_base: str | None,
) -> tuple[LlmEndpoint, ...]:
    if endpoints:
        return tuple(endpoints)
    if not model:
        raise ValueError("model or at least one LLM endpoint is required")
    return (LlmEndpoint(name="default", model=model, api_key=api_key, api_base=api_base),)


def _log_failover(routes: tuple[LlmEndpoint, ...], index: int, error: Exception | None) -> None:
    if index + 1 >= len(routes):
        return
    logger.warning(
        "LLM endpoint %s exhausted (%s); falling back to %s",
        routes[index].name,
        error,
        routes[index + 1].name,
    )


async def call_json[T: BaseModel](
    *,
    model: str | None = None,
    api_key: str | None = None,
    api_base: str | None = None,
    endpoints: Sequence[LlmEndpoint] | None = None,
    messages: list[dict],
    response_model: type[T],
    max_tokens: int = 500,
) -> T:
    """Вызвать LLM и распарсить строгий JSON-ответ в pydantic-модель response_model.
    При некорректном JSON/схеме — один retry с сообщением об ошибке в диалоге."""
    routes = _resolve_endpoints(
        endpoints=endpoints, model=model, api_key=api_key, api_base=api_base
    )
    last_error: Exception | None = None

    for route_index, endpoint in enumerate(routes):
        conversation = list(messages)
        for attempt in range(2):
            try:
                response = await _acompletion(
                    model=endpoint.model,
                    api_key=endpoint.api_key,
                    api_base=endpoint.api_base,
                    messages=conversation,
                    max_tokens=max_tokens,
                    timeout_seconds=endpoint.timeout_seconds,
                    connect_timeout_seconds=endpoint.connect_timeout_seconds,
                    disable_thinking=endpoint.disable_thinking,
                )
                content = response.choices[0].message.content or ""
            except Exception as exc:  # noqa: BLE001 — единый failover для network/API errors
                last_error = exc
                logger.warning(
                    "LLM endpoint %s call failed (attempt %d): %s",
                    endpoint.name,
                    attempt + 1,
                    exc,
                )
                # Не ждём повторного timeout основного endpoint: сразу используем fallback.
                if route_index + 1 < len(routes):
                    break
                continue

            try:
                result = response_model.model_validate_json(_clean_json(content))
                if route_index:
                    logger.info("LLM fallback endpoint %s succeeded", endpoint.name)
                return result
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = exc
                logger.warning(
                    "LLM endpoint %s returned invalid %s JSON (attempt %d): %s",
                    endpoint.name,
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
        _log_failover(routes, route_index, last_error)

    raise LlmError(
        f"LLM call for {response_model.__name__} failed after retry: {last_error}"
    ) from last_error


async def call_text(
    *,
    model: str | None = None,
    api_key: str | None = None,
    api_base: str | None = None,
    endpoints: Sequence[LlmEndpoint] | None = None,
    messages: list[dict],
    max_tokens: int = 1000,
) -> str:
    """Call an LLM for a non-JSON conversational answer with bounded retries."""
    routes = _resolve_endpoints(
        endpoints=endpoints, model=model, api_key=api_key, api_base=api_base
    )
    last_error: Exception | None = None
    for route_index, endpoint in enumerate(routes):
        for attempt in range(2):
            try:
                response = await _acompletion(
                    model=endpoint.model,
                    api_key=endpoint.api_key,
                    api_base=endpoint.api_base,
                    messages=messages,
                    max_tokens=max_tokens,
                    timeout_seconds=endpoint.timeout_seconds,
                    connect_timeout_seconds=endpoint.connect_timeout_seconds,
                    disable_thinking=endpoint.disable_thinking,
                )
                content = (response.choices[0].message.content or "").strip()
                if content:
                    if route_index:
                        logger.info("LLM fallback endpoint %s succeeded", endpoint.name)
                    return content
                last_error = ValueError("empty response")
            except Exception as exc:  # noqa: BLE001 - normalized to LlmError below
                last_error = exc
                if route_index + 1 < len(routes):
                    logger.warning(
                        "LLM endpoint %s text call failed: %s", endpoint.name, last_error
                    )
                    break
            logger.warning(
                "LLM endpoint %s text call failed (attempt %d): %s",
                endpoint.name,
                attempt + 1,
                last_error,
            )
        _log_failover(routes, route_index, last_error)

    raise LlmError(f"LLM text call failed after retry: {last_error}") from last_error
