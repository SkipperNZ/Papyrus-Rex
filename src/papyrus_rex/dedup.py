"""Нормализация для upsert'а (canonical_url, title_norm, arxiv_id) + каскад
кросс-источникового схлопывания дубликатов (§5.8).

Дедуп работает на уровне `items` (глобально, вне привязки к теме) — одна и та
же статья, пришедшая через arxiv и hf_papers, физически остаётся двумя
строками (разные source/external_id), но одна помечается `dup_of_item_id`
на другую, а её сигналы (upvotes/points/...) мержатся в `extra_json`
выжившего с префиксом источника-дубликата.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

from rapidfuzz import fuzz

_ARXIV_ID_RE = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")
_PUNCT_RE = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WS_RE = re.compile(r"\s+")
_TRACKING_PARAMS_PREFIXES = ("utm_", "ref", "fbclid", "gclid")
_TITLE_MATCH_WINDOW = timedelta(days=14)
FUZZY_TITLE_THRESHOLD = 92


def canonicalize_url(url: str) -> str:
    parts = urlsplit(url)
    scheme = "https"
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[len("www.") :]
    path = parts.path.rstrip("/") or ""
    query_pairs = [
        (k, v)
        for k, v in (p.split("=", 1) if "=" in p else (p, "") for p in parts.query.split("&") if p)
        if not k.lower().startswith(_TRACKING_PARAMS_PREFIXES)
    ]
    query = "&".join(f"{k}={v}" if v else k for k, v in sorted(query_pairs))
    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_title(title: str) -> str:
    lowered = title.strip().lower()
    no_punct = _PUNCT_RE.sub(" ", lowered)
    return _WS_RE.sub(" ", no_punct).strip()


def extract_arxiv_id(*texts: str | None) -> str | None:
    for text in texts:
        if not text:
            continue
        match = _ARXIV_ID_RE.search(text)
        if match:
            return match.group(1)
    return None


def _richness(row: sqlite3.Row) -> tuple[int, int, int]:
    """Эвристика "у кого больше метаданных" — arXiv обычно выигрывает."""
    return (
        1 if row["arxiv_id"] else 0,
        1 if row["source"] == "arxiv" else 0,
        len(row["abstract"] or ""),
    )


def _find_fuzzy_title_match(conn: sqlite3.Connection, row: sqlite3.Row, item_id: int) -> int | None:
    """M5, опционально (за флагом Settings.dedup_fuzzy_enabled): если точное
    совпадение title_norm не нашлось, ищем похожий заголовок (rapidfuzz
    token_sort_ratio > FUZZY_TITLE_THRESHOLD) среди items в том же 14-дневном
    окне — ловит дубли с чуть разным написанием (пунктуация, подзаголовки)."""
    published_at = datetime.fromisoformat(row["published_at"])
    window_start = (published_at - _TITLE_MATCH_WINDOW).isoformat()
    window_end = (published_at + _TITLE_MATCH_WINDOW).isoformat()
    candidates = conn.execute(
        "SELECT id, title_norm FROM items WHERE id != ? AND dup_of_item_id IS NULL "
        "AND published_at BETWEEN ? AND ?",
        (item_id, window_start, window_end),
    ).fetchall()

    best_id = None
    best_score = FUZZY_TITLE_THRESHOLD
    for candidate in candidates:
        score = fuzz.token_sort_ratio(row["title_norm"], candidate["title_norm"])
        if score > best_score:
            best_score = score
            best_id = candidate["id"]
    return best_id


def find_duplicate_of(
    conn: sqlite3.Connection, item_id: int, fuzzy_enabled: bool = False
) -> int | None:
    """Каскад §5.8: ищет среди ДРУГИХ (ещё не схлопнутых) items совпадение.
    Возвращает id найденного совпадения — какая из двух строк "выживет",
    решает collapse_item (обычно arXiv, см. _richness)."""
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return None

    if row["arxiv_id"]:
        match = conn.execute(
            "SELECT id FROM items WHERE arxiv_id = ? AND id != ? AND dup_of_item_id IS NULL "
            "ORDER BY id ASC LIMIT 1",
            (row["arxiv_id"], item_id),
        ).fetchone()
        if match:
            return match["id"]

    match = conn.execute(
        "SELECT id FROM items WHERE canonical_url = ? AND id != ? AND dup_of_item_id IS NULL "
        "ORDER BY id ASC LIMIT 1",
        (row["canonical_url"], item_id),
    ).fetchone()
    if match:
        return match["id"]

    published_at = datetime.fromisoformat(row["published_at"])
    window_start = (published_at - _TITLE_MATCH_WINDOW).isoformat()
    window_end = (published_at + _TITLE_MATCH_WINDOW).isoformat()
    match = conn.execute(
        "SELECT id FROM items WHERE title_norm = ? AND id != ? AND dup_of_item_id IS NULL "
        "AND published_at BETWEEN ? AND ? ORDER BY id ASC LIMIT 1",
        (row["title_norm"], item_id, window_start, window_end),
    ).fetchone()
    if match:
        return match["id"]

    if fuzzy_enabled:
        fuzzy_id = _find_fuzzy_title_match(conn, row, item_id)
        if fuzzy_id is not None:
            return fuzzy_id

    return None


def collapse_item(
    conn: sqlite3.Connection, item_id: int, fuzzy_enabled: bool = False
) -> int | None:
    """Найти дубликат item_id среди существующих items и схлопнуть: более
    "богатый" метаданными выживает, второй помечается dup_of_item_id, его
    extra мержится в extra_json выжившего с префиксом source_. Возвращает id
    выжившего ТОЛЬКО если сам item_id оказался дублем (проиграл) — вызывающий
    код (pipeline) использует это, чтобы убрать дубли из отчёта о новых item'ах.
    Если item_id сам оказался выжившим (поглотил другой item) — вернёт None."""
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return None
    if row["dup_of_item_id"] is not None:
        return row["dup_of_item_id"]  # уже был схлопнут раньше в этом же батче

    other_id = find_duplicate_of(conn, item_id, fuzzy_enabled)
    if other_id is None:
        return None

    other = conn.execute("SELECT * FROM items WHERE id = ?", (other_id,)).fetchone()
    survivor, dup = (row, other) if _richness(row) >= _richness(other) else (other, row)

    survivor_extra = json.loads(survivor["extra_json"] or "{}")
    dup_extra = json.loads(dup["extra_json"] or "{}")
    # namespaced отдельным ключом "merged" — иначе не отличить смерженный сигнал
    # дубликата от собственных полей источника, которые тоже могут заканчиваться
    # на "_url" (например hackernews: story_url, hn_discussion_url)
    survivor_extra.setdefault("merged", []).append(
        {"source": dup["source"], "url": dup["url"], **dup_extra}
    )

    with conn:
        conn.execute(
            "UPDATE items SET extra_json = ? WHERE id = ?",
            (json.dumps(survivor_extra, ensure_ascii=False), survivor["id"]),
        )
        conn.execute(
            "UPDATE items SET dup_of_item_id = ? WHERE id = ?",
            (survivor["id"], dup["id"]),
        )
    return survivor["id"] if dup["id"] == item_id else None


def collapse_new_items(
    conn: sqlite3.Connection, item_ids: list[int], fuzzy_enabled: bool = False
) -> dict[int, int]:
    """Прогнать каскад по всем переданным (новым) item'ам. Возвращает
    {item_id: survivor_id} для тех, что схлопнулись."""
    collapsed: dict[int, int] = {}
    for item_id in item_ids:
        survivor_id = collapse_item(conn, item_id, fuzzy_enabled)
        if survivor_id is not None:
            collapsed[item_id] = survivor_id
    return collapsed
