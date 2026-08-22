from datetime import UTC, datetime

from papyrus_rex import db, discussions, repo
from papyrus_rex.article_reader import ArticleContext
from papyrus_rex.config import Settings
from papyrus_rex.discussions import DiscussionInstance
from papyrus_rex.models import RawItem, Summary, Topic, Verdict


def _topic(**overrides):
    values = dict(
        id="topic",
        name="Topic",
        language="ru",
        description="desc",
        telegram_chat_id="@channel",
    )
    values.update(overrides)
    return Topic(**values)


def _instance(tmp_path, *, channel="@channel", post_id=42, instance_id="one"):
    conn = db.connect(tmp_path / f"{instance_id}.db")
    topic = _topic(telegram_chat_id=channel)
    item_id, _ = repo.upsert_item(
        conn,
        RawItem(
            source="arxiv",
            external_id=f"paper-{instance_id}",
            url="https://arxiv.org/abs/2608.00001",
            title="Agent paper",
            abstract="Stored abstract",
            published_at=datetime(2026, 8, 1, tzinfo=UTC),
        ),
    )
    repo.register_new_topic_items(conn, topic.id, [item_id])
    repo.save_judge_verdict(conn, topic.id, item_id, Verdict(score=9, reason="yes"), "pending_post")
    repo.mark_posted(
        conn,
        topic.id,
        item_id,
        Summary(overview="overview", tldr=["fact"], how_to_apply="experiment"),
        [post_id, post_id + 1],
        datetime(2026, 8, 2, tzinfo=UTC),
        channel,
    )
    return DiscussionInstance(instance_id, conn, {topic.id: topic}), item_id


def _root(channel_message_id=42, *, username="channel", channel_id=-1001):
    return {
        "message_id": 1000,
        "chat": {"id": -2001, "type": "supergroup"},
        "is_automatic_forward": True,
        "forward_origin": {
            "type": "channel",
            "chat": {"id": channel_id, "type": "channel", "username": username},
            "message_id": channel_message_id,
        },
    }


def _comment(message_id=1001, *, root=None, text="Что измеряли?"):
    message = {
        "message_id": message_id,
        "message_thread_id": 1000,
        "date": 1_786_000_000,
        "chat": {"id": -2001, "type": "supergroup"},
        "from": {"id": 7, "is_bot": False, "username": "reader"},
        "text": text,
    }
    if root is not None:
        message["reply_to_message"] = root
    return {"update_id": message_id + 5000, "message": message}


def test_direct_comment_resolves_article_and_is_idempotently_persisted(tmp_path):
    instance, item_id = _instance(tmp_path)
    update = _comment(root=_root())
    settings = Settings(_env_file=None)

    assert discussions.ingest_update([instance], update, settings)
    assert not discussions.ingest_update([instance], update, settings)

    thread = repo.get_discussion_thread(instance.conn, -2001, 1000)
    assert thread["item_id"] == item_id
    question = repo.get_pending_discussion_questions(instance.conn)[0]
    assert question["text"] == "Что измеряли?"
    assert question["user_name"] == "reader"


def test_anonymous_admin_comment_uses_sender_chat_identity(tmp_path):
    instance, _ = _instance(tmp_path)
    update = _comment(root=_root())
    update["message"]["from"] = {
        "id": 1_087_968_824,
        "is_bot": True,
        "username": "GroupAnonymousBot",
    }
    update["message"]["sender_chat"] = {
        "id": -2001,
        "type": "supergroup",
        "title": "Digest Chats",
    }

    assert discussions.ingest_update([instance], update, Settings(_env_file=None))
    question = repo.get_pending_discussion_questions(instance.conn)[0]
    assert question["user_id"] is None
    assert question["user_name"] == "Digest Chats"


def test_followup_without_embedded_root_uses_saved_thread(tmp_path):
    instance, item_id = _instance(tmp_path)
    settings = Settings(_env_file=None)
    assert discussions.ingest_update([instance], _comment(root=_root()), settings)

    followup = _comment(message_id=1002, text="А какие ограничения?")
    assert discussions.ingest_update([instance], followup, settings)

    questions = repo.get_pending_discussion_questions(instance.conn)
    assert [row["item_id"] for row in questions] == [item_id, item_id]


def test_global_poller_routes_same_message_id_by_channel(tmp_path):
    first, _ = _instance(tmp_path, channel="@first", instance_id="first")
    second, second_item = _instance(tmp_path, channel="@second", instance_id="second")
    update = _comment(root=_root(username="second"))

    assert discussions.ingest_update([first, second], update, Settings(_env_file=None))
    assert repo.get_pending_discussion_questions(first.conn) == []
    assert repo.get_pending_discussion_questions(second.conn)[0]["item_id"] == second_item


def test_automatic_forward_registers_thread_but_is_not_a_question(tmp_path):
    instance, item_id = _instance(tmp_path)
    root = _root()
    root["date"] = 1_786_000_000
    root["from"] = {"is_bot": False}

    assert not discussions.ingest_update(
        [instance], {"update_id": 1, "message": root}, Settings(_env_file=None)
    )
    assert repo.get_discussion_thread(instance.conn, -2001, 1000)["item_id"] == item_id
    assert repo.get_pending_discussion_questions(instance.conn) == []


def test_build_answer_messages_marks_article_as_untrusted_and_limited():
    messages = discussions.build_answer_messages(
        _topic(),
        {"title": "Paper", "url": "https://example.com"},
        ArticleContext("article body", "abstract", "https://example.com"),
        [{"role": "user", "text": "previous"}, {"role": "assistant", "text": "answer"}],
        "new question",
    )

    assert "недоверенные" in messages[0]["content"]
    assert "Полный текст недоступен" in messages[1]["content"]
    assert [message["role"] for message in messages[-3:]] == ["user", "assistant", "user"]


async def test_pending_question_is_answered_and_history_is_stored(tmp_path, monkeypatch):
    instance, _ = _instance(tmp_path)
    settings = Settings(_env_file=None)
    discussions.ingest_update([instance], _comment(root=_root()), settings)

    async def fake_context(conn, item_row, max_chars):
        return ArticleContext("full article", "full", item_row["url"])

    async def fake_call_text(**kwargs):
        assert kwargs["endpoints"][0].model == settings.llm_chat_model
        return "Проверяли task success."

    class FakeSender:
        def __init__(self):
            self.sent = []

        async def send_chat_action(self, chat_id):
            assert chat_id == -2001

        async def send(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text, kwargs))
            return 2000

    monkeypatch.setattr(discussions, "load_article_context", fake_context)
    monkeypatch.setattr(discussions.llm, "call_text", fake_call_text)
    sender = FakeSender()

    await discussions.process_pending_questions([instance], settings, sender)

    assert sender.sent[0][2]["reply_to_message_id"] == 1001
    assert sender.sent[0][2]["parse_mode"] is None
    rows = instance.conn.execute(
        "SELECT role, status, text FROM discussion_messages ORDER BY message_id"
    ).fetchall()
    assert [(row["role"], row["status"]) for row in rows] == [
        ("user", "answered"),
        ("assistant", "sent"),
    ]
