"""Единая точка доступа к БД: upsert item'ов, source_state. Идемпотентность
строится на UNIQUE(source, external_id) — повторный прогон не создаёт дублей."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from papyrus_rex import dedup
from papyrus_rex.models import RawItem, Summary, Verdict
from papyrus_rex.sources.base import SourceState


def start_run(
    conn: sqlite3.Connection,
    kind: str,
    topic_filter: str | None = None,
    dry_run: bool = False,
    started_at: datetime | None = None,
) -> int:
    """Create a durable run row before external work starts."""
    started_at = started_at or datetime.now(UTC)
    stale_before = started_at - timedelta(hours=12)
    with conn:
        conn.execute(
            """
            UPDATE runs
            SET status = 'failed', finished_at = ?, error_count = 1,
                error_text = COALESCE(error_text, 'process interrupted before completion')
            WHERE status = 'running' AND started_at < ?
            """,
            (started_at.isoformat(), stale_before.isoformat()),
        )
        cursor = conn.execute(
            """
            INSERT INTO runs (kind, topic_filter, dry_run, started_at, status)
            VALUES (?, ?, ?, ?, 'running')
            """,
            (kind, topic_filter, int(dry_run), started_at.isoformat()),
        )
    return cursor.lastrowid


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    status: str,
    *,
    new_count: int = 0,
    judged_count: int = 0,
    posted_count: int = 0,
    errors: list[str] | None = None,
    finished_at: datetime | None = None,
) -> None:
    finished_at = finished_at or datetime.now(UTC)
    errors = errors or []
    with conn:
        conn.execute(
            """
            UPDATE runs
            SET finished_at = ?, status = ?, new_count = ?, judged_count = ?,
                posted_count = ?, error_count = ?, error_text = ?
            WHERE id = ?
            """,
            (
                finished_at.isoformat(),
                status,
                new_count,
                judged_count,
                posted_count,
                len(errors),
                "\n".join(errors) or None,
                run_id,
            ),
        )


def record_source_runs(conn: sqlite3.Connection, run_id: int, results: list) -> None:
    if not results:
        return
    with conn:
        conn.executemany(
            """
            INSERT INTO source_runs
                (run_id, topic, source, status, started_at, finished_at,
                 fetched_count, new_count, error_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    run_id,
                    r.topic_id,
                    r.source,
                    r.status,
                    r.started_at.isoformat(),
                    r.finished_at.isoformat(),
                    r.fetched_count,
                    r.new_count,
                    r.error,
                )
                for r in results
            ],
        )


def export_dashboard_snapshot(
    conn: sqlite3.Connection, destination: str | Path = "/data/dashboard.db"
) -> Path:
    """Atomically publish a rollback-journal snapshot for read-only dashboard queries."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp")
    temporary.unlink(missing_ok=True)
    snapshot = sqlite3.connect(temporary)
    try:
        conn.backup(snapshot)
        snapshot.execute("PRAGMA journal_mode=DELETE")
        snapshot.execute("PRAGMA optimize")
    finally:
        snapshot.close()
    os.replace(temporary, destination)
    return destination


def upsert_item(conn: sqlite3.Connection, raw: RawItem) -> tuple[int, bool]:
    """Вставить item, если его ещё нет. Возвращает (item_id, created)."""
    row = conn.execute(
        "SELECT id FROM items WHERE source = ? AND external_id = ?",
        (raw.source, raw.external_id),
    ).fetchone()
    if row is not None:
        return row["id"], False

    canonical_url = dedup.canonicalize_url(raw.url)
    title_norm = dedup.normalize_title(raw.title)
    arxiv_id = dedup.extract_arxiv_id(raw.url, raw.extra.get("story_url"), raw.title)
    fetched_at = datetime.now(UTC).isoformat()

    with conn:
        cursor = conn.execute(
            """
            INSERT INTO items
                (source, external_id, url, canonical_url, arxiv_id,
                 title, title_norm, abstract, published_at, fetched_at, raw_json, extra_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                raw.source,
                raw.external_id,
                raw.url,
                canonical_url,
                arxiv_id,
                raw.title,
                title_norm,
                raw.abstract,
                raw.published_at.isoformat(),
                fetched_at,
                raw.model_dump_json(),
                json.dumps(raw.extra, ensure_ascii=False),
            ),
        )
    return cursor.lastrowid, True


