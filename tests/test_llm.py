import pytest
from pydantic import BaseModel

from papyrus_rex import llm


class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)


class FakeResponse:
    def __init__(self, content: str):
        self.choices = [_Choice(content)]


class Verdict(BaseModel):
    score: int
    reason: str


def test_budget_has_room_and_consume():
    budget = llm.LlmBudget(limit=2)
    assert budget.has_room()
    budget.consume()
    assert budget.has_room()
    budget.consume()
    assert not budget.has_room()


def test_budget_zero_limit_has_no_room():
    assert not llm.LlmBudget(limit=0).has_room()


async def test_call_json_parses_valid_response(monkeypatch):
    async def fake_acompletion(**kwargs):
        assert kwargs["extra_body"] == {"reasoning": {"enabled": False}}
        return FakeResponse('{"score": 7, "reason": "ok"}')

    monkeypatch.setattr(llm.litellm, "acompletion", fake_acompletion)

    result = await llm.call_json(
        model="m",
        api_key="k",
        api_base=None,
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )
    assert result == Verdict(score=7, reason="ok")


async def test_endpoint_can_disable_qwen_chat_template_thinking(monkeypatch):
    async def fake_acompletion(**kwargs):
        assert kwargs["extra_body"] == {
            "reasoning": {"enabled": False},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        return FakeResponse('{"score": 7, "reason": "ok"}')

    monkeypatch.setattr(llm.litellm, "acompletion", fake_acompletion)
    endpoint = llm.LlmEndpoint("local", "openai/qwen", disable_thinking=True)

    result = await llm.call_json(
        endpoints=[endpoint],
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )

    assert result.score == 7


async def test_call_json_strips_markdown_fences(monkeypatch):
    async def fake_acompletion(**kwargs):
        return FakeResponse('```json\n{"score": 3, "reason": "fenced"}\n```')

    monkeypatch.setattr(llm.litellm, "acompletion", fake_acompletion)

    result = await llm.call_json(
        model="m",
        api_key="k",
        api_base=None,
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )
    assert result == Verdict(score=3, reason="fenced")


@pytest.mark.parametrize(
    "content",
    [
        '{"score": 3, "reason": "trailing"}`',
        '{"score": 3, "reason": "trailing"} extra text',
        '{"score": 3, "reason": "comma",}',
    ],
)
async def test_call_json_repairs_common_local_model_json_noise(monkeypatch, content):
    calls = 0

    async def fake_acompletion(**kwargs):
        nonlocal calls
        calls += 1
        return FakeResponse(content)

    monkeypatch.setattr(llm.litellm, "acompletion", fake_acompletion)
    result = await llm.call_json(
        model="m",
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )

    assert result.score == 3
    assert calls == 1


async def test_call_json_retries_once_on_bad_json_then_succeeds(monkeypatch):
    calls = []

    async def fake_acompletion(**kwargs):
        calls.append(kwargs["messages"])
        if len(calls) == 1:
            return FakeResponse("not json at all")
        return FakeResponse('{"score": 5, "reason": "fixed"}')

    monkeypatch.setattr(llm.litellm, "acompletion", fake_acompletion)

    result = await llm.call_json(
        model="m",
        api_key="k",
        api_base=None,
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )
    assert result == Verdict(score=5, reason="fixed")
    assert len(calls) == 2
    # второй вызов должен содержать исходный диалог + пояснение об ошибке
    assert len(calls[1]) > len(calls[0])


async def test_call_json_raises_llm_error_after_exhausting_retry(monkeypatch):
    async def fake_acompletion(**kwargs):
        return FakeResponse("still not json")

    monkeypatch.setattr(llm.litellm, "acompletion", fake_acompletion)

    with pytest.raises(llm.LlmError):
        await llm.call_json(
            model="m",
            api_key="k",
            api_base=None,
            messages=[{"role": "user", "content": "x"}],
            response_model=Verdict,
        )


async def test_call_json_wraps_network_errors_as_llm_error(monkeypatch):
    async def fake_acompletion(**kwargs):
        raise ConnectionError("Cannot connect to host openrouter.ai:443")

    monkeypatch.setattr(llm.litellm, "acompletion", fake_acompletion)

    with pytest.raises(llm.LlmError, match="openrouter.ai"):
        await llm.call_json(
            model="m",
            api_key="k",
            api_base=None,
            messages=[{"role": "user", "content": "x"}],
            response_model=Verdict,
        )


async def test_call_text_returns_non_empty_answer(monkeypatch):
    async def fake_acompletion(**kwargs):
        return FakeResponse("  grounded answer  ")

    monkeypatch.setattr(llm, "_acompletion", fake_acompletion)

    result = await llm.call_text(
        model="m",
        api_key="k",
        api_base=None,
        messages=[{"role": "user", "content": "question"}],
    )

    assert result == "grounded answer"


async def test_call_text_retries_empty_answer_then_fails(monkeypatch):
    calls = 0

    async def fake_acompletion(**kwargs):
        nonlocal calls
        calls += 1
        return FakeResponse("  ")

    monkeypatch.setattr(llm, "_acompletion", fake_acompletion)

    with pytest.raises(llm.LlmError, match="empty response"):
        await llm.call_text(
            model="m",
            api_key="k",
            api_base=None,
            messages=[{"role": "user", "content": "question"}],
        )
    assert calls == 2


async def test_call_json_falls_back_immediately_when_primary_is_unavailable(monkeypatch):
    calls = []
    endpoints = (
        llm.LlmEndpoint("primary", "openai/local", "local-key", "http://local/v1"),
        llm.LlmEndpoint("fallback", "openai/remote", "remote-key", "https://remote/v1"),
    )

    async def fake_acompletion(**kwargs):
        calls.append(kwargs["model"])
        if kwargs["model"] == "openai/local":
            raise ConnectionError("local model is offline")
        return FakeResponse('{"score": 9, "reason": "fallback"}')

    monkeypatch.setattr(llm, "_acompletion", fake_acompletion)

    result = await llm.call_json(
        endpoints=endpoints,
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )

    assert result == Verdict(score=9, reason="fallback")
    assert calls == ["openai/local", "openai/remote"]


async def test_call_json_does_not_use_fallback_when_primary_succeeds(monkeypatch):
    calls = []
    endpoints = (
        llm.LlmEndpoint("primary", "openai/local"),
        llm.LlmEndpoint("fallback", "openai/remote"),
    )

    async def fake_acompletion(**kwargs):
        calls.append(kwargs["model"])
        return FakeResponse('{"score": 8, "reason": "primary"}')

    monkeypatch.setattr(llm, "_acompletion", fake_acompletion)

    result = await llm.call_json(
        endpoints=endpoints,
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )

    assert result.reason == "primary"
    assert calls == ["openai/local"]


async def test_call_json_falls_back_after_primary_returns_invalid_json_twice(monkeypatch):
    calls = []
    endpoints = (
        llm.LlmEndpoint("primary", "openai/local"),
        llm.LlmEndpoint("fallback", "openai/remote"),
    )

    async def fake_acompletion(**kwargs):
        calls.append((kwargs["model"], len(kwargs["messages"])))
        if kwargs["model"] == "openai/local":
            return FakeResponse("not-json")
        return FakeResponse('{"score": 7, "reason": "remote"}')

    monkeypatch.setattr(llm, "_acompletion", fake_acompletion)

    result = await llm.call_json(
        endpoints=endpoints,
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )

    assert result.reason == "remote"
    assert calls == [("openai/local", 1), ("openai/local", 3), ("openai/remote", 1)]


async def test_call_text_falls_back_when_primary_is_unavailable(monkeypatch):
    calls = []
    endpoints = (
        llm.LlmEndpoint("primary", "openai/local"),
        llm.LlmEndpoint("fallback", "openai/remote"),
    )

    async def fake_acompletion(**kwargs):
        calls.append(kwargs["model"])
        if kwargs["model"] == "openai/local":
            raise TimeoutError("offline")
        return FakeResponse("fallback answer")

    monkeypatch.setattr(llm, "_acompletion", fake_acompletion)

    result = await llm.call_text(
        endpoints=endpoints,
        messages=[{"role": "user", "content": "question"}],
    )

    assert result == "fallback answer"
    assert calls == ["openai/local", "openai/remote"]


async def test_call_json_falls_back_on_malformed_primary_response(monkeypatch):
    calls = []
    endpoints = (
        llm.LlmEndpoint("primary", "openai/local"),
        llm.LlmEndpoint("fallback", "openai/remote"),
    )

    async def fake_acompletion(**kwargs):
        calls.append(kwargs["model"])
        if kwargs["model"] == "openai/local":
            response = FakeResponse("ignored")
            response.choices = []
            return response
        return FakeResponse('{"score": 5, "reason": "remote"}')

    monkeypatch.setattr(llm, "_acompletion", fake_acompletion)

    result = await llm.call_json(
        endpoints=endpoints,
        messages=[{"role": "user", "content": "x"}],
        response_model=Verdict,
    )

    assert result.reason == "remote"
    assert calls == ["openai/local", "openai/remote"]
