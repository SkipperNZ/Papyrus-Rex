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
| `LLM_API_KEY` | для judge/summarize | ключ провайдера (например, OpenRouter) |
| `LLM_BASE_URL` | нет | кастомный endpoint (для OpenRouter/Ollama/self-host) |
| `LLM_JUDGE_MODEL`, `LLM_SUMMARY_MODEL`, `LLM_CHAT_MODEL` | нет | строки моделей litellm |
| `LLM_CALL_BUDGET` | нет (дефолт 300) | лимит LLM-вызовов за один прогон |
| `LLM_CONCURRENCY` | нет (дефолт 1) | параллельные judge/summary-вызовы (1-20) |
| `HEALTHCHECK_URL` | нет | пинг healthchecks.io в конце `run-once` |
| `DEDUP_FUZZY_ENABLED` | нет (дефолт `false`) | доп. ветка дедупа по схожести заголовков |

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
```

## CLI

| Команда | Описание |
|---|---|
| `prex run-once [--topic X] [--dry-run]` | один прогон: fetch → dedup → prefilter → judge → (stream) post |
| `prex digest [--topic X]` | собрать и отправить дайджест (без `--topic` — все темы с `mode: digest`) |
| `prex stats [--topic X] [--days N]` | счётчики item'ов по статусам за последние N дней |
| `prex test-post --topic X` | тестовое сообщение в канал темы |
| `prex discussions` | отвечать на вопросы в привязанных группах обсуждений; настройка в [docs/discussions.md](docs/discussions.md) |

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
