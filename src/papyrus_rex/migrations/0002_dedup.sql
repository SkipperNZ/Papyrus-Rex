ALTER TABLE items ADD COLUMN extra_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE items ADD COLUMN dup_of_item_id INTEGER REFERENCES items(id);

CREATE INDEX idx_items_dup_of ON items(dup_of_item_id) WHERE dup_of_item_id IS NOT NULL;
