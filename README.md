# Papyrus Rex

Сервис мониторинга новых статей и материалов по заданным темам с постингом
суммаризаций в Telegram-каналы. Multi-tenant: несколько тем, у каждой свой
набор источников, свои критерии релевантности и свой канал.

Полное архитектурное описание — в [ARCHITECTURE.md](ARCHITECTURE.md).
Инструкции для разработки через Codex — в [AGENTS.md](AGENTS.md).

## Возможности

- **Источники**: arXiv, Hugging Face Daily Papers, Hacker News, RSS/Atom-блоги.
- **Дедупликация**: одна и та же статья из нескольких источников схлопывается
  в одну запись, сигналы (upvotes/points) мержатся.
- **Релевантность**: бесплатный keyword-префильтр → LLM-судья (строгая JSON-оценка
  0-10 с обоснованием).
- **Суммаризация**: TL;DR + конкретный блок «Как мы можем применить это у себя».
- **Доставка в Telegram**: `stream` (постим сразу) или `digest` (раз в день,
  топ-N с полной выжимкой + хвост остальных ссылками).
- **Диалог под постом**: бот отвечает в discussion thread с контекстом полного
  текста статьи и сохраняет историю разговора в SQLite.
- Идемпотентность на всех уровнях, изоляция ошибок (один упавший источник/статья
  не валит прогон), throttle без внешнего планировщика.

## Быстрый старт

```bash
uv sync
cp .env.example .env        # заполнить секреты (см. ниже)
```

### 1. Настроить `.env`

| Переменная | Обязательна | Описание |
|---|---|---|
| `DB_PATH` | нет (дефолт `prex.db`) | путь к SQLite-базе |
| `TELEGRAM_BOT_TOKEN` | для постинга | токен бота от @BotFather |
| `LLM_PRIMARY_MODEL`, `LLM_PRIMARY_BASE_URL`, `LLM_PRIMARY_API_KEY` | для LLM-вызовов | основная модель и её OpenAI-compatible endpoint |
| `LLM_FALLBACK_MODEL`, `LLM_FALLBACK_BASE_URL`, `LLM_FALLBACK_API_KEY` | нет | резервная модель; вызывается при ошибке или невалидном ответе основной |
| `LLM_PRIMARY_TIMEOUT_SECONDS`, `LLM_FALLBACK_TIMEOUT_SECONDS` | нет (дефолт 300) | полный timeout одного LLM-запроса |
| `LLM_PRIMARY_CONNECT_TIMEOUT_SECONDS`, `LLM_FALLBACK_CONNECT_TIMEOUT_SECONDS` | нет (5/10) | timeout подключения; позволяет быстро перейти на fallback |
| `LLM_PRIMARY_DISABLE_THINKING`, `LLM_FALLBACK_DISABLE_THINKING` | нет (`false`) | передать SGLang/vLLM `enable_thinking=false`; включать только для совместимого endpoint |
| `LLM_CALL_BUDGET` | нет (дефолт 300) | лимит LLM-вызовов за один прогон |
| `LLM_CONCURRENCY` | нет (дефолт 1) | параллельные judge/summary-вызовы (1-20) |
| `ARTICLE_TAGGING_ENABLED` | нет (дефолт `false`) | размечать новые статьи закрытой таксономией до judge/posting |
| `ARTICLE_TAGGING_BATCH_SIZE` | нет (дефолт 80) | статей в одном batch-вызове tagger (1-200) |
| `HEALTHCHECK_URL` | нет | пинг healthchecks.io в конце `run-once` |
| `DEDUP_FUZZY_ENABLED` | нет (дефолт `false`) | доп. ветка дедупа по схожести заголовков |

Основной и резервный профили применяются к tagger, judge, summary и ответам в обсуждениях.
Если основной endpoint недоступен, вернул API/network error, пустой ответ или дважды
не прошёл JSON-валидацию, вызов автоматически повторяется на fallback. Старые
`LLM_API_KEY`, `LLM_BASE_URL` и task-specific `LLM_*_MODEL` пока поддерживаются как
single-endpoint режим для обратной совместимости.

### 2. Настроить тему в `config/topics.yaml`

Один пример темы уже есть (`aicr`). Для новой темы — скопировать блок,
поменять `id`, `description` (это главный рычаг качества судьи), `keywords`,
источники, `telegram_chat_id`. Подробности всех полей — в
[ARCHITECTURE.md](ARCHITECTURE.md#конфигурация).

### 3. Подключить Telegram-бота

1. Создать бота через **@BotFather**, получить токен.
2. Добавить бота **администратором** в канал темы.
3. Узнать `chat_id` канала, вписать в `telegram_chat_id` темы.
4. Проверить: `uv run prex test-post --topic <id>`.

### 4. Запустить

```bash
uv run prex run-once --dry-run          # первый прогон: бэкфилл N дней, без постинга
uv run prex run-once --topic <id>       # прогнать одну тему по-настоящему
uv run prex digest --topic <id>         # собрать и отправить дайджест (mode: digest)
uv run prex stats --days 7              # счётчики по статусам
uv run prex discussions                 # long-poller вопросов под постами
uv run prex tag-backfill                # проставить теги существующим статьям, без постинга
uv run prex web                         # каталог статей и веб-Q&A на порту 8080
```

## CLI

| Команда | Описание |
|---|---|
| `prex run-once [--topic X] [--dry-run]` | один прогон: fetch → dedup → tag → prefilter → judge → (stream) post |
| `prex digest [--topic X]` | собрать и отправить дайджест (без `--topic` — все темы с `mode: digest`) |
| `prex stats [--topic X] [--days N]` | счётчики item'ов по статусам за последние N дней |
| `prex test-post --topic X` | тестовое сообщение в канал темы |
| `prex discussions` | отвечать на вопросы в привязанных группах обсуждений; настройка в [docs/discussions.md](docs/discussions.md) |
| `prex tag-backfill [--batch-size N] [--limit N] [--max-calls N]` | пакетно разметить существующие статьи текущей версией таксономии; Telegram не вызывается |
| `prex web` | запустить multi-instance каталог и веб-Q&A; настройка в [docs/web.md](docs/web.md) |

## Разработка

```bash
uv run pytest -q                                          # тесты (без сети, на фикстурах)
uv run ruff check src tests && uv run ruff format --check src tests   # линт
```

Конвенции для разработки — в [AGENTS.md](AGENTS.md).

Для независимого второго проекта рекомендуется отдельный экземпляр с собственной
SQLite-базой и конфигурацией. Готовый вариант для Tihon описан в
[deploy/tihon.md](deploy/tihon.md).

## Деплой

Proxmox LXC (Ubuntu 24.04) + Docker + systemd-таймеры. Пошаговая инструкция —
в [deploy/install.md](deploy/install.md).
