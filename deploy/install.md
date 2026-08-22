# Установка Papyrus Rex: Docker на Proxmox LXC

Целевая среда (§10): LXC-контейнер (Ubuntu 24.04) на домашнем Proxmox с Docker,
1-2 vCPU / 1 GB RAM хватает с запасом (LLM — по внешнему API, локально ничего
тяжёлого не считается).

## 1. Системный пользователь + Docker

```bash
sudo useradd --system --create-home --home-dir /var/lib/papyrus-rex \
    --shell /usr/sbin/nologin prex

curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker prex
```

## 2. Код и образ

```bash
sudo git clone <URL-репозитория> /opt/papyrus-rex
sudo chown -R prex:prex /opt/papyrus-rex
cd /opt/papyrus-rex
sudo -u prex docker build -t papyrus-rex:latest .
```

## 3. Секреты

```bash
sudo install -m 640 -o root -g prex /dev/null /etc/papyrus-rex.env
sudo tee /etc/papyrus-rex.env > /dev/null <<'EOF'
TELEGRAM_BOT_TOKEN=<токен от @BotFather>
LLM_PRIMARY_API_KEY=<ключ локального Qwen>
LLM_PRIMARY_BASE_URL=http://<адрес ПК с Qwen>:30000/v1
LLM_PRIMARY_MODEL=openai/qwen38-nvfp4-long
LLM_PRIMARY_TIMEOUT_SECONDS=300
LLM_PRIMARY_CONNECT_TIMEOUT_SECONDS=5
LLM_PRIMARY_DISABLE_THINKING=true
LLM_FALLBACK_API_KEY=<ключ OpenRouter>
LLM_FALLBACK_BASE_URL=https://openrouter.ai/api/v1
LLM_FALLBACK_MODEL=openai/gpt-5.6-luna
LLM_FALLBACK_TIMEOUT_SECONDS=300
LLM_FALLBACK_CONNECT_TIMEOUT_SECONDS=10
LLM_FALLBACK_DISABLE_THINKING=false
LLM_CALL_BUDGET=300
LLM_CONCURRENCY=1
ARTICLE_TAGGING_ENABLED=true
ARTICLE_TAGGING_BATCH_SIZE=80
EOF
```

Failover применяется ко всем четырём видам вызовов: tagger, judge, summary и chat. При network/API
ошибке основной endpoint не повторяется до полного request timeout: сервис сразу
переходит на fallback. Невалидный JSON сначала один раз исправляется на той же модели,
после чего также используется fallback. Ключи хранятся только в
`/etc/papyrus-rex.env` и не добавляются в Git.

После первого обновления с таблицами тегов существующий корпус размечается отдельно,
без публикации сообщений: `docker run --rm --env-file /etc/papyrus-rex.env
-v /var/lib/papyrus-rex/data:/data papyrus-rex:latest tag-backfill`. Команда
чекпоинтит каждый batch и при повторном запуске продолжает только неразмеченные статьи.

Права `640 root:prex` — `prex` может читать, никто кроме root не может писать.

`DB_PATH` сюда **не добавлять** — в образе уже прописан `/data/prex.db`
(см. Dockerfile), а любой другой путь внутри контейнера, скорее всего,
недоступен для записи непривилегированному пользователю `prex` в контейнере
(проверено вживую: `DB_PATH=prex.db` резолвится в `/app/prex.db`, `/app`
принадлежит root — падает с `unable to open database file`).

## 4. Каталоги данных и конфига

```bash
sudo install -d -o prex -g prex /var/lib/papyrus-rex/data
sudo chown -R prex:prex /opt/papyrus-rex/config
```

`/var/lib/papyrus-rex/data` монтируется в контейнер как `/data` —
здесь живёт `prex.db` между запусками (без этого volume каждый `docker run`
терял бы всю историю и всё зарепостилось бы заново).

Если уже есть накопленная база с другой машины (например, после локальной
разработки) — просто скопировать файл на это место перед первым запуском:

