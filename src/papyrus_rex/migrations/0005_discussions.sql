CREATE TABLE topic_item_messages (
    topic            TEXT NOT NULL,
    item_id          INTEGER NOT NULL REFERENCES items(id),
    channel_chat_id  TEXT,
    message_id       INTEGER NOT NULL,
    part_no          INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    PRIMARY KEY (topic, item_id, message_id)
);
CREATE INDEX idx_topic_item_messages_lookup
    ON topic_item_messages(message_id, channel_chat_id);

INSERT INTO topic_item_messages
    (topic, item_id, channel_chat_id, message_id, part_no, created_at)
SELECT topic, item_id, NULL, tg_message_id, 0, COALESCE(posted_at, datetime('now'))
FROM topic_items
WHERE tg_message_id IS NOT NULL;

CREATE TABLE discussion_threads (
    chat_id             INTEGER NOT NULL,
    thread_id           INTEGER NOT NULL,
    topic               TEXT NOT NULL,
    item_id             INTEGER NOT NULL REFERENCES items(id),
    channel_chat_id     TEXT,
    channel_message_id  INTEGER NOT NULL,
    created_at          TEXT NOT NULL,
    PRIMARY KEY (chat_id, thread_id)
);
CREATE INDEX idx_discussion_threads_item
    ON discussion_threads(topic, item_id);

CREATE TABLE discussion_messages (
    chat_id              INTEGER NOT NULL,
    message_id           INTEGER NOT NULL,
    thread_id            INTEGER NOT NULL,
    topic                TEXT NOT NULL,
    item_id              INTEGER NOT NULL REFERENCES items(id),
    role                 TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    user_id              INTEGER,
    user_name            TEXT,
    text                 TEXT NOT NULL,
    reply_to_message_id  INTEGER,
    status               TEXT NOT NULL,
    answer_text          TEXT,
    attempt_count        INTEGER NOT NULL DEFAULT 0,
    error_text           TEXT,
    created_at           TEXT NOT NULL,
    answered_at          TEXT,
    PRIMARY KEY (chat_id, message_id)
);
CREATE INDEX idx_discussion_messages_pending
    ON discussion_messages(status, attempt_count, created_at);
CREATE INDEX idx_discussion_messages_history
    ON discussion_messages(chat_id, thread_id, created_at);

CREATE TABLE article_contexts (
    item_id       INTEGER PRIMARY KEY REFERENCES items(id),
    content       TEXT,
    source_url    TEXT,
    quality       TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    error_text    TEXT
);
