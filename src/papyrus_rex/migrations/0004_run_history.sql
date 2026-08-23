CREATE TABLE runs (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,
    topic_filter  TEXT,
    dry_run       INTEGER NOT NULL DEFAULT 0,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,
    new_count     INTEGER NOT NULL DEFAULT 0,
    judged_count  INTEGER NOT NULL DEFAULT 0,
    posted_count  INTEGER NOT NULL DEFAULT 0,
    error_count   INTEGER NOT NULL DEFAULT 0,
    error_text    TEXT
);
CREATE INDEX idx_runs_started_at ON runs(started_at DESC);
CREATE INDEX idx_runs_status ON runs(status, started_at DESC);

CREATE TABLE source_runs (
    id             INTEGER PRIMARY KEY,
    run_id         INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    topic          TEXT NOT NULL,
    source         TEXT NOT NULL,
    status         TEXT NOT NULL,
    started_at     TEXT NOT NULL,
    finished_at    TEXT NOT NULL,
    fetched_count  INTEGER NOT NULL DEFAULT 0,
    new_count      INTEGER NOT NULL DEFAULT 0,
    error_text     TEXT
);
CREATE INDEX idx_source_runs_run ON source_runs(run_id);
CREATE INDEX idx_source_runs_source ON source_runs(topic, source, started_at DESC);
