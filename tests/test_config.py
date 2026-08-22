import pytest

from papyrus_rex.config import ConfigError, Settings, load_topics
from papyrus_rex.sources import (  # noqa: F401 — регистрируют источники в SOURCE_REGISTRY
    arxiv,
    hackernews,
    hf_papers,
    rss,
)


def test_load_real_topics_yaml():
    topics = load_topics("config/topics.yaml")
    assert len(topics) == 1
    aicr = topics[0]
    assert aicr.id == "aicr"
    assert aicr.initial_backfill_days == 30
    assert aicr.poll_interval_hours == 24
    assert "arxiv" in aicr.sources


def test_missing_file_raises_config_error(tmp_path):
    with pytest.raises(ConfigError, match="не найден"):
        load_topics(tmp_path / "does_not_exist.yaml")


def test_unknown_source_raises_config_error(tmp_path):
    path = tmp_path / "topics.yaml"
    path.write_text(
        """
topics:
  - id: t1
    name: Test
    description: desc
    telegram_chat_id: "-100"
    sources:
      totally_unknown_source: {}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="неизвестные источники"):
        load_topics(path)


def test_missing_required_field_raises_config_error(tmp_path):
    path = tmp_path / "topics.yaml"
    path.write_text(
        """
topics:
  - id: t1
    name: Test
    description: desc
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError):
        load_topics(path)


def test_duplicate_topic_ids_raise_config_error(tmp_path):
    path = tmp_path / "topics.yaml"
    path.write_text(
        """
topics:
  - id: t1
    name: Test
    description: desc
    telegram_chat_id: "-100"
  - id: t1
    name: Test 2
    description: desc
    telegram_chat_id: "-200"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="дублирующиеся"):
        load_topics(path)


def test_settings_build_primary_and_fallback_llm_route():
    settings = Settings(
        _env_file=None,
        llm_primary_model="openai/local-qwen",
        llm_primary_base_url="http://local.test/v1",
        llm_primary_api_key="local-key",
        llm_fallback_model="openai/fallback",
        llm_fallback_base_url="https://fallback.test/v1",
        llm_fallback_api_key="fallback-key",
    )

    endpoints = settings.llm_endpoints("unused/legacy")

    assert [endpoint.name for endpoint in endpoints] == ["primary", "fallback"]
    assert [endpoint.model for endpoint in endpoints] == [
        "openai/local-qwen",
        "openai/fallback",
    ]
    assert endpoints[0].connect_timeout_seconds == 5
    assert endpoints[1].api_key == "fallback-key"


def test_settings_keep_legacy_single_endpoint_compatible():
    settings = Settings(
        _env_file=None,
        llm_api_key="legacy-key",
        llm_base_url="https://legacy.test/v1",
    )

    endpoints = settings.llm_endpoints("legacy/model")

    assert len(endpoints) == 1
    assert endpoints[0].name == "legacy"
    assert endpoints[0].model == "legacy/model"
    assert endpoints[0].api_key == "legacy-key"
