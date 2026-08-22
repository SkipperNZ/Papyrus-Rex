"""HTML-шаблон поста (§7): экранирование, ссылки на источники (включая
схлопнутые дубликаты из extra_json), разбиение сообщений >4096 символов."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from papyrus_rex.models import Summary
from papyrus_rex.taxonomy import TAGS, hashtags_for

TELEGRAM_MESSAGE_LIMIT = 4096

_SOURCE_LABELS = {
    "arxiv": "arXiv",
    "hf_papers": "HF Papers",
    "hackernews": "HN",
}


def escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _source_label(source: str, extra: dict) -> str:
    if source == "rss":
        return extra.get("feed_name", "blog").replace("_", " ").title()
    return _SOURCE_LABELS.get(source, source)


def _dup_signal_suffix(dup_source: str, merged: dict) -> str:
    if dup_source == "hackernews" and "points" in merged:
        return f" ({merged['points']} pts)"
    if dup_source == "hf_papers" and "upvotes" in merged:
        return f" ({merged['upvotes']} \U0001f44d)"
    return ""


def _build_links(item: Any) -> list[tuple[str, str]]:
    extra = json.loads(item["extra_json"] or "{}")
    links = [(_source_label(item["source"], extra), item["url"])]

    for merged in extra.get("merged", []):
        dup_source = merged["source"]
        label = _source_label(dup_source, merged) + _dup_signal_suffix(dup_source, merged)
        links.append((label, merged["url"]))

    return links


def _item_tag_ids(item: Any) -> list[str]:
    try:
        raw = item["tags_json"]
    except (KeyError, IndexError, TypeError):
        return []
    try:
        tags = json.loads(raw or "[]")
    except (json.JSONDecodeError, TypeError):
        return []
    known = {tag.id for tag in TAGS}
    order = {tag.id: index for index, tag in enumerate(TAGS)}
    return sorted(
        (tag for tag in dict.fromkeys(tags) if tag in known),
        key=order.__getitem__,
    )


def _format_tags(item: Any) -> str:
    hashtags = hashtags_for(_item_tag_ids(item))
    return f"🏷 {' '.join(hashtags)}" if hashtags else ""


def format_post(item: Any, score: int, summary: Summary) -> str:
    published_at = datetime.fromisoformat(item["published_at"]).date().isoformat()
    source_label = _source_label(item["source"], json.loads(item["extra_json"] or "{}"))

    bullets = "\n".join(f"• {escape_html(line)}" for line in summary.tldr)
    links = " · ".join(
        f'<a href="{escape_html(url)}">{escape_html(label)}</a>'
        for label, url in _build_links(item)
    )
    tags = _format_tags(item)
    tags_block = f"\n\n{tags}" if tags else ""

    return (
        f"⭐ {score}/10 · {escape_html(source_label)} · {published_at}\n"
        f"<b>{escape_html(item['title'])}</b>\n\n"
        f"{escape_html(summary.overview)}\n\n"
        f"{bullets}\n\n"
        f"<i>Как мы можем применить это у себя:</i> {escape_html(summary.how_to_apply)}"
        f"{tags_block}\n\n"
        f"{links}"
    )


def format_digest_header(topic_name: str, total: int) -> str:
    """Отдельное короткое сообщение-заголовок дайджеста (своё сообщение в Telegram,
    не склеенное со статьями)."""
    return f"\U0001f4cb <b>Дайджест: {escape_html(topic_name)}</b> — {total} материалов"


def format_digest_tail(tail_items: list[Any]) -> str:
    """Хвост дайджеста — одно отдельное сообщение, каждая строка со своей оценкой
    релевантности (item_row должен содержать поле relevance)."""
    lines = [f"<b>Ещё {len(tail_items)} материалов:</b>"]
    for item in tail_items:
        extra = json.loads(item["extra_json"] or "{}")
        label = _source_label(item["source"], extra)
        tags = _format_tags(item)
        tags_suffix = f" — {tags}" if tags else ""
        lines.append(
            f"⭐ {item['relevance']}/10 · "
            f'<a href="{escape_html(item["url"])}">{escape_html(item["title"])}</a>'
            f" ({escape_html(label)}){tags_suffix}"
        )
    return "\n".join(lines)


def split_message(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Режет по границе блока (двойной перевод строки), не разрывая HTML-тег
    внутри блока. Каждый чанк <= limit символов."""
    if len(text) <= limit:
        return [text]

    blocks = text.split("\n\n")
    chunks: list[str] = []
    current = ""

    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) > limit and current:
            chunks.append(current)
            current = block
        else:
            current = candidate

    if current:
        chunks.append(current)

    return chunks