def get_items_needing_tagging(
    conn: sqlite3.Connection,
    taxonomy_version: str,
    *,
    topic: str | None = None,
    statuses: tuple[str, ...] = (),
    limit: int | None = None,
) -> list[sqlite3.Row]:
    """Return survivor items without a successful result for this taxonomy version."""
    query = """
        SELECT DISTINCT items.*
        FROM items
        LEFT JOIN item_tagging ON item_tagging.item_id = items.id
    """
    params: list[object] = [taxonomy_version]
    conditions = [
        "items.dup_of_item_id IS NULL",
        "(item_tagging.item_id IS NULL OR item_tagging.taxonomy_version <> ? "
        "OR item_tagging.error_text IS NOT NULL)",
    ]
    if topic is not None:
        query += " JOIN topic_items ON topic_items.item_id = items.id"
        conditions.append("topic_items.topic = ?")
        params.append(topic)
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            conditions.append(f"topic_items.status IN ({placeholders})")
            params.extend(statuses)
    query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY items.published_at DESC, items.id DESC"
    if limit is not None:
        query += " LIMIT ?"
        params.append(limit)
    return conn.execute(query, params).fetchall()


def save_item_tags(
    conn: sqlite3.Connection,
    item_id: int,
    tags: list[str],
    taxonomy_version: str,
    tagged_at: datetime | None = None,
) -> None:
    """Atomically replace an item's canonical tags and mark the version complete."""
    save_item_tag_batch(conn, {item_id: tags}, taxonomy_version, tagged_at)


def save_item_tag_batch(
    conn: sqlite3.Connection,
    tagged_items: dict[int, list[str]],
    taxonomy_version: str,
    tagged_at: datetime | None = None,
) -> None:
    """Persist a model batch in one transaction so checkpoints are cheap and durable."""
    if not tagged_items:
        return
    tagged_at = tagged_at or datetime.now(UTC)
    with conn:
        for item_id, tags in tagged_items.items():
            conn.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
            conn.executemany(
                "INSERT INTO item_tags (item_id, tag) VALUES (?, ?)",
                [(item_id, tag) for tag in dict.fromkeys(tags)],
            )
            conn.execute(
                """
                INSERT INTO item_tagging (item_id, taxonomy_version, tagged_at, error_text)
                VALUES (?, ?, ?, NULL)
                ON CONFLICT(item_id) DO UPDATE SET
                    taxonomy_version = excluded.taxonomy_version,
                    tagged_at = excluded.tagged_at,
                    error_text = NULL
                """,
                (item_id, taxonomy_version, tagged_at.isoformat()),
            )


def save_item_tagging_error(
    conn: sqlite3.Connection,
    item_id: int,
    taxonomy_version: str,
    error_text: str,
    tagged_at: datetime | None = None,
) -> None:
    tagged_at = tagged_at or datetime.now(UTC)
    with conn:
        conn.execute(
            """
            INSERT INTO item_tagging (item_id, taxonomy_version, tagged_at, error_text)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
                taxonomy_version = excluded.taxonomy_version,
                tagged_at = excluded.tagged_at,
                error_text = excluded.error_text
            """,
            (item_id, taxonomy_version, tagged_at.isoformat(), error_text[:2000]),
        )


def get_item_tags(conn: sqlite3.Connection, item_id: int) -> list[str]:
    return [
        row["tag"]
        for row in conn.execute(
            "SELECT tag FROM item_tags WHERE item_id = ? ORDER BY tag", (item_id,)
        )
    ]


