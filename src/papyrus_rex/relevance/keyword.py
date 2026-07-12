"""Keyword-префильтр (§6 ступень 1) — бесплатно режет большую часть потока
до того, как item попадёт к платному LLM-judge."""

from __future__ import annotations

import json
from typing import Any

from papyrus_rex.models import Topic


def passes_prefilter(topic: Topic, item_row: Any) -> bool:
    """item_row — строка items (title, abstract, source, extra_json и т.п.),
    обычно результат repo.get_pending_topic_items."""
    text = f"{item_row['title']} {item_row['abstract'] or ''}".lower()

    if any(neg.lower() in text for neg in topic.negative_keywords):
        return False

    if topic.keywords and not any(kw.lower() in text for kw in topic.keywords):
        return False

    if item_row["source"] == "hackernews":
        min_points = topic.sources.get("hackernews", {}).get("min_points")
        if min_points is not None:
            extra = json.loads(item_row["extra_json"] or "{}")
            if extra.get("points", 0) < min_points:
                return False

    return True
