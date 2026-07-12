#!/usr/bin/env bash
# Бэкап SQLite базы Papyrus Rex (§10, M5).
# sqlite3 .backup безопасен при работающем сервисе (WAL-режим, не блокирует
# писателя) — останавливать таймеры перед бэкапом не нужно.
set -euo pipefail

DB_PATH="${DB_PATH:-/var/lib/papyrus-rex/prex.db}"
BACKUP_DIR="${BACKUP_DIR:-/var/lib/papyrus-rex/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"

mkdir -p "$BACKUP_DIR"

timestamp=$(date +%Y%m%d-%H%M%S)
backup_file="$BACKUP_DIR/prex-$timestamp.db"

sqlite3 "$DB_PATH" ".backup '$backup_file'"
gzip "$backup_file"

# ротация: убрать бэкапы старше KEEP_DAYS дней
find "$BACKUP_DIR" -name 'prex-*.db.gz' -mtime "+$KEEP_DAYS" -delete

echo "Backup written to ${backup_file}.gz"

# Опционально: офсайт-копия на Google Drive через rclone — на случай проблем
# с самим неттопом (не только с диском). Настраивается один раз: `rclone
# config` (интерактивный OAuth в браузере), remote должен называться так же,
# как $RCLONE_REMOTE. Если rclone не настроен — просто тихо пропускаем шаг,
# локальный бэкап уже сделан выше и от этого не зависит.
RCLONE_REMOTE="${RCLONE_REMOTE:-}"
RCLONE_DEST_PATH="${RCLONE_DEST_PATH:-papyrus-rex-backups}"

if [[ -n "$RCLONE_REMOTE" ]] && command -v rclone >/dev/null 2>&1; then
    rclone copy "${backup_file}.gz" "${RCLONE_REMOTE}:${RCLONE_DEST_PATH}/" --quiet
    echo "Offsite copy pushed to ${RCLONE_REMOTE}:${RCLONE_DEST_PATH}/"
fi