_WEB_ARTICLE_COLUMNS = """
    i.id, i.source, i.url, i.canonical_url, i.arxiv_id, i.title, i.abstract,
    i.published_at, i.fetched_at, i.extra_json,
    (SELECT MAX(ti.relevance) FROM topic_items ti WHERE ti.item_id = i.id) AS score,
    (SELECT ti.topic FROM topic_items ti WHERE ti.item_id = i.id
     ORDER BY ti.relevance IS NULL, ti.relevance DESC,
              CASE WHEN ti.status = 'posted' THEN 0 ELSE 1 END
     LIMIT 1) AS topic,
    (SELECT ti.status FROM topic_items ti WHERE ti.item_id = i.id
     ORDER BY ti.relevance IS NULL, ti.relevance DESC,
              CASE WHEN ti.status = 'posted' THEN 0 ELSE 1 END
     LIMIT 1) AS status,
    (SELECT ti.judge_reason FROM topic_items ti WHERE ti.item_id = i.id
     ORDER BY ti.relevance IS NULL, ti.relevance DESC LIMIT 1) AS judge_reason,
    (SELECT ti.summary_json FROM topic_items ti
     WHERE ti.item_id = i.id AND ti.summary_json IS NOT NULL
     ORDER BY ti.relevance DESC LIMIT 1) AS summary_json,
    (SELECT m.message_id FROM topic_item_messages m
     WHERE m.item_id = i.id ORDER BY m.part_no, m.message_id LIMIT 1) AS tg_message_id,
    (SELECT d.thread_id FROM discussion_threads d
     WHERE d.item_id = i.id ORDER BY d.created_at LIMIT 1) AS discussion_thread_id,
    COALESCE((SELECT json_group_array(tag) FROM item_tags WHERE item_id = i.id), '[]')
        AS tags_json
"""


def list_web_articles(
    conn: sqlite3.Connection,
    *,
    search: str = "",
    tags: tuple[str, ...] = (),
    min_score: int = 0,
    sort: str = "newest",
    limit: int = 40,
    offset: int = 0,
) -> tuple[list[sqlite3.Row], int]:
    """Return one page of canonical articles for the web catalogue."""
    conditions = ["i.dup_of_item_id IS NULL"]
    params: list[object] = []
    if search.strip():
        needle = f"%{search.strip().lower()}%"
        conditions.append("(lower(i.title) LIKE ? OR lower(COALESCE(i.abstract, '')) LIKE ?)")
        params.extend([needle, needle])
    if min_score > 0:
        conditions.append(
            "COALESCE((SELECT MAX(ti.relevance) FROM topic_items ti "
            "WHERE ti.item_id = i.id), -1) >= ?"
        )
        params.append(min_score)
    if tags:
        placeholders = ",".join("?" for _ in tags)
        conditions.append(
            "EXISTS (SELECT 1 FROM item_tags selected_tags "
            f"WHERE selected_tags.item_id = i.id AND selected_tags.tag IN ({placeholders}))"
        )
        params.extend(tags)

    order_by = {
        "newest": "i.published_at DESC, i.id DESC",
        "oldest": "i.published_at ASC, i.id ASC",
        "rating_desc": "COALESCE(score, -1) DESC, i.published_at DESC, i.id DESC",
        "rating_asc": "score IS NULL, score ASC, i.published_at DESC, i.id DESC",
    }.get(sort, "i.published_at DESC, i.id DESC")
    where = " AND ".join(conditions)
    total = conn.execute(f"SELECT COUNT(*) FROM items i WHERE {where}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT {_WEB_ARTICLE_COLUMNS} FROM items i WHERE {where} "
        f"ORDER BY {order_by} LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    return rows, total


def get_web_article(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT {_WEB_ARTICLE_COLUMNS} FROM items i WHERE i.id = ? AND i.dup_of_item_id IS NULL",
        (item_id,),
    ).fetchone()


def get_web_tag_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        row["tag"]: row["count"]
        for row in conn.execute(
            """
            SELECT item_tags.tag, COUNT(*) AS count
            FROM item_tags
            JOIN items ON items.id = item_tags.item_id
            WHERE items.dup_of_item_id IS NULL
            GROUP BY item_tags.tag
            ORDER BY count DESC, item_tags.tag
            """
        )
    }