```bash
scp prex.db prex@<неттоп>:/var/lib/papyrus-rex/data/prex.db
sudo chown prex:prex /var/lib/papyrus-rex/data/prex.db
```

Приложение продолжит с того места, где остановилось — вся история дедупа,
вердиктов судьи и уже отправленных постов сохранится, ничего не отправится
повторно.

## 5. Конфиг тем

Отредактировать `/opt/papyrus-rex/config/topics.yaml` (реальные
`telegram_chat_id`, ключевые слова и т.п. — см. README и ARCHITECTURE.md)
и `config/feeds/*.yaml`.

## 6. Бот в Telegram

Бот должен быть добавлен **администратором** в каждый канал, на который постит
тема (`telegram_chat_id`). Без этого `sendMessage` вернёт 403.

## 7. Ручная проверка перед автоматизацией

```bash
sudo -u prex docker run --rm \
    --env-file /etc/papyrus-rex.env \
    -v /var/lib/papyrus-rex/data:/data \
    -v /opt/papyrus-rex/config:/app/config:ro \
    papyrus-rex:latest test-post --topic <id>

sudo -u prex docker run --rm \
    --env-file /etc/papyrus-rex.env \
    -v /var/lib/papyrus-rex/data:/data \
    -v /opt/papyrus-rex/config:/app/config:ro \
    papyrus-rex:latest run-once --dry-run
```

## 8. systemd unit'ы и таймеры

```bash
sudo cp deploy/papyrus-rex.service deploy/papyrus-rex.timer \
        deploy/papyrus-rex-digest.service deploy/papyrus-rex-digest.timer \
        /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papyrus-rex.timer papyrus-rex-digest.timer
```

- `papyrus-rex.timer` — `run-once` каждые 2 часа с 10:00 до 20:00 (с рандомным
  сдвигом до 5 минут). Ночью (22:00-10:00) тихо — не будит постами; всё, что
  вышло за ночь, не теряется — прогон в 10:00 подхватит и опубликует разом.
- `papyrus-rex-digest.timer` — `digest` ежедневно в 10:05, сразу после конца
  тихих часов (только темы с `mode: digest`).
- `Persistent=false` на обоих — пропущенный из-за перезагрузки тик не запускается
  ночью или ранним утром. Следующий дневной сбор подхватит накопившиеся статьи по
  watermark из `source_state`.

## 9. Проверка

```bash
sudo systemctl list-timers | grep papyrus-rex
sudo systemctl start papyrus-rex.service   # прогнать один раз вручную
journalctl -u papyrus-rex.service -n 50 --no-pager
journalctl -u papyrus-rex-digest.service -n 50 --no-pager
```

## 10. Бэкап SQLite

База маленькая — вариант A: снапшот LXC средствами Proxmox/PBS.
Вариант B: `deploy/backup.sh` (sqlite3 `.backup`, безопасно при работающих
таймерах — WAL не блокирует писателя; gzip + ротация старых копий) в cron:

```bash
sudo chmod +x /opt/papyrus-rex/deploy/backup.sh
sudo crontab -u prex -e
```

Добавить строку (бэкап в 03:00, хранить 14 дней; путь — хостовый volume,
не путь внутри контейнера):

```
0 3 * * * DB_PATH=/var/lib/papyrus-rex/data/prex.db BACKUP_DIR=/var/lib/papyrus-rex/backups KEEP_DAYS=14 /opt/papyrus-rex/deploy/backup.sh >> /var/log/papyrus-rex-backup.log 2>&1
```

### Офсайт-копия на Google Drive (rclone)

На случай проблем с самим неттопом, а не только с диском — `backup.sh` умеет
пушить свежий gzip-бэкап на Google Drive, если настроен `rclone`.

```bash
sudo -v; curl https://rclone.org/install.sh | sudo bash
sudo -u prex rclone config
```

