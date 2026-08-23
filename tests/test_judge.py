import json

from papyrus_rex import llm
from papyrus_rex.config import Settings
from papyrus_rex.models import Topic, Verdict
from papyrus_rex.relevance.judge import build_judge_prompt, judge_item


def _topic(**overrides) -> Topic:
    defaults = dict(
        id="aicr",
        name="AI Code Review",
        language="ru",
        description="LLM-агенты для code review.",
        telegram_chat_id="-100",
    )
    defaults.update(overrides)
    return Topic(**defaults)


def _row(**overrides):
    defaults = dict(
        source="hackernews",
        title="A new AI code review tool",
        abstract="Discusses automated review of pull requests.",
        extra_json=json.dumps({"points": 42, "num_comments": 5}),
    )
    defaults.update(overrides)
    return defaults


def test_build_judge_prompt_includes_description_title_abstract_and_signals():
    messages = build_judge_prompt(_topic(), _row())
    content = messages[0]["content"]

    assert "LLM-агенты для code review." in content
    assert "A new AI code review tool" in content
    assert "Discusses automated review of pull requests." in content
    assert "points=42" in content
    assert "на языке ru" in content


def test_build_judge_prompt_handles_missing_abstract_and_signals():
    messages = build_judge_prompt(_topic(), _row(abstract=None, extra_json="{}"))
    content = messages[0]["content"]
    assert "нет abstract" in content


async def test_judge_item_calls_llm_and_returns_verdict(monkeypatch):
    captured = {}

    async def fake_call_json(*, endpoints, messages, response_model, max_tokens):
        captured["endpoints"] = endpoints
        captured["response_model"] = response_model
        return Verdict(score=8, reason="Прямо в тему", tags=["code-review"])

    monkeypatch.setattr(llm, "call_json", fake_call_json)

    settings = Settings(_env_file=None, llm_judge_model="test/model", llm_api_key="k")
    verdict = await judge_item(_topic(), _row(), settings)

    assert verdict.score == 8
    assert captured["endpoints"][0].model == "test/model"
    assert captured["endpoints"][0].api_key == "k"
    assert captured["response_model"] is Verdict