def create_web_conversation(
    conn: sqlite3.Connection,
    conversation_id: str,
    item_id: int,
    created_at: datetime | None = None,
) -> None:
    created_at = created_at or datetime.now(UTC)
    with conn:
        conn.execute(
            "INSERT INTO web_conversations(id, item_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (conversation_id, item_id, created_at.isoformat(), created_at.isoformat()),
        )


def get_web_conversation(
    conn: sqlite3.Connection, conversation_id: str, item_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM web_conversations WHERE id = ? AND item_id = ?",
        (conversation_id, item_id),
    ).fetchone()


def save_web_message(
    conn: sqlite3.Connection,
    conversation_id: str,
    role: str,
    text: str,
    created_at: datetime | None = None,
) -> int:
    created_at = created_at or datetime.now(UTC)
    with conn:
        cursor = conn.execute(
            "INSERT INTO web_messages(conversation_id, role, text, created_at) VALUES (?, ?, ?, ?)",
            (conversation_id, role, text, created_at.isoformat()),
        )
        conn.execute(
            "UPDATE web_conversations SET updated_at = ? WHERE id = ?",
            (created_at.isoformat(), conversation_id),
        )
    return cursor.lastrowid


def get_web_messages(
    conn: sqlite3.Connection, conversation_id: str, limit: int = 50
) -> list[sqlite3.Row]:
    rows = conn.execute(
        "SELECT id, role, text, created_at FROM web_messages "
        "WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
        (conversation_id, limit),
    ).fetchall()
    return list(reversed(rows))


def get_source_state(conn: sqlite3.Connection, source_key: str) -> SourceState | None:
    row = conn.execute(
        "SELECT source_key, last_run_at, cursor FROM source_state WHERE source_key = ?",
        (source_key,),
    ).fetchone()
    if row is None:
        return None
    return SourceState(
        source_key=row["source_key"],
        last_run_at=datetime.fromisoformat(row["last_run_at"]) if row["last_run_at"] else None,
        cursor=row["cursor"],
    )