`rclone config` — интерактивный мастер, разово: `n` (new remote) → имя,
например `gdrive` → тип `drive` (Google Drive) → оставить client_id/secret
пустыми (общий клиент rclone) → scope `1` (полный доступ) → `root_folder_id`
пустой → **`Use auto config? → No`** (LXC безголовый, браузера на нём нет).
Мастер даст ссылку — открыть её на любом устройстве с браузером (например,
на этом же Windows-компе), залогиниться в Google, разрешить доступ, скопировать
код подтверждения обратно в терминал LXC. После этого `rclone` хранит токен в
`~prex/.config/rclone/rclone.conf` и сам его обновляет — дальше никакого
ручного участия не требуется.

Добавить в ту же cron-строку (имя remote — то, что указали при `rclone config`,
здесь `gdrive`):

```
0 3 * * * DB_PATH=/var/lib/papyrus-rex/data/prex.db BACKUP_DIR=/var/lib/papyrus-rex/backups KEEP_DAYS=14 RCLONE_REMOTE=gdrive /opt/papyrus-rex/deploy/backup.sh >> /var/log/papyrus-rex-backup.log 2>&1
```

Без `RCLONE_REMOTE` шаг офсайт-копии просто тихо пропускается — локальный
бэкап от этого не зависит. Ротация на стороне Google Drive не делается: при
размере бэкапа в единицы-десятки МБ и бесплатной квоте 15 ГБ этого хватит на
годы ежедневных копий; если когда-нибудь станет актуально — добавить `rclone
delete --min-age` отдельным шагом.

## 11. Обновление кода

```bash
cd /opt/papyrus-rex
sudo -u prex git pull
sudo -u prex docker build -t papyrus-rex:latest .
```

Сервис — oneshot, отдельного демона нет. Следующий тик таймера подхватит
новый образ автоматически.

## 12. Опционально: healthchecks.io

Пинг в конце `run-once` (тишина = алерт) — добавить в `/etc/papyrus-rex.env`:

```
HEALTHCHECK_URL=https://hc-ping.com/<uuid>
```

Best-effort: ошибка пинга только логируется, прогон не падает из-за недоступности
healthchecks.io.

## 13. Опционально: fuzzy-дедуп

Дополнительная ветка дедупа (rapidfuzz, схожесть заголовков >92) — если после
недели работы в логах видно пропущенные дубликаты с чуть разным заголовком.
Включается флагом в `/etc/papyrus-rex.env`:

```
DEDUP_FUZZY_ENABLED=true
```

По умолчанию выключено — точных совпадений (arxiv_id/canonical_url/title) обычно
достаточно. Проверено на 856 реальных item'ах из прод-базы: порог >92 дал всего
одно совпадение сверх точных — и оно оказалось ложным (`sqlite-utils 4.0rc2` vs
`sqlite-utils 4.0rc3`, два разных релиз-кандидата с похожим, но не тем же
контентом). Это ожидаемый компромисс fuzzy-подхода: версионные заголовки
("vN" vs "vN+1", "rc2" vs "rc3") рискуют схлопнуться как дубли, хотя это разный
контент. Включать обдуманно, следить за логами первую неделю после включения.

## 14. Вопросы к статьям в Telegram

Для диалогов под постами нужен один общий long-poller на токен бота:

```bash
sudo install -d -o prex -g prex /var/lib/papyrus-rex/discussions
sudo cp deploy/papyrus-rex-discussions.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papyrus-rex-discussions.service
```

Перед проверкой вручную привязать discussion group к каждому каналу и добавить
бота администратором группы. Полная настройка и формат multi-instance YAML — в
[`docs/discussions.md`](../docs/discussions.md).

## 15. Веб-каталог статей

Каталог использует те же изолированные SQLite-БД и instance YAML, что Telegram
discussions:

```bash
sudo cp deploy/papyrus-rex-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papyrus-rex-web.service
```

После запуска интерфейс доступен на `http://<host>:8080`. Подробности, конфигурация
будущих агрегаторов и границы Telegram-интеграции описаны в
[`docs/web.md`](../docs/web.md).
