"""Загрузка и валидация config/topics.yaml + переменных окружения."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from papyrus_rex.models import Topic

DEFAULT_TOPICS_PATH = Path("config/topics.yaml")


class Settings(BaseSettings):
    """Секреты и рантайм-параметры — только из env (в проде — systemd EnvironmentFile)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    db_path: str = "prex.db"
    dashboard_db_path: str | None = None
    telegram_bot_token: str | None = None
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_judge_model: str = "openai/gpt-5.6-luna"
    llm_summary_model: str = "openai/gpt-5.6-luna"
    llm_chat_model: str = "openai/gpt-5.6-luna"
    llm_call_budget: int = 300
    llm_concurrency: int = Field(default=1, ge=1, le=20)
    discussion_instances_file: str | None = None
    discussion_poll_timeout: int = Field(default=30, ge=5, le=50)
    discussion_history_messages: int = Field(default=12, ge=0, le=50)
    discussion_max_question_chars: int = Field(default=3000, ge=100, le=10000)
    article_context_max_chars: int = Field(default=60000, ge=3000, le=200000)
    healthcheck_url: str | None = None
    dedup_fuzzy_enabled: bool = False


class TopicsFile(BaseModel):
    topics: list[Topic]


class ConfigError(Exception):
    """Ошибка валидации конфигурации — сообщение уже человекочитаемое."""


def load_topics(path: Path | str = DEFAULT_TOPICS_PATH) -> list[Topic]:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"Файл конфигурации тем не найден: {path}")

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        parsed = TopicsFile.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"Некорректный {path}:\n{exc}") from exc

    if not parsed.topics:
        raise ConfigError(f"{path}: секция 'topics' пуста")

    ids = [t.id for t in parsed.topics]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ConfigError(f"{path}: дублирующиеся id тем: {sorted(dupes)}")

    from papyrus_rex.sources.base import SOURCE_REGISTRY

    for topic in parsed.topics:
        unknown = set(topic.sources) - set(SOURCE_REGISTRY)
        if unknown:
            raise ConfigError(
                f"Тема '{topic.id}': неизвестные источники {sorted(unknown)}, "
                f"доступны: {sorted(SOURCE_REGISTRY)}"
            )

    return parsed.topics


def load_settings() -> Settings:
    return Settings()
