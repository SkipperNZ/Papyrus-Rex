"""On-demand, cached article text extraction for discussion answers."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura

from papyrus_rex import repo

REQUEST_TIMEOUT = 40.0
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
MIN_FULL_TEXT_CHARS = 800
CACHE_RETRY_AFTER = timedelta(hours=24)
MAX_REDIRECTS = 5
USER_AGENT = "papyrus-rex/0.1 article-reader"
CONTEXT_MARKER = "Papyrus Rex article context v2"


@dataclass(frozen=True)
class ArticleContext:
    text: str
    quality: str
    source_url: str | None
    error: str | None = None


class _CitationMetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.authors: list[str] = []
        self._person_name_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value for key, value in attrs if value is not None}
        classes = (values.get("class") or "").split()
        if tag.lower() == "span" and "ltx_personname" in classes:
            self._person_name_parts = []
            return
        if tag.lower() != "meta":
            return
        name = (values.get("name") or values.get("property") or "").lower()
        content = (values.get("content") or "").strip()
        if name in {"citation_author", "dc.creator"} and content:
            self.authors.append(content)

    def handle_data(self, data: str) -> None:
        if self._person_name_parts is not None:
            self._person_name_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "span" and self._person_name_parts is not None:
            author = " ".join("".join(self._person_name_parts).split())
            if author:
                self.authors.append(author)
            self._person_name_parts = None


def _article_metadata(item_row, html: str = "") -> str:
    parser = _CitationMetadataParser()
    if html:
        parser.feed(html)
    try:
        stored_authors = json.loads(item_row["extra_json"] or "{}").get("authors", [])
    except (TypeError, ValueError):
        stored_authors = []
    authors = list(dict.fromkeys([*stored_authors, *parser.authors]))
    lines = [
        CONTEXT_MARKER,
        f"Title: {item_row['title']}",
        f"Canonical URL: {item_row['url']}",
    ]
    if item_row["arxiv_id"]:
        lines.append(f"arXiv ID: {item_row['arxiv_id']}")
    if item_row["published_at"]:
        lines.append(f"Published: {item_row['published_at']}")
    if authors:
        lines.append(f"Authors: {', '.join(authors)}")
    return "\n".join(lines)


def _candidate_urls(item_row) -> list[str]:
    candidates: list[str] = []
    if item_row["arxiv_id"]:
        candidates.append(f"https://arxiv.org/html/{item_row['arxiv_id']}")
    candidates.append(item_row["url"])
    extra = json.loads(item_row["extra_json"] or "{}")
    if extra.get("story_url"):
        candidates.append(extra["story_url"])
    candidates.extend(entry["url"] for entry in extra.get("merged", []) if entry.get("url"))
    return list(dict.fromkeys(candidates))


def _fallback_text(item_row) -> str:
    parts = [item_row["abstract"] or ""]
    if item_row["summary_json"]:
        try:
            summary = json.loads(item_row["summary_json"])
        except (TypeError, ValueError):
            pass
        else:
            parts.extend(
                [
                    summary.get("overview", ""),
                    "\n".join(summary.get("tldr", [])),
                    summary.get("how_to_apply") or summary.get("why_relevant", ""),
                ]
            )
    return "\n\n".join(part.strip() for part in parts if part and part.strip())


async def _ensure_public_http_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("only public http(s) article URLs are allowed")
    addresses = await asyncio.to_thread(
        socket.getaddrinfo,
        parsed.hostname,
        parsed.port or (443 if parsed.scheme == "https" else 80),
        type=socket.SOCK_STREAM,
    )
    for address in {entry[4][0] for entry in addresses}:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise ValueError(f"article URL resolves to non-public address: {address}")


async def _download_html(client: httpx.AsyncClient, url: str) -> tuple[str, str]:
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        await _ensure_public_http_url(current)
        response = await client.get(
            current,
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=False,
        )
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise ValueError("redirect without Location")
            current = urljoin(current, location)
            continue
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").lower()
        if "pdf" in content_type:
            raise ValueError("PDF-only article has no extractable HTML")
        if len(response.content) > MAX_DOWNLOAD_BYTES:
            raise ValueError("article response exceeds download limit")
        return response.text, str(response.url)
    raise ValueError("too many article redirects")


async def load_article_context(conn, item_row, max_chars: int) -> ArticleContext:
    cached = repo.get_article_context(conn, item_row["id"])
    if cached is not None:
        fetched_at = datetime.fromisoformat(cached["fetched_at"])
        is_current_format = (cached["content"] or "").startswith(CONTEXT_MARKER)
        if is_current_format and (
            cached["quality"] == "full" or datetime.now(UTC) - fetched_at < CACHE_RETRY_AFTER
        ):
            return ArticleContext(
                cached["content"] or "",
                cached["quality"],
                cached["source_url"],
                cached["error_text"],
            )

    errors: list[str] = []
    metadata = _article_metadata(item_row)
    async with httpx.AsyncClient() as client:
        for url in _candidate_urls(item_row):
            try:
                html, final_url = await _download_html(client, url)
                candidate_metadata = _article_metadata(item_row, html)
                if "\nAuthors: " in candidate_metadata:
                    metadata = candidate_metadata
                extracted = await asyncio.to_thread(
                    trafilatura.extract,
                    html,
                    include_comments=False,
                    include_tables=True,
                )
                if not extracted or len(extracted) < MIN_FULL_TEXT_CHARS:
                    raise ValueError("page did not contain enough article text")
            except Exception as exc:  # one source URL must not block the fallback
                errors.append(f"{url}: {type(exc).__name__}: {exc}")
                continue

            content = f"{candidate_metadata}\n\nArticle body:\n{extracted}"[:max_chars]
            repo.save_article_context(
                conn,
                item_id=item_row["id"],
                content=content,
                source_url=final_url,
                quality="full",
                error_text=None,
            )
            return ArticleContext(content, "full", final_url)

    fallback_body = _fallback_text(item_row)
    fallback = f"{metadata}\n\nAvailable abstract and posted summary:\n{fallback_body}"[:max_chars]
    error = "\n".join(errors)[-4000:] or "full text unavailable"
    repo.save_article_context(
        conn,
        item_id=item_row["id"],
        content=fallback,
        source_url=item_row["url"],
        quality="abstract",
        error_text=error,
    )
    return ArticleContext(fallback, "abstract", item_row["url"], error)
