from papyrus_rex import llm
from papyrus_rex.config import Settings
from papyrus_rex.models import Summary, Topic
from papyrus_rex.summarize import build_summary_prompt, summarize_item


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
    defaults = dict(title="Some paper", abstract="Some abstract text.")
    defaults.update(overrides)
    return defaults


def test_build_summary_prompt_includes_description_title_and_abstract():
    content = build_summary_prompt(_topic(), _row())[0]["content"]
    assert "LLM-агенты для code review." in content
    assert "Some paper" in content
    assert "Some abstract text." in content
    assert "на языке ru" in content
    assert '"how_to_apply"' in content
    assert "проверяемый эксперимент или метрику" in content


def test_build_summary_prompt_includes_topic_application_instructions():
    topic = _topic(application_instructions="Назови target component и baseline.")

    content = build_summary_prompt(topic, _row())[0]["content"]

    assert "Назови target component и baseline." in content


def test_build_summary_prompt_handles_missing_abstract():
    content = build_summary_prompt(_topic(), _row(abstract=None))[0]["content"]
    assert "нет abstract" in content


async def test_summarize_item_calls_llm_and_returns_summary(monkeypatch):
    captured = {}

    async def fake_call_json(*, endpoints, messages, response_model, max_tokens):
        captured["endpoints"] = endpoints
        captured["response_model"] = response_model
        return Summary(overview="o", tldr=["a", "b"], how_to_apply="c")

    monkeypatch.setattr(llm, "call_json", fake_call_json)

    settings = Settings(_env_file=None, llm_summary_model="test/summary-model")
    summary = await summarize_item(_topic(), _row(), settings)

    assert summary.tldr == ["a", "b"]
    assert captured["endpoints"][0].model == "test/summary-model"
    assert captured["response_model"] is Summary


def test_summary_accepts_legacy_why_relevant_json():
    summary = Summary.model_validate_json('{"overview":"o","tldr":["a"],"why_relevant":"legacy"}')

    assert summary.how_to_apply == "legacy"
    assert "how_to_apply" in summary.model_dump_json()
