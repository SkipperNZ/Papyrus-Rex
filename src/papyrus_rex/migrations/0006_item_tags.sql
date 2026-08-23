CREATE TABLE item_tagging (
    item_id           INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    taxonomy_version  TEXT NOT NULL,
    tagged_at         TEXT NOT NULL,
    error_text        TEXT
);

CREATE TABLE item_tags (
    item_id  INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    tag      TEXT NOT NULL,
    PRIMARY KEY (item_id, tag)
);

CREATE INDEX idx_item_tags_tag ON item_tags(tag, item_id);
