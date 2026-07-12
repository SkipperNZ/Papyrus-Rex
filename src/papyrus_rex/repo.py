"""Единая точка доступа к БД: upsert item'ов, source_state. Идемпотентность
строится на UNIQUE(source, external_id) — повторный прогон не создаёт дублей."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from papyrus_rex import dedup
from papyrus_rex.models import RawItem, Summary, Verdict
from papyrus_rex.sources.base import SourceState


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
    last_run_at: datetime,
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
            (source_key, last_run_at.isoformat(), cursor),
        )


def register_new_topic_items(conn: sqlite3.Connection, topic: str, item_ids: list[int]) -> None:
    """Завести topic_items со статусом 'new' для свежесозданных item'ов темы.
    Идемпотентно (ON CONFLICT DO NOTHING) — но для item_id, только что впервые
    вставленных в items, конфликта в норме не бывает."""
    if not item_ids:
        return
    with conn:
        conn.executemany(
            "INSERT INTO topic_items (topic, item_id, status) VALUES (?, ?, 'new') "
            "ON CONFLICT(topic, item_id) DO NOTHING",
            [(topic, item_id) for item_id in item_ids],
        )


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