def update_source_state(
    conn: sqlite3.Connection,
    source_key: str,
    last_run_at: datetime | None,
    cursor: str | None,
) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO source_state (source_key, last_run_at, cursor)
            VALUES (?, ?, ?)
            ON CONFLICT(source_key) DO UPDATE SET last_run_at = excluded.last_run_at,
                                                    cursor = excluded.cursor
            """,
            (source_key, last_run_at.isoformat() if last_run_at else None, cursor),
        )


def resolve_item_id(conn: sqlite3.Connection, item_id: int) -> int:
    """Follow dedup links and return the surviving item id."""
    seen: set[int] = set()
    while item_id not in seen:
        seen.add(item_id)
        row = conn.execute("SELECT dup_of_item_id FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None or row["dup_of_item_id"] is None:
            return item_id
        item_id = row["dup_of_item_id"]
    raise ValueError(f"dedup cycle detected for item {item_id}")


def register_new_topic_items(conn: sqlite3.Connection, topic: str, item_ids: list[int]) -> set[int]:
    """Idempotently register items for a topic and return newly inserted ids."""
    if not item_ids:
        return set()
    inserted: set[int] = set()
    with conn:
        for item_id in dict.fromkeys(item_ids):
            row = conn.execute(
                "INSERT INTO topic_items (topic, item_id, status) VALUES (?, ?, 'new') "
                "ON CONFLICT(topic, item_id) DO NOTHING RETURNING item_id",
                (topic, item_id),
            ).fetchone()
            if row is not None:
                inserted.add(row["item_id"])
    return inserted


def get_pending_topic_items(conn: sqlite3.Connection, topic: str) -> list[sqlite3.Row]:
    """Все item'ы темы, ещё не прошедшие через prefilter/judge (status='new') —
    включает как свежесозданные в этом прогоне, так и оставшиеся с прошлого
    (например, из-за исчерпанного LLM-бюджета)."""
    return conn.execute(
        """
        SELECT items.*, topic_items.status AS ti_status
        FROM topic_items
        JOIN items ON items.id = topic_items.item_id
        WHERE topic_items.topic = ? AND topic_items.status = 'new'
        ORDER BY items.published_at ASC
        """,
        (topic,),
    ).fetchall()


def update_topic_item_status(
    conn: sqlite3.Connection, topic: str, item_id: int, status: str
) -> None:
    with conn:
        conn.execute(
            "UPDATE topic_items SET status = ? WHERE topic = ? AND item_id = ?",
            (status, topic, item_id),
        )


def save_judge_verdict(
    conn: sqlite3.Connection, topic: str, item_id: int, verdict: Verdict, status: str
) -> None:
    with conn:
        conn.execute(
            """
            UPDATE topic_items
            SET status = ?, relevance = ?, judge_reason = ?, judge_tags = ?
            WHERE topic = ? AND item_id = ?
            """,
            (status, verdict.score, verdict.reason, json.dumps(verdict.tags), topic, item_id),
        )


def get_items_pending_post(
    conn: sqlite3.Connection, topic: str, taxonomy_version: str | None = None
) -> list[sqlite3.Row]:
    """item'ы темы, прошедшие judge (status='pending_post') и ждущие отправки —
    включает как свежесудённые в этом прогоне, так и оставшиеся с прошлого раза
    (например, из-за сбоя отправки между judge и постингом)."""
    version_filter = ""
    params: list[object] = [topic]
    if taxonomy_version is not None:
        version_filter = (
            " AND EXISTS (SELECT 1 FROM item_tagging "
            "WHERE item_tagging.item_id = items.id "
            "AND item_tagging.taxonomy_version = ? AND item_tagging.error_text IS NULL)"
        )
        params.append(taxonomy_version)
    return conn.execute(
        f"""
        SELECT items.*, topic_items.relevance AS relevance,
               COALESCE(
                   (SELECT json_group_array(tag) FROM item_tags WHERE item_id = items.id),
                   '[]'
               ) AS tags_json
        FROM topic_items
        JOIN items ON items.id = topic_items.item_id
        WHERE topic_items.topic = ? AND topic_items.status = 'pending_post'
        {version_filter}
        ORDER BY items.published_at ASC
        """,
        params,
    ).fetchall()


def mark_posted(
    conn: sqlite3.Connection,
    topic: str,
    item_id: int,
    summary: Summary | None,
    tg_message_ids: int | list[int],
    posted_at: datetime,
    channel_chat_id: str | None = None,
    *,
    map_discussion: bool = True,
) -> None:
    """Одна транзакция: status -> posted + summary_json + tg_message_id + posted_at.
    Идемпотентность постинга строится на этом — при сбое между summarize и send
    статус остаётся 'pending_post', следующий прогон просто повторит попытку.
    summary=None — для хвостовых item'ов дайджеста, попавших туда только ссылкой,
    без собственной суммаризации."""
    message_ids = [tg_message_ids] if isinstance(tg_message_ids, int) else tg_message_ids
    if not message_ids:
        raise ValueError("tg_message_ids must not be empty")

    with conn:
        conn.execute(
            """
            UPDATE topic_items
            SET status = 'posted', summary_json = ?, tg_message_id = ?, posted_at = ?
            WHERE topic = ? AND item_id = ?
            """,
            (
                summary.model_dump_json() if summary else None,
                message_ids[0],
                posted_at.isoformat(),
                topic,
                item_id,
            ),
        )
        if map_discussion:
            conn.executemany(
                """
                INSERT INTO topic_item_messages
                    (topic, item_id, channel_chat_id, message_id, part_no, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(topic, item_id, message_id) DO UPDATE SET
                    channel_chat_id = excluded.channel_chat_id,
                    part_no = excluded.part_no
                """,
                [
                    (
                        topic,
                        item_id,
                        channel_chat_id,
                        message_id,
                        part_no,
                        posted_at.isoformat(),
                    )
                    for part_no, message_id in enumerate(message_ids)
                ],
            )


def find_posted_item_candidates(conn: sqlite3.Connection, message_id: int) -> list[sqlite3.Row]:
    """Return article posts whose channel message id matches a discussion forward."""
    return conn.execute(
        """
        SELECT m.topic, m.item_id, m.channel_chat_id, m.message_id,
               i.*, ti.relevance, ti.summary_json
        FROM topic_item_messages m
        JOIN items i ON i.id = m.item_id
        JOIN topic_items ti ON ti.topic = m.topic AND ti.item_id = m.item_id
        WHERE m.message_id = ? AND ti.status = 'posted'
        ORDER BY m.part_no
        """,
        (message_id,),
    ).fetchall()


def save_discussion_thread(
    conn: sqlite3.Connection,
    *,
    chat_id: int,
    thread_id: int,
    topic: str,
    item_id: int,
    channel_chat_id: str | None,
    channel_message_id: int,
    created_at: datetime | None = None,
) -> None:
    created_at = created_at or datetime.now(UTC)
    with conn:
        conn.execute(
            """
            INSERT INTO discussion_threads
                (chat_id, thread_id, topic, item_id, channel_chat_id,
                 channel_message_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, thread_id) DO NOTHING
            """,
            (
                chat_id,
                thread_id,
                topic,
                item_id,
                channel_chat_id,
                channel_message_id,
                created_at.isoformat(),
            ),
        )


def get_discussion_thread(
    conn: sqlite3.Connection, chat_id: int, thread_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM discussion_threads WHERE chat_id = ? AND thread_id = ?",
        (chat_id, thread_id),
    ).fetchone()


def save_discussion_question(
    conn: sqlite3.Connection,
    *,
    chat_id: int,
    message_id: int,
    thread_id: int,
    topic: str,
    item_id: int,
    user_id: int | None,
    user_name: str | None,
    text: str,
    reply_to_message_id: int | None,
    created_at: datetime,
) -> bool:
    """Persist a question before acknowledging its Telegram update."""
    with conn:
        cursor = conn.execute(
            """
            INSERT INTO discussion_messages
                (chat_id, message_id, thread_id, topic, item_id, role,
                 user_id, user_name, text, reply_to_message_id, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'user', ?, ?, ?, ?, 'pending', ?)
            ON CONFLICT(chat_id, message_id) DO NOTHING
            """,
            (
                chat_id,
                message_id,
                thread_id,
                topic,
                item_id,
                user_id,
                user_name,
                text,
                reply_to_message_id,
                created_at.isoformat(),
            ),
        )
    return cursor.rowcount == 1


def get_pending_discussion_questions(
    conn: sqlite3.Connection, max_attempts: int = 3
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM discussion_messages
        WHERE role = 'user' AND status = 'pending' AND attempt_count < ?
        ORDER BY created_at, message_id
        """,
        (max_attempts,),
    ).fetchall()


