CREATE TABLE web_conversations (
    id          TEXT PRIMARY KEY,
    item_id     INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX idx_web_conversations_item
    ON web_conversations(item_id, updated_at);

CREATE TABLE web_messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id  TEXT NOT NULL REFERENCES web_conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text             TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE INDEX idx_web_messages_history
    ON web_messages(conversation_id, id);
