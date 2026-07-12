CREATE TABLE items (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    url           TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    arxiv_id      TEXT,
    title         TEXT NOT NULL,
    title_norm    TEXT NOT NULL,
    abstract      TEXT,
    published_at  TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    raw_json      TEXT NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX idx_items_arxiv ON items(arxiv_id) WHERE arxiv_id IS NOT NULL;
CREATE INDEX idx_items_canon ON items(canonical_url);

CREATE TABLE topic_items (
    topic          TEXT NOT NULL,
    item_id        INTEGER NOT NULL REFERENCES items(id),
    status         TEXT NOT NULL,
    relevance      INTEGER,
    judge_reason   TEXT,
    summary_json   TEXT,
    posted_at      TEXT,
    tg_message_id  INTEGER,
    dup_of_item_id INTEGER,
    PRIMARY KEY (topic, item_id)
);
CREATE INDEX idx_ti_status ON topic_items(topic, status);

CREATE TABLE source_state (
    source_key   TEXT PRIMARY KEY,
    last_run_at  TEXT,
    cursor       TEXT
);