def get_discussion_history(
    conn: sqlite3.Connection,
    chat_id: int,
    thread_id: int,
    *,
    before_message_id: int,
    limit: int,
) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT role, text, created_at
        FROM discussion_messages
        WHERE chat_id = ? AND thread_id = ? AND status IN ('answered', 'sent')
          AND message_id <> ?
        ORDER BY created_at DESC, message_id DESC
        LIMIT ?
        """,
        (chat_id, thread_id, before_message_id, limit),
    ).fetchall()
    return list(reversed(rows))


def get_discussion_item(conn: sqlite3.Connection, topic: str, item_id: int) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT i.*, ti.relevance, ti.judge_reason, ti.summary_json
        FROM items i
        JOIN topic_items ti ON ti.item_id = i.id
        WHERE ti.topic = ? AND i.id = ?
        """,
        (topic, item_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"discussion item not found: {topic}/{item_id}")
    return row


def save_discussion_answer_draft(
    conn: sqlite3.Connection, chat_id: int, message_id: int, answer_text: str
) -> None:
    with conn:
        conn.execute(
            "UPDATE discussion_messages SET answer_text = ?, error_text = NULL "
            "WHERE chat_id = ? AND message_id = ?",
            (answer_text, chat_id, message_id),
        )


def mark_discussion_answered(
    conn: sqlite3.Connection,
    question: sqlite3.Row,
    answer_message_id: int,
    answer_text: str,
    answered_at: datetime | None = None,
) -> None:
    answered_at = answered_at or datetime.now(UTC)
    with conn:
        conn.execute(
            """
            UPDATE discussion_messages
            SET status = 'answered', answer_text = ?, answered_at = ?, error_text = NULL
            WHERE chat_id = ? AND message_id = ?
            """,
            (answer_text, answered_at.isoformat(), question["chat_id"], question["message_id"]),
        )
        conn.execute(
            """
            INSERT INTO discussion_messages
                (chat_id, message_id, thread_id, topic, item_id, role,
                 text, reply_to_message_id, status, created_at, answered_at)
            VALUES (?, ?, ?, ?, ?, 'assistant', ?, ?, 'sent', ?, ?)
            ON CONFLICT(chat_id, message_id) DO NOTHING
            """,
            (
                question["chat_id"],
                answer_message_id,
                question["thread_id"],
                question["topic"],
                question["item_id"],
                answer_text,
                question["message_id"],
                answered_at.isoformat(),
                answered_at.isoformat(),
            ),
        )


