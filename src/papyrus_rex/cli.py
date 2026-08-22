"""CLI (typer): prex run-once [--topic] [--dry-run], prex digest, prex stats, prex test-post."""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import typer

from papyrus_rex import db, healthcheck, llm, repo, tagging
from papyrus_rex.config import ConfigError, load_settings, load_topics
from papyrus_rex.digest import run_digest
from papyrus_rex.discussions import run_discussion_bot
from papyrus_rex.pipeline import run_once

# регистрация источников (заполняет SOURCE_REGISTRY на импорте)
from papyrus_rex.sources import arxiv, hackernews, hf_papers, rss  # noqa: F401
from papyrus_rex.taxonomy import TAXONOMY_VERSION
from papyrus_rex.tg.sender import TelegramSender

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

app = typer.Typer(add_completion=False)


@app.callback()
def _main() -> None:
    """Papyrus Rex CLI."""


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )


def _export_dashboard(conn, settings) -> None:
    destination = settings.dashboard_db_path or str(
        Path(settings.db_path).with_name("dashboard.db")
    )
    try:
        repo.export_dashboard_snapshot(conn, destination)
    except Exception:  # dashboard freshness must not break article delivery
        logging.getLogger(__name__).exception("failed to export dashboard snapshot")


@app.command("run-once")
def run_once_cmd(
    topic: str | None = typer.Option(None, "--topic", help="Прогнать только эту тему"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Всё, кроме постинга в Telegram и записи posted",
    ),
) -> None:
    _setup_logging()
    try:
        topics = load_topics()
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    if topic:
        topics = [t for t in topics if t.id == topic]
        if not topics:
            typer.secho(f"Тема '{topic}' не найдена в конфиге", fg=typer.colors.RED)
            raise typer.Exit(code=1)

    settings = load_settings()
    conn = db.connect(settings.db_path)
    run_id = repo.start_run(conn, "run-once", topic_filter=topic, dry_run=dry_run)
    _export_dashboard(conn, settings)
    try:
        report = asyncio.run(run_once(conn, topics, settings, dry_run=dry_run))
        repo.record_source_runs(conn, run_id, report.source_results)
        repo.finish_run(
            conn,
            run_id,
            "warning" if report.errors else "success",
            new_count=len(report.new_items),
            judged_count=len(report.judged),
            posted_count=len(report.posted),
            errors=report.errors,
        )
    except Exception as exc:
        repo.finish_run(conn, run_id, "failed", errors=[f"{type(exc).__name__}: {exc}"])
        _export_dashboard(conn, settings)
        raise
    else:
        _export_dashboard(conn, settings)
    finally:
        conn.close()

    if settings.healthcheck_url:
        asyncio.run(healthcheck.ping(settings.healthcheck_url))

    typer.echo(f"Новых item'ов (после дедупа): {len(report.new_items)}")

    if report.judged:
        typer.echo(f"\n{'topic':<12} {'status':<16} {'score':<6} title")
        for ji in report.judged:
            score = str(ji.score) if ji.score is not None else "-"
            typer.echo(f"{ji.topic_id:<12} {ji.status:<16} {score:<6} {ji.title[:70]}")
        typer.echo(f"\nВсего обработано judge/prefilter: {len(report.judged)}")
    else:
        typer.echo("Нечего было прогнать через prefilter/judge.")

    if report.posted:
        typer.echo(f"\nОтправлено в Telegram ({len(report.posted)}):")
        for pi in report.posted:
            typer.echo(f"  {pi.topic_id:<12} msg_id={pi.tg_message_id:<10} {pi.title[:70]}")

    if report.errors:
        typer.secho(f"\nОшибки ({len(report.errors)}):", fg=typer.colors.YELLOW)
        for err in report.errors:
            typer.secho(f"  - {err}", fg=typer.colors.YELLOW)

    if dry_run:
        typer.echo("\n(--dry-run: постинг в Telegram пропущен)")


