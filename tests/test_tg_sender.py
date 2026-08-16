import pytest

from papyrus_rex.tg.sender import MIN_INTERVAL_SECONDS, TelegramSender, TelegramSendError


class FakeResponse:
    def __init__(self, status_code, json_body):
        self.status_code = status_code
        self._json = json_body

    def json(self):
        return self._json


async def test_send_returns_message_id_on_success(monkeypatch):
    sender = TelegramSender("token")

    async def fake_post(self, client, chat_id, text):
        assert chat_id == "-100"
        assert text == "hello"
        return FakeResponse(200, {"ok": True, "result": {"message_id": 42}})

    monkeypatch.setattr(TelegramSender, "_post", fake_post)

    message_id = await sender.send("-100", "hello")
    assert message_id == 42


async def test_send_raises_on_api_error_response(monkeypatch):
    sender = TelegramSender("token")

    async def fake_post(self, client, chat_id, text):
        return FakeResponse(400, {"ok": False, "description": "chat not found"})

    monkeypatch.setattr(TelegramSender, "_post", fake_post)

    with pytest.raises(TelegramSendError, match="chat not found"):
        await sender.send("-100", "hello")


async def test_send_retries_after_429_and_respects_retry_after(monkeypatch):
    sender = TelegramSender("token")
    calls = []
    sleeps = []

    async def fake_post(self, client, chat_id, text):
        calls.append(1)
        if len(calls) == 1:
            return FakeResponse(429, {"parameters": {"retry_after": 7}})
        return FakeResponse(200, {"ok": True, "result": {"message_id": 5}})

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(TelegramSender, "_post", fake_post)
    monkeypatch.setattr("papyrus_rex.tg.sender.asyncio.sleep", fake_sleep)

    message_id = await sender.send("-100", "hello")

    assert message_id == 5
    assert len(calls) == 2
    assert 7 in sleeps


async def test_send_gives_up_after_repeated_429(monkeypatch):
    sender = TelegramSender("token")

    async def fake_post(self, client, chat_id, text):
        return FakeResponse(429, {"parameters": {"retry_after": 1}})

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(TelegramSender, "_post", fake_post)
    monkeypatch.setattr("papyrus_rex.tg.sender.asyncio.sleep", fake_sleep)

    with pytest.raises(TelegramSendError, match="429"):
        await sender.send("-100", "hello")


async def test_throttle_sleeps_when_called_again_too_soon(monkeypatch):
    sender = TelegramSender("token")
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("papyrus_rex.tg.sender.asyncio.sleep", fake_sleep)
    monkeypatch.setattr("papyrus_rex.tg.sender.time.monotonic", lambda: 100.0)

    sender._last_sent_at["-100"] = 100.0 - (MIN_INTERVAL_SECONDS - 0.25)
    await sender._throttle("-100")

    assert sleeps == [pytest.approx(0.25)]


async def test_send_plain_reply_passes_reply_parameters(monkeypatch):
    sender = TelegramSender("token")
    captured = {}

    async def fake_post(self, client, chat_id, text, options=None):
        captured.update(chat_id=chat_id, text=text, options=options)
        return FakeResponse(200, {"ok": True, "result": {"message_id": 77}})

    monkeypatch.setattr(TelegramSender, "_post", fake_post)

    message_id = await sender.send(
        -100,
        "answer <plain>",
        reply_to_message_id=12,
        parse_mode=None,
    )

    assert message_id == 77
    assert captured["options"]["parse_mode"] is None
    assert captured["options"]["reply_parameters"] == {
        "message_id": 12,
        "allow_sending_without_reply": True,
    }
