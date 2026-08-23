# Веб-каталог статей

Papyrus Rex предоставляет self-hosted каталог всех канонических статей из нескольких
изолированных инстансов. Интерфейс поддерживает поиск, сортировку по дате и рейтингу,
фильтрацию по закрытой таксономии и минимальному рейтингу, детальную карточку и
сохраняемый диалог по статье.

## Конфигурация инстансов

`WEB_INSTANCES_FILE` указывает на YAML того же формата, что и Telegram discussions:

```yaml
instances:
  - id: aicr
    name: AI Code Review
    db_path: /aicr-data/prex.db
    topics_path: /aicr-config/topics.yaml
  - id: tihon
    name: Tihon
    db_path: /tihon-data/prex.db
    topics_path: /tihon-config/topics.yaml
```

Если `name` не задан, используется имя первой темы из `topics_path`. Добавление нового
агрегатора не требует изменений приложения: достаточно смонтировать его SQLite и
topics YAML, затем добавить запись в список.

## Запуск

Локально:

```bash
WEB_INSTANCES_FILE=deploy/discussions.yaml uv run prex web
```

В production:

```bash
sudo cp deploy/papyrus-rex-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papyrus-rex-web.service
```

По умолчанию каталог доступен на `http://<host>:8080`. Сервис предназначен для
доверенной локальной сети. Перед публикацией в интернет нужно добавить reverse proxy,
HTTPS и аутентификацию, иначе любой посетитель сможет инициировать LLM-вызов.

## Диалоги

История веб-диалога хранится в таблицах `web_conversations` и `web_messages` той же
instance-БД. Браузер сохраняет только непрозрачный UUID диалога. Ответ использует тот
же загрузчик полного текста, защитный prompt и primary/fallback маршрут LLM, что и
Telegram discussions.

Для опубликованных статей карточка строит ссылку на Telegram-пост и, когда discussion
thread уже известен боту, сразу на комментарии. Старые сообщения Telegram не меняются.

## Граница Telegram-интеграции

Telegram Login можно добавить для подтверждения личности пользователя, но разрешение
`write` позволяет боту писать пользователю в личные сообщения и не даёт права писать
в группу от его имени. Bot API также может выставить только реакцию самого бота.
Поэтому нативное двустороннее объединение авторов комментариев и реакций не входит в
текущую версию. Безопасный текущий мост — ссылка из карточки в Telegram discussion.