@app.command("test-post")
def test_post_cmd(
    topic: str = typer.Option(..., "--topic", help="Тема, чей канал протестировать"),
) -> None:
    """Отправить тестовое сообщение в канал темы — проверить токен/права бота."""
    _setup_logging()
    try:
        topics = load_topics()
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    matched = [t for t in topics if t.id == topic]
    if not matched:
        typer.secho(f"Тема '{topic}' не найдена в конфиге", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    settings = load_settings()
    if not settings.telegram_bot_token:
        typer.secho("TELEGRAM_BOT_TOKEN не задан в .env", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    target = matched[0]
    sender = TelegramSender(settings.telegram_bot_token)
    text = (
        "✅ <b>Тестовое сообщение от Papyrus Rex</b>\n"
        f"Тема: {target.name} ({target.id})\n"
        "Если видишь это — бот и канал настроены правильно."
    )
    message_id = asyncio.run(sender.send(target.telegram_chat_id, text))
    typer.echo(f"Отправлено в {target.telegram_chat_id}, message_id={message_id}")


@app.command("digest")
def digest_cmd(
    topic: str | None = typer.Option(
        None, "--topic", help="Только эта тема (иначе — все темы с mode=digest)"
    ),
) -> None:
    """Собрать и отправить дайджест: топ-N по score + хвост остальных ссылками."""
    _setup_logging()
    try:
        topics = load_topics()
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    if topic:
        topics = [t for t in topics if t.id == topic]
        if not topics:
            typer.secho(f"Тема '{topic}' не найдена в конфиге", fg=typer.colors.RED)
            raise typer.Exit(code=1)
    else:
        topics = [t for t in topics if t.mode == "digest"]
        if not topics:
            settings = load_settings()
            conn = db.connect(settings.db_path)
            try:
                run_id = repo.start_run(conn, "digest")
                repo.finish_run(conn, run_id, "success")
                _export_dashboard(conn, settings)
            finally:
                conn.close()
            typer.echo("Нет тем с mode=digest.")
            return

    settings = load_settings()
    if not settings.telegram_bot_token:
        typer.secho("TELEGRAM_BOT_TOKEN не задан в .env", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    conn = db.connect(settings.db_path)
    sender = TelegramSender(settings.telegram_bot_token)
    run_id = repo.start_run(conn, "digest", topic_filter=topic)
    _export_dashboard(conn, settings)
    try:
        results = asyncio.run(run_digest(conn, topics, settings, sender))
        errors = [f"digest:{topic_id}: failed" for topic_id, count in results.items() if count < 0]
        repo.finish_run(
            conn,
            run_id,
            "warning" if errors else "success",
            posted_count=sum(max(count, 0) for count in results.values()),
            errors=errors,
        )
    except Exception as exc:
        repo.finish_run(conn, run_id, "failed", errors=[f"{type(exc).__name__}: {exc}"])
        _export_dashboard(conn, settings)
        raise
    else:
        _export_dashboard(conn, settings)
    finally:
        conn.close()

    for topic_id, count in results.items():
        if count < 0:
            typer.secho(f"{topic_id}: ошибка при сборке дайджеста", fg=typer.colors.YELLOW)
        elif count == 0:
            typer.echo(f"{topic_id}: нечего постить")
        else:
            typer.echo(f"{topic_id}: дайджест отправлен, {count} материалов")


@app.command("dashboard-snapshot")
def dashboard_snapshot_cmd() -> None:
    """Create a consistent read-only SQLite snapshot for Grafana."""
    settings = load_settings()
    conn = db.connect(settings.db_path)
    try:
        _export_dashboard(conn, settings)
    finally:
        conn.close()
    typer.echo("Dashboard snapshot updated.")


@app.command("tag-backfill")
def tag_backfill_cmd(
    batch_size: int | None = typer.Option(
        None, "--batch-size", min=1, max=200, help="Статей в одном LLM-вызове"
    ),
    limit: int | None = typer.Option(None, "--limit", min=1, help="Обработать не более N статей"),
    max_calls: int | None = typer.Option(
        None, "--max-calls", min=1, help="Лимит LLM-вызовов для этого запуска"
    ),
) -> None:
    """Проставить канонические теги существующим статьям без постинга в Telegram."""
    _setup_logging()
    settings = load_settings()
    conn = db.connect(settings.db_path)
    chosen_batch_size = batch_size or settings.article_tagging_batch_size
    budget = llm.LlmBudget(limit=max_calls or settings.llm_call_budget)
    try:
        pending = repo.get_items_needing_tagging(conn, TAXONOMY_VERSION, limit=limit)
        if not pending:
            typer.echo(f"Все статьи уже размечены таксономией {TAXONOMY_VERSION}.")
            _export_dashboard(conn, settings)
            return

        typer.echo(
            f"К разметке: {len(pending)}; batch={chosen_batch_size}; taxonomy={TAXONOMY_VERSION}"
        )
        tagged_total = 0
        errors: list[str] = []
        for offset in range(0, len(pending), chosen_batch_size):
            if not budget.has_room():
                typer.secho(
                    "Лимит LLM-вызовов исчерпан; прогресс сохранён.",
                    fg=typer.colors.YELLOW,
                )
                break
            batch = pending[offset : offset + chosen_batch_size]
            tagged_count, batch_errors = asyncio.run(
                tagging.tag_and_store_resilient(conn, batch, settings, budget)
            )
            tagged_total += tagged_count
            errors.extend(batch_errors)
            typer.echo(
                f"Обработано {min(offset + len(batch), len(pending))}/{len(pending)}; "
                f"сохранено={tagged_total}; calls={budget.used}/{budget.limit}"
            )
        _export_dashboard(conn, settings)
    finally:
        conn.close()

    typer.echo(f"Готово: размечено {tagged_total} статей.")
    if errors:
        typer.secho(f"Не удалось разметить {len(errors)} статей:", fg=typer.colors.YELLOW)
        for error in errors[:20]:
            typer.secho(f"  - {error}", fg=typer.colors.YELLOW)


@app.command("discussions")
def discussions_cmd() -> None:
    """Long-poll Telegram comments and answer questions about posted articles."""
    _setup_logging()
    settings = load_settings()
    try:
        asyncio.run(run_discussion_bot(settings))
    except KeyboardInterrupt:
        typer.echo("Discussion poller stopped.")


@app.command("web")
def web_cmd() -> None:
    """Serve the multi-instance article catalogue and article Q&A."""
    import uvicorn

    from papyrus_rex.web import create_app

    _setup_logging()
    settings = load_settings()
    uvicorn.run(create_app(settings), host=settings.web_host, port=settings.web_port)


@app.command("stats")
def stats_cmd(
    topic: str | None = typer.Option(None, "--topic", help="Только эта тема"),
    days: int = typer.Option(7, "--days", help="За сколько последних дней считать"),
) -> None:
    """Счётчики item'ов по статусам (§9)."""
    _setup_logging()
    settings = load_settings()
    conn = db.connect(settings.db_path)
    try:
        since = datetime.now(UTC) - timedelta(days=days)
        rows = repo.get_stats(conn, topic, since)
    finally:
        conn.close()

    if not rows:
        typer.echo("Нет данных за этот период.")
        return

    typer.echo(f"{'topic':<12} {'status':<16} count")
    for row in rows:
        typer.echo(f"{row['topic']:<12} {row['status']:<16} {row['count']}")


if __name__ == "__main__":
    app()
