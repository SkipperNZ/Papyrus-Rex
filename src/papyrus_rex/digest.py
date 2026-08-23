"""Дайджест (§7, §9): раз в день — топ-N по score, каждая статья своим
отдельным сообщением (как в stream), плюс хвост остальных одним отдельным
сообщением-списком со своими оценками релевантности."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from papyrus_rex import llm, repo
from papyrus_rex.config import Settings
from papyrus_rex.models import Topic
from papyrus_rex.summarize import summarize_item
from papyrus_rex.taxonomy import TAXONOMY_VERSION
from papyrus_rex.tg.format import (
    format_digest_header,
    format_digest_tail,
    format_post,
    split_message,
)
from papyrus_rex.tg.sender import TelegramSender

logger = logging.getLogger(__name__)


async def build_and_send_digest(
    conn, topic: Topic, settings: Settings, sender: TelegramSender
) -> int:
    """Возвращает число item'ов, включённых в дайджест (0 — постить было нечего)."""
    pending = repo.get_items_pending_post(
        conn,
        topic.id,
        TAXONOMY_VERSION if settings.article_tagging_enabled else None,
    )
    if not pending:
        return 0

    ranked = sorted(pending, key=lambda row: row["relevance"], reverse=True)
    top_candidates = ranked[: topic.digest_top_n]
    tail_rows = list(ranked[topic.digest_top_n :])

    now = datetime.now(UTC)
    posted_count = 0

    await sender.send(topic.telegram_chat_id, format_digest_header(topic.name, len(ranked)))

    for item_row in top_candidates:
        try:
            summary = await summarize_item(topic, item_row, settings)
        except llm.LlmError as exc:
            logger.error(
                "digest summarize failed for item %d: %s — падает в хвост списком",
                item_row["id"],
                exc,
            )
            tail_rows.append(item_row)
            continue

        text = format_post(item_row, item_row["relevance"], summary)
        message_ids = []
        for chunk in split_message(text):
            message_ids.append(await sender.send(topic.telegram_chat_id, chunk))

        repo.mark_posted(
            conn,
            topic.id,
            item_row["id"],
            summary,
            message_ids,
            now,
            topic.telegram_chat_id,
        )
        posted_count += 1

    if tail_rows:
        tail_message_id = None
        for chunk in split_message(format_digest_tail(tail_rows)):
            tail_message_id = await sender.send(topic.telegram_chat_id, chunk)

        for item_row in tail_rows:
            repo.mark_posted(
                conn,
                topic.id,
                item_row["id"],
                None,
                tail_message_id,
                now,
                topic.telegram_chat_id,
                map_discussion=False,
            )
        posted_count += len(tail_rows)

    return posted_count


async def run_digest(
    conn, topics: list[Topic], settings: Settings, sender: TelegramSender
) -> dict[str, int]:
    """Для каждой темы — свой дайджест. Ошибка одной темы не валит остальные."""
    results: dict[str, int] = {}
    for topic in topics:
        try:
            results[topic.id] = await build_and_send_digest(conn, topic, settings, sender)
        except Exception:  # noqa: BLE001 — ошибка одной темы не валит остальные
            logger.exception("digest failed for topic %s", topic.id)
            results[topic.id] = -1
        logger.info("digest topic=%s posted=%d", topic.id, results[topic.id])
    return results
