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


def get_items_pending_post(conn: sqlite3.Connection, topic: str) -> list[sqlite3.Row]:
    """item'ы темы, прошедшие judge (status='pending_post') и ждущие отправки —
    включает как свежесудённые в этом прогоне, так и оставшиеся с прошлого раза
    (например, из-за сбоя отправки между judge и постингом)."""
    return conn.execute(
        """
        SELECT items.*, topic_items.relevance AS relevance
        FROM topic_items
        JOIN items ON items.id = topic_items.item_id
        WHERE topic_items.topic = ? AND topic_items.status = 'pending_post'
        ORDER BY items.published_at ASC
        """,
        (topic,),
    ).fetchall()


def mark_posted(
    conn: sqlite3.Connection,
    topic: str,
    item_id: int,
    summary: Summary | None,
    tg_message_id: int,
    posted_at: datetime,
) -> None:
    """Одна транзакция: status -> posted + summary_json + tg_message_id + posted_at.
    Идемпотентность постинга строится на этом — при сбое между summarize и send
    статус остаётся 'pending_post', следующий прогон просто повторит попытку.
    summary=None — для хвостовых item'ов дайджеста, попавших туда только ссылкой,
    без собственной суммаризации."""
    with conn:
        conn.execute(
            """
            UPDATE topic_items
            SET status = 'posted', summary_json = ?, tg_message_id = ?, posted_at = ?
            WHERE topic = ? AND item_id = ?
            """,
            (
                summary.model_dump_json() if summary else None,
                tg_message_id,
                posted_at.isoformat(),
                topic,
                item_id,
            ),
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
