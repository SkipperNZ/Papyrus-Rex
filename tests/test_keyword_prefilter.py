import json

from papyrus_rex.models import Topic
from papyrus_rex.relevance.keyword import passes_prefilter


def _topic(**overrides) -> Topic:
    defaults = dict(
        id="t1",
        name="Test",
        description="desc",
        telegram_chat_id="-100",
        keywords=["code review", "static analysis"],
        negative_keywords=["hiring", "webinar"],
        sources={"hackernews": {"min_points": 5}},
    )
    defaults.update(overrides)
    return Topic(**defaults)


def _row(**overrides):
    defaults = dict(
        title="A new tool for code review automation",
        abstract="This paper studies static analysis and LLMs.",
        source="arxiv",
        extra_json="{}",
    )
    defaults.update(overrides)
    return defaults


def test_passes_when_keyword_present():
    assert passes_prefilter(_topic(), _row())


def test_fails_when_no_keyword_matches():
    row = _row(title="Unrelated topic", abstract="Nothing relevant here at all.")
    assert not passes_prefilter(_topic(), row)


def test_fails_on_negative_keyword_even_if_keyword_present():
    row = _row(title="Code review webinar announcement")
    assert not passes_prefilter(_topic(), row)


def test_empty_keywords_list_means_no_filtering():
    topic = _topic(keywords=[])
    row = _row(title="Completely unrelated", abstract="Nothing to do with the topic.")
    assert passes_prefilter(topic, row)


def test_hackernews_min_points_filters_low_score():
    topic = _topic()
    row = _row(source="hackernews", extra_json=json.dumps({"points": 2}))
    assert not passes_prefilter(topic, row)


def test_hackernews_min_points_passes_high_score():
    topic = _topic()
    row = _row(source="hackernews", extra_json=json.dumps({"points": 50}))
    assert passes_prefilter(topic, row)


def test_min_points_ignored_for_non_hackernews_source():
    topic = _topic()
    row = _row(source="arxiv", extra_json=json.dumps({"points": 0}))
    assert passes_prefilter(topic, row)
