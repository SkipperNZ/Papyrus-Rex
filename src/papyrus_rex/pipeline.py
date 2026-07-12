"""Оркестрация одного прогона (§9): fetch -> upsert -> dedup -> keyword-префильтр
-> LLM-judge -> (stream) summarize -> постинг в Telegram."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from papyrus_rex import dedup, llm, repo
from papyrus_rex.config import Settings
from papyrus_rex.models import RawItem, Topic
from papyrus_rex.relevance import keyword
from papyrus_rex.relevance.judge import judge_item
from papyrus_rex.sources.base import SOURCE_REGISTRY, SourceState
from papyrus_rex.summarize import summarize_item
from papyrus_rex.tg.format import format_post, split_message
from papyrus_rex.tg.sender import TelegramSender, TelegramSendError

logger = logging.getLogger(__name__)

OVERLAP = timedelta(hours=6)


@dataclass
class NewItem:
    topic_id: str
    source: str
    item_id: int
    raw: RawItem


@dataclass
class JudgedItem:
    topic_id: str
    item_id: int
    title: str
    status: str
    score: int | None
    reason: str | None


@dataclass
class PostedItem:
    topic_id: str
    item_id: int
    title: str
    tg_message_id: int


@dataclass
class RunReport:
    new_items: list[NewItem] = field(default_factory=list)
    judged: list[JudgedItem] = field(default_factory=list)
    posted: list[PostedItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _resolve_since(topic: Topic, state: SourceState | None, now: datetime) -> datetime | None:
    """None означает "не время фетчить" (poll_interval ещё не истёк)."""
    if state is None or state.last_run_at is None:
        return now - timedelta(days=topic.initial_backfill_days)
    if now - state.last_run_at < timedelta(hours=topic.poll_interval_hours):
        return None
    return state.last_run_at - OVERLAP


async def _fetch_topic_sources(conn, topic: Topic, now: datetime, report: RunReport) -> None:
    for source_name, source_cfg in topic.sources.items():
        source_key = f"{source_name}:{topic.id}"
        try:
            source_cls = SOURCE_REGISTRY[source_name]
            state = repo.get_source_state(conn, source_key) or SourceState(source_key=source_key)
            since = _resolve_since(topic, state, now)
            if since is None:
                logger.info("skip %s: poll_interval_hours not elapsed yet", source_key)
                continue

            source = source_cls(source_cfg)
            result = await source.fetch(since=since, state=state)

            for raw in result.items:
                item_id, created = repo.upsert_item(conn, raw)
                if created:
                    report.new_items.append(
                        NewItem(topic_id=topic.id, source=source_name, item_id=item_id, raw=raw)
                    )

            repo.update_source_state(conn, source_key, last_run_at=now, cursor=result.cursor)
        except Exception as exc:  # noqa: BLE001 — ошибка одного источника не валит прогон
            logger.exception("source %s failed", source_key)
            report.errors.append(f"{source_key}: {exc}")


async def _relevance_stage(
    conn, topic: Topic, settings: Settings, budget: llm.LlmBudget, report: RunReport
) -> None:
    pending = repo.get_pending_topic_items(conn, topic.id)
    for item_row in pending:
        item_id = item_row["id"]

        if not keyword.passes_prefilter(topic, item_row):
            repo.update_topic_item_status(conn, topic.id, item_id, "prefiltered_out")
            report.judged.append(
                JudgedItem(topic.id, item_id, item_row["title"], "prefiltered_out", None, None)
            )
            continue

        if not budget.has_room():
            logger.warning(
                "LLM call budget exhausted (%d/%d) — item %d stays 'new' for next run",
                budget.used,
                budget.limit,
                item_id,
            )
            continue

        budget.consume()
        try:
            verdict = await judge_item(topic, item_row, settings)
        except llm.LlmError as exc:
            logger.error("judge failed for item %d: %s", item_id, exc)
            report.errors.append(f"judge:{topic.id}:{item_id}: {exc}")
            continue

        status = "pending_post" if verdict.score >= topic.judge_threshold else "judged_out"
        repo.save_judge_verdict(conn, topic.id, item_id, verdict, status)
        report.judged.append(
            JudgedItem(topic.id, item_id, item_row["title"], status, verdict.score, verdict.reason)
        )


async def _posting_stage(
    conn,
    topic: Topic,
    settings: Settings,
    sender: TelegramSender | None,
    report: RunReport,
    dry_run: bool,
) -> None:
    if topic.mode != "stream":
        return
    if dry_run:
        logger.info("--dry-run: постинг темы %s пропущен", topic.id)
        return
    if sender is None:
        logger.warning("TELEGRAM_BOT_TOKEN не задан — постинг темы %s пропущен", topic.id)
        return

    for item_row in repo.get_items_pending_post(conn, topic.id):
        item_id = item_row["id"]
        try:
            summary = await summarize_item(topic, item_row, settings)
            text = format_post(item_row, item_row["relevance"], summary)

            message_ids = [
                await sender.send(topic.telegram_chat_id, chunk) for chunk in split_message(text)
            ]

            repo.mark_posted(conn, topic.id, item_id, summary, message_ids[0], datetime.now(UTC))
            report.posted.append(PostedItem(topic.id, item_id, item_row["title"], message_ids[0]))
        except (llm.LlmError, TelegramSendError) as exc:
            logger.error("posting failed for item %d: %s", item_id, exc)
            report.errors.append(f"post:{topic.id}:{item_id}: {exc}")
            continue


async def run_topic(
    conn,
    topic: Topic,
    settings: Settings,
    budget: llm.LlmBudget,
    sender: TelegramSender | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
) -> RunReport:
    now = now or datetime.now(UTC)
    report = RunReport()

    await _fetch_topic_sources(conn, topic, now, report)

    collapsed = dedup.collapse_new_items(
        conn, [ni.item_id for ni in report.new_items], settings.dedup_fuzzy_enabled
    )
    if collapsed:
        report.new_items = [ni for ni in report.new_items if ni.item_id not in collapsed]

    repo.register_new_topic_items(conn, topic.id, [ni.item_id for ni in report.new_items])
    await _relevance_stage(conn, topic, settings, budget, report)
    await _posting_stage(conn, topic, settings, sender, report, dry_run)

    logger.info(
        "topic=%s new=%d judged=%d posted=%d errors=%d",
        topic.id,
        len(report.new_items),
        len(report.judged),
        len(report.posted),
        len(report.errors),
    )
    return report


async def run_once(
    conn, topics: list[Topic], settings: Settings, dry_run: bool = False
) -> RunReport:
    budget = llm.LlmBudget(limit=settings.llm_call_budget)
    sender = TelegramSender(settings.telegram_bot_token) if settings.telegram_bot_token else None
    combined = RunReport()
    for topic in topics:
        report = await run_topic(conn, topic, settings, budget, sender, dry_run=dry_run)
        combined.new_items.extend(report.new_items)
        combined.judged.extend(report.judged)
        combined.posted.extend(report.posted)
        combined.errors.extend(report.errors)
    return combined
