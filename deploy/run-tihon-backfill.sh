#!/bin/sh
set -eu

round=1
max_rounds=${MAX_ROUNDS:-100}

while [ "$round" -le "$max_rounds" ]; do
    echo "Tihon backfill round $round/$max_rounds"
    if ! systemctl start papyrus-rex-tihon-backfill.service; then
        echo "Backfill service failed; state will be inspected and the round retried."
    fi

    state=$(
        docker run --rm --entrypoint python \
            -v /var/lib/papyrus-rex/tihon:/data:ro \
            papyrus-rex:latest -c '
import sqlite3

conn = sqlite3.connect("file:/data/prex.db?mode=ro", uri=True)
new_count = conn.execute(
    "SELECT COUNT(*) FROM topic_items WHERE status = ?", ("new",)
).fetchone()[0]
completed_sources = conn.execute(
    """
    SELECT COUNT(*) FROM source_state
    WHERE source_key IN (?, ?, ?, ?) AND last_run_at IS NOT NULL
    """,
    ("arxiv:tihon", "hf_papers:tihon", "hackernews:tihon", "rss:tihon"),
).fetchone()[0]
print(new_count, 4 - completed_sources)
'
    )
    set -- $state
    new_count=$1
    incomplete_sources=$2
    echo "Remaining new items: $new_count; incomplete sources: $incomplete_sources"

    if [ "$new_count" -eq 0 ] && [ "$incomplete_sources" -eq 0 ]; then
        echo "Tihon historical backfill complete."
        exit 0
    fi

    round=$((round + 1))
    sleep 10
done

echo "Tihon backfill did not complete in $max_rounds rounds." >&2
exit 1
