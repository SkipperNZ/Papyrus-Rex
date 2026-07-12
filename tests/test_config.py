import pytest

from papyrus_rex.config import ConfigError, load_topics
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
