"""Pydantic-модели: сырые данные источников, конфиг тем, вердикты judge/summarize."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, Field


class RawItem(BaseModel):
    """То, что возвращает источник (BaseSource.fetch), до дедупа и релевантности."""

    source: str
    external_id: str
    url: str
    title: str
    abstract: str | None = None
    published_at: datetime
    extra: dict[str, Any] = Field(default_factory=dict)


class Verdict(BaseModel):
    """Строгий JSON-ответ LLM-судьи (§6 ступень 2)."""

    score: int = Field(ge=0, le=10)
    reason: str
    tags: list[str] = Field(default_factory=list)


class Summary(BaseModel):
    """Строгий JSON-ответ суммаризации (§6 ступень 3)."""

    overview: str
    tldr: list[str]
    how_to_apply: str = Field(validation_alias=AliasChoices("how_to_apply", "why_relevant"))


class Topic(BaseModel):
    """Одна запись из config/topics.yaml — тема мониторинга (§8)."""

    id: str
    name: str
    language: str = "en"
    description: str
    judge_instructions: str | None = None
    application_instructions: str | None = None
    keywords: list[str] = Field(default_factory=list)
    negative_keywords: list[str] = Field(default_factory=list)
    sources: dict[str, dict[str, Any]] = Field(default_factory=dict)
    judge_threshold: int = 6
    mode: Literal["stream", "digest"] = "stream"
    telegram_chat_id: str
    initial_backfill_days: int = 30
    poll_interval_hours: int = 24
    digest_top_n: int = 10
