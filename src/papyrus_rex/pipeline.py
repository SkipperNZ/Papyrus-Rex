"""Оркестрация одного прогона (§9): fetch -> upsert -> dedup -> keyword-префильтр
-> LLM-judge -> (stream) summarize -> постинг в Telegram."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from papyrus_rex import dedup, llm, repo, tagging
from papyrus_rex.config import Settings
from papyrus_rex.models import RawItem, Topic
from papyrus_rex.relevance import keyword
from papyrus_rex.relevance.judge import judge_item
from papyrus_rex.sources.base import SOURCE_REGISTRY, SourceState
from papyrus_rex.summarize import summarize_item
from papyrus_rex.taxonomy import TAXONOMY_VERSION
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
class FetchedItem:
    source: str
    item_id: int
    raw: RawItem
    created: bool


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
class SourceRunResult:
    topic_id: str
    source: str
    status: str
    started_at: datetime
    finished_at: datetime
    fetched_count: int = 0
    new_count: int = 0
    error: str | None = None


@dataclass
class RunReport:
    new_items: list[NewItem] = field(default_factory=list)
    judged: list[JudgedItem] = field(default_factory=list)
    posted: list[PostedItem] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    source_results: list[SourceRunResult] = field(default_factory=list)
    tagged_count: int = 0


def _resolve_since(topic: Topic, state: SourceState | None, now: datetime) -> datetime | None:
    """None означает "не время фетчить" (poll_interval ещё не истёк)."""
    if state is None or state.last_run_at is None:
        return now - timedelta(days=topic.initial_backfill_days)
    if now - state.last_run_at < timedelta(hours=topic.poll_interval_hours):
        return None
    return state.last_run_at - OVERLAP


async def _fetch_topic_sources(
    conn, topic: Topic, now: datetime, report: RunReport
) -> list[FetchedItem]:
    fetched_items: list[FetchedItem] = []
    for source_name, source_cfg in topic.sources.items():
        source_key = f"{source_name}:{topic.id}"
        source_started = datetime.now(UTC)
        try:
            source_cls = SOURCE_REGISTRY[source_name]
            state = repo.get_source_state(conn, source_key) or SourceState(source_key=source_key)
            since = _resolve_since(topic, state, now)
            if since is None:
                logger.info("skip %s: poll_interval_hours not elapsed yet", source_key)
                report.source_results.append(
                    SourceRunResult(
                        topic.id, source_name, "skipped", source_started, datetime.now(UTC)
                    )
                )
                continue

            source = source_cls(source_cfg)
            result = await source.fetch(since=since, state=state)

            for raw in result.items:
                item_id, created = repo.upsert_item(conn, raw)
                fetched_items.append(FetchedItem(source_name, item_id, raw, created))

            repo.update_source_state(
                conn,
                source_key,
                last_run_at=now if result.complete else state.last_run_at,
                cursor=result.cursor,
            )
            source_status = "success" if result.complete else "partial"
            if result.error:
                report.errors.append(f"{source_key}: {result.error}")
            report.source_results.append(
                SourceRunResult(
                    topic.id,
                    source_name,
                    source_status,
                    source_started,
                    datetime.now(UTC),
                    fetched_count=len(result.items),
                    error=result.error,
                )
            )
        except Exception as exc:  # noqa: BLE001 — ошибка одного источника не валит прогон
            logger.exception("source %s failed", source_key)
            report.errors.append(f"{source_key}: {exc}")
            report.source_results.append(
                SourceRunResult(
                    topic.id,
                    source_name,
                    "failed",
                    source_started,
                    datetime.now(UTC),
                    error=str(exc),
                )
            )
    return fetched_items


def _register_topic_items(
    conn, topic: Topic, settings: Settings, fetched_items: list[FetchedItem], report: RunReport
) -> None:
    created_ids = list(dict.fromkeys(item.item_id for item in fetched_items if item.created))
    dedup.collapse_new_items(conn, created_ids, settings.dedup_fuzzy_enabled)

    representatives: dict[int, FetchedItem] = {}
    for item in fetched_items:
        survivor_id = repo.resolve_item_id(conn, item.item_id)
        current = representatives.get(survivor_id)
        if current is None or item.item_id == survivor_id:
            representatives[survivor_id] = item

    inserted_ids = repo.register_new_topic_items(conn, topic.id, list(representatives))
    for item_id in inserted_ids:
        item = representatives[item_id]
        report.new_items.append(NewItem(topic.id, item.source, item_id, item.raw))

    inserted_by_source = Counter(representatives[item_id].source for item_id in inserted_ids)
    for source_result in report.source_results:
        source_result.new_count = inserted_by_source[source_result.source]


async def _tagging_stage(
    conn, topic: Topic, settings: Settings, budget: llm.LlmBudget, report: RunReport
) -> None:
    if not settings.article_tagging_enabled:
        return
    pending = repo.get_items_needing_tagging(
        conn,
        TAXONOMY_VERSION,
        topic=topic.id,
        statuses=("new", "pending_post"),
    )
    batch_size = settings.article_tagging_batch_size
    for offset in range(0, len(pending), batch_size):
        if not budget.has_room():
            logger.warning("tagging stopped: LLM call budget exhausted")
            break
        tagged_count, errors = await tagging.tag_and_store_resilient(
            conn,
            pending[offset : offset + batch_size],
            settings,
            budget,
        )
        report.tagged_count += tagged_count
        report.errors.extend(f"{topic.id}:{error}" for error in errors)


async def _relevance_stage(
    conn, topic: Topic, settings: Settings, budget: llm.LlmBudget, report: RunReport
) -> None:
    pending = repo.get_pending_topic_items(conn, topic.id)
    judge_batch = []
    budget_warning_logged = False

    async def flush_judge_batch() -> None:
        nonlocal judge_batch
        if not judge_batch:
            return

        async def judge_safely(item_row):
            try:
                return item_row, await judge_item(topic, item_row, settings), None
            except llm.LlmError as exc:
                return item_row, None, exc

        results = await asyncio.gather(*(judge_safely(row) for row in judge_batch))
        judge_batch = []
        for item_row, verdict, error in results:
            item_id = item_row["id"]
            if error is not None:
                logger.error("judge failed for item %d: %s", item_id, error)
                report.errors.append(f"judge:{topic.id}:{item_id}: {error}")
                continue

            status = "pending_post" if verdict.score >= topic.judge_threshold else "judged_out"
            repo.save_judge_verdict(conn, topic.id, item_id, verdict, status)
            report.judged.append(
                JudgedItem(
                    topic.id,
                    item_id,
                    item_row["title"],
                    status,
                    verdict.score,
                    verdict.reason,
                )
            )

    for item_row in pending:
        item_id = item_row["id"]

        if not keyword.passes_prefilter(topic, item_row):
            repo.update_topic_item_status(conn, topic.id, item_id, "prefiltered_out")
            report.judged.append(
                JudgedItem(topic.id, item_id, item_row["title"], "prefiltered_out", None, None)
            )
            continue

        if not budget.has_room():
            if not budget_warning_logged:
                logger.warning(
                    "LLM call budget exhausted (%d/%d) — remaining items stay 'new'",
                    budget.used,
                    budget.limit,
                )
                budget_warning_logged = True
            continue

        budget.consume()
        judge_batch.append(item_row)
        if len(judge_batch) >= settings.llm_concurrency:
            await flush_judge_batch()

    await flush_judge_batch()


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

    pending = repo.get_items_pending_post(
        conn,
        topic.id,
        TAXONOMY_VERSION if settings.article_tagging_enabled else None,
    )
    semaphore = asyncio.Semaphore(settings.llm_concurrency)

    async def summarize_safely(item_row):
        async with semaphore:
            try:
                return item_row, await summarize_item(topic, item_row, settings), None
            except llm.LlmError as exc:
                return item_row, None, exc

    summary_tasks = [asyncio.create_task(summarize_safely(row)) for row in pending]
    for task in summary_tasks:
        item_row, summary, summary_error = await task
        item_id = item_row["id"]
        if summary_error is not None:
            logger.error("posting failed for item %d: %s", item_id, summary_error)
            report.errors.append(f"post:{topic.id}:{item_id}: {summary_error}")
            continue

        try:
            text = format_post(item_row, item_row["relevance"], summary)
            message_ids = [
                await sender.send(topic.telegram_chat_id, chunk) for chunk in split_message(text)
            ]
        except TelegramSendError as exc:
            logger.error("posting failed for item %d: %s", item_id, exc)
            report.errors.append(f"post:{topic.id}:{item_id}: {exc}")
            continue

        repo.mark_posted(
            conn,
            topic.id,
            item_id,
            summary,
            message_ids,
            datetime.now(UTC),
            topic.telegram_chat_id,
        )
        report.posted.append(PostedItem(topic.id, item_id, item_row["title"], message_ids[0]))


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

    fetched_items = await _fetch_topic_sources(conn, topic, now, report)
    _register_topic_items(conn, topic, settings, fetched_items, report)
    await _tagging_stage(conn, topic, settings, budget, report)
    await _relevance_stage(conn, topic, settings, budget, report)
    await _posting_stage(conn, topic, settings, sender, report, dry_run)

    logger.info(
        "topic=%s new=%d tagged=%d judged=%d posted=%d errors=%d",
        topic.id,
        len(report.new_items),
        report.tagged_count,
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
        combined.source_results.extend(report.source_results)
        combined.tagged_count += report.tagged_count
    return combined