def mark_discussion_attempt_failed(
    conn: sqlite3.Connection, chat_id: int, message_id: int, error: str
) -> None:
    with conn:
        conn.execute(
            """
            UPDATE discussion_messages
            SET attempt_count = attempt_count + 1, error_text = ?
            WHERE chat_id = ? AND message_id = ?
            """,
            (error, chat_id, message_id),
        )


def get_article_context(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM article_contexts WHERE item_id = ?", (item_id,)).fetchone()


def save_article_context(
    conn: sqlite3.Connection,
    *,
    item_id: int,
    content: str | None,
    source_url: str | None,
    quality: str,
    error_text: str | None,
    fetched_at: datetime | None = None,
) -> None:
    fetched_at = fetched_at or datetime.now(UTC)
    with conn:
        conn.execute(
            """
            INSERT INTO article_contexts
                (item_id, content, source_url, quality, fetched_at, error_text)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
                content = excluded.content,
                source_url = excluded.source_url,
                quality = excluded.quality,
                fetched_at = excluded.fetched_at,
                error_text = excluded.error_text
            """,
            (item_id, content, source_url, quality, fetched_at.isoformat(), error_text),
        )


def get_stats(conn: sqlite3.Connection, topic: str | None, since: datetime) -> list[sqlite3.Row]:
    """Счётчики item'ов по (topic, status) среди обработанных с `since` (§9)."""
    query = """
        SELECT topic_items.topic AS topic, topic_items.status AS status, COUNT(*) AS count
        FROM topic_items
        JOIN items ON items.id = topic_items.item_id
        WHERE items.fetched_at >= ?
    """
    params: list = [since.isoformat()]
    if topic:
        query += " AND topic_items.topic = ?"
        params.append(topic)
    query += (
        " GROUP BY topic_items.topic, topic_items.status "
        "ORDER BY topic_items.topic, topic_items.status"
    )
    return conn.execute(query, params).fetchall()
