"""Self-hosted multi-instance article catalogue and grounded article Q&A."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import yaml
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from papyrus_rex import db, llm, repo
from papyrus_rex.article_reader import load_article_context
from papyrus_rex.config import DEFAULT_TOPICS_PATH, Settings, load_topics
from papyrus_rex.discussions import build_answer_messages
from papyrus_rex.models import Topic
from papyrus_rex.taxonomy import TAGS, TAGS_BY_ID, TAXONOMY_VERSION

MAX_ANSWER_TOKENS = 700
STATIC_DIR = Path(__file__).with_name("web_static")


class WebInstanceSpec(BaseModel):
    id: str
    name: str | None = None
    db_path: str
    topics_path: str


class WebDeployment(BaseModel):
    instances: list[WebInstanceSpec]


@dataclass(frozen=True)
class WebInstance:
    id: str
    name: str
    db_path: str
    topics: dict[str, Topic]

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)


class QuestionRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10_000)
    conversation_id: str | None = None


def _load_instances(settings: Settings) -> dict[str, WebInstance]:
    config_path = settings.web_instances_file or settings.discussion_instances_file
    if config_path:
        raw = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
        try:
            specs = WebDeployment.model_validate(raw).instances
        except ValidationError as exc:
            raise RuntimeError(f"invalid web instance config {config_path}: {exc}") from exc
    else:
        specs = [
            WebInstanceSpec(
                id="default",
                db_path=settings.db_path,
                topics_path=str(DEFAULT_TOPICS_PATH),
            )
        ]

    instances: dict[str, WebInstance] = {}
    for spec in specs:
        topics = {topic.id: topic for topic in load_topics(spec.topics_path)}
        name = spec.name or next(iter(topics.values())).name
        if spec.id in instances:
            raise RuntimeError(f"duplicate web instance id: {spec.id}")
        instances[spec.id] = WebInstance(spec.id, name, spec.db_path, topics)
    if not instances:
        raise RuntimeError("web instance config has no instances")
    return instances


def _parse_json(raw: str | None, fallback: Any) -> Any:
    try:
        return json.loads(raw or "")
    except (TypeError, ValueError):
        return fallback


def _telegram_url(instance: WebInstance, row: sqlite3.Row) -> str | None:
    message_id = row["tg_message_id"]
    topic = instance.topics.get(row["topic"])
    if not message_id or topic is None:
        return None
    chat_id = topic.telegram_chat_id.strip()
    if chat_id.startswith("@"):
        base = f"https://t.me/{chat_id[1:]}/{message_id}"
    elif chat_id.startswith("-100"):
        base = f"https://t.me/c/{chat_id[4:]}/{message_id}"
    else:
        return None
    thread_id = row["discussion_thread_id"]
    return f"{base}?comment={thread_id}" if thread_id else base


def _serialize_article(instance: WebInstance, row: sqlite3.Row, *, detail: bool) -> dict:
    tags = _parse_json(row["tags_json"], [])
    summary = _parse_json(row["summary_json"], {})
    extra = _parse_json(row["extra_json"], {})
    description = summary.get("overview") or row["abstract"] or "Описание отсутствует."
    result = {
        "id": row["id"],
        "instance_id": instance.id,
        "topic": row["topic"],
        "source": row["source"],
        "title": row["title"],
        "description": description,
        "url": row["url"],
        "telegram_url": _telegram_url(instance, row),
        "published_at": row["published_at"],
        "fetched_at": row["fetched_at"],
        "score": row["score"],
        "status": row["status"],
        "tags": [
            {
                "id": tag_id,
                "label": TAGS_BY_ID[tag_id].label_ru,
                "facet": TAGS_BY_ID[tag_id].facet,
            }
            for tag_id in tags
            if tag_id in TAGS_BY_ID
        ],
    }
    if detail:
        result.update(
            {
                "abstract": row["abstract"],
                "arxiv_id": row["arxiv_id"],
                "authors": extra.get("authors", []),
                "judge_reason": row["judge_reason"],
                "tldr": summary.get("tldr", []),
                "how_to_apply": summary.get("how_to_apply") or summary.get("why_relevant"),
            }
        )
    return result


def _instance_or_404(instances: dict[str, WebInstance], instance_id: str) -> WebInstance:
    instance = instances.get(instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Агрегатор не найден")
    return instance


def _validated_conversation_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Некорректный идентификатор диалога") from exc


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    instances = _load_instances(settings)
    app = FastAPI(title="Papyrus Rex Library", docs_url=None, redoc_url=None)
    app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/instances")
    async def list_instances() -> dict:
        result = []
        for instance in instances.values():
            conn = instance.connect()
            try:
                _, count = repo.list_web_articles(conn, limit=1)
            finally:
                conn.close()
            result.append({"id": instance.id, "name": instance.name, "article_count": count})
        return {"instances": result, "taxonomy_version": TAXONOMY_VERSION}

    @app.get("/api/instances/{instance_id}/tags")
    async def list_tags(instance_id: str) -> dict:
        instance = _instance_or_404(instances, instance_id)
        conn = instance.connect()
        try:
            counts = repo.get_web_tag_counts(conn)
        finally:
            conn.close()
        return {
            "tags": [
                {
                    "id": tag.id,
                    "label": tag.label_ru,
                    "facet": tag.facet,
                    "count": counts.get(tag.id, 0),
                }
                for tag in TAGS
                if counts.get(tag.id, 0)
            ]
        }

    @app.get("/api/instances/{instance_id}/articles")
    async def list_articles(
        instance_id: str,
        q: str = "",
        tags: Annotated[list[str] | None, Query()] = None,
        min_score: Annotated[int, Query(ge=0, le=10)] = 0,
        sort: str = "newest",
        limit: Annotated[int, Query(ge=1, le=100)] = 40,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict:
        instance = _instance_or_404(instances, instance_id)
        selected_tags = tuple(dict.fromkeys(tags or []))
        unknown = set(selected_tags) - set(TAGS_BY_ID)
        if unknown:
            raise HTTPException(status_code=400, detail=f"Неизвестные теги: {sorted(unknown)}")
        conn = instance.connect()
        try:
            rows, total = repo.list_web_articles(
                conn,
                search=q,
                tags=selected_tags,
                min_score=min_score,
                sort=sort,
                limit=limit,
                offset=offset,
            )
        finally:
            conn.close()
        return {
            "items": [_serialize_article(instance, row, detail=False) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    @app.get("/api/instances/{instance_id}/articles/{item_id}")
    async def get_article(instance_id: str, item_id: int) -> dict:
        instance = _instance_or_404(instances, instance_id)
        conn = instance.connect()
        try:
            row = repo.get_web_article(conn, item_id)
        finally:
            conn.close()
        if row is None:
            raise HTTPException(status_code=404, detail="Статья не найдена")
        return _serialize_article(instance, row, detail=True)

    @app.get("/api/instances/{instance_id}/articles/{item_id}/conversations/{conversation_id}")
    async def get_conversation(instance_id: str, item_id: int, conversation_id: str) -> dict:
        instance = _instance_or_404(instances, instance_id)
        conversation_id = _validated_conversation_id(conversation_id)
        conn = instance.connect()
        try:
            conversation = repo.get_web_conversation(conn, conversation_id, item_id)
            if conversation is None:
                raise HTTPException(status_code=404, detail="Диалог не найден")
            messages = repo.get_web_messages(conn, conversation_id)
        finally:
            conn.close()
        return {"conversation_id": conversation_id, "messages": [dict(row) for row in messages]}

    @app.post("/api/instances/{instance_id}/articles/{item_id}/questions")
    async def ask_question(instance_id: str, item_id: int, request: QuestionRequest) -> dict:
        instance = _instance_or_404(instances, instance_id)
        question = request.text.strip()[: settings.discussion_max_question_chars]
        if not question:
            raise HTTPException(status_code=400, detail="Вопрос не может быть пустым")

        conn = instance.connect()
        try:
            article = repo.get_web_article(conn, item_id)
            if article is None or not article["topic"]:
                raise HTTPException(status_code=404, detail="Статья не найдена")
            if request.conversation_id:
                conversation_id = _validated_conversation_id(request.conversation_id)
                if repo.get_web_conversation(conn, conversation_id, item_id) is None:
                    raise HTTPException(status_code=404, detail="Диалог не найден")
            else:
                conversation_id = str(uuid.uuid4())
                repo.create_web_conversation(conn, conversation_id, item_id)

            history = repo.get_web_messages(
                conn, conversation_id, settings.discussion_history_messages
            )
            item_row = repo.get_discussion_item(conn, article["topic"], item_id)
            context = await load_article_context(conn, item_row, settings.article_context_max_chars)
            repo.save_web_message(conn, conversation_id, "user", question)
            try:
                answer = await llm.call_text(
                    endpoints=settings.llm_endpoints(settings.llm_chat_model),
                    messages=build_answer_messages(
                        instance.topics[article["topic"]],
                        item_row,
                        context,
                        history,
                        question,
                    ),
                    max_tokens=MAX_ANSWER_TOKENS,
                )
            except llm.LlmError as exc:
                raise HTTPException(status_code=502, detail="Модель временно недоступна") from exc
            repo.save_web_message(conn, conversation_id, "assistant", answer)
            messages = repo.get_web_messages(conn, conversation_id)
        finally:
            conn.close()
        return {
            "conversation_id": conversation_id,
            "answer": answer,
            "messages": [dict(row) for row in messages],
            "context_quality": context.quality,
        }

    return app
