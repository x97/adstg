#!/usr/bin/env bash
# Back up the adstg runtime: PostgreSQL, SQLite, Telethon sessions,
# configuration and (optionally) generated media.
#
# Install:
#   sudo install -m 0750 deploy/backup.sh /usr/local/sbin/adstg-backup
#   sudo install -m 0644 deploy/systemd/adstg-backup.service /etc/systemd/system/
#   sudo install -m 0644 deploy/systemd/adstg-backup.timer   /etc/systemd/system/
#   sudo systemctl daemon-reload && sudo systemctl enable --now adstg-backup.timer
#
# Environment overrides:
#   APP_DIR=/opt/adstg BACKUP_DIR=/var/backups/adstg RETENTION_DAYS=14
#   INCLUDE_MEDIA=0     skip data/images (default 1)
#   INCLUDE_CLONE=0     skip content/clone (default 1)

set -Eeuo pipefail
umask 077

APP_DIR="${APP_DIR:-/opt/adstg}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/adstg}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
ENV_FILE="${ENV_FILE:-$APP_DIR/.env}"
INCLUDE_MEDIA="${INCLUDE_MEDIA:-1}"
INCLUDE_CLONE="${INCLUDE_CLONE:-1}"
PYTHON="${PYTHON:-$APP_DIR/.venv/bin/python}"

log() { printf '[adstg-backup] %s\n' "$*"; }
die() { printf '[adstg-backup] ERROR: %s\n' "$*" >&2; exit 1; }

env_value() {
    local key="$1" default="${2:-}" value=""
    if [[ -f "$ENV_FILE" ]]; then
        value="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- || true)"
        value="${value%\"}"; value="${value#\"}"
        value="${value%\'}"; value="${value#\'}"
    fi
    printf '%s' "${value:-$default}"
}

command -v pg_dump >/dev/null || die "pg_dump not found (install postgresql-client)"
[[ -d "$APP_DIR" ]] || die "APP_DIR not found: $APP_DIR"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || die "python3 not found"

DATABASE_URL="${DATABASE_URL:-$(env_value DATABASE_URL)}"
[[ -n "$DATABASE_URL" ]] || die "DATABASE_URL is empty"
PG_URL="${DATABASE_URL/postgresql+asyncpg:/postgresql:}"
PG_URL="${PG_URL/postgresql+psycopg:/postgresql:}"

DB_PATH="${CHANNEL_TOOL_DB_PATH:-$(env_value CHANNEL_TOOL_DB_PATH data/channel_tool/channel_tool.db)}"
SESSION_DIR="${CHANNEL_TOOL_SESSION_DIR:-$(env_value CHANNEL_TOOL_SESSION_DIR data/channel_tool)}"
IMAGE_DIR="${IMAGE_STORAGE_DIR:-$(env_value IMAGE_STORAGE_DIR data/images)}"
CLONE_DIR="${CLONE_CONTENT_DIR:-$(env_value CLONE_CONTENT_DIR content/clone)}"

case "$DB_PATH" in /*) ;; *) DB_PATH="$APP_DIR/$DB_PATH" ;; esac
case "$SESSION_DIR" in /*) ;; *) SESSION_DIR="$APP_DIR/$SESSION_DIR" ;; esac
case "$IMAGE_DIR" in /*) ;; *) IMAGE_DIR="$APP_DIR/$IMAGE_DIR" ;; esac
case "$CLONE_DIR" in /*) ;; *) CLONE_DIR="$APP_DIR/$CLONE_DIR" ;; esac

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK="$(mktemp -d "$BACKUP_DIR/.work-$STAMP.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

log "dumping PostgreSQL"
pg_dump --dbname="$PG_URL" --format=custom --no-owner --no-privileges \
    --file="$WORK/postgres.dump"
[[ -s "$WORK/postgres.dump" ]] || die "pg_dump produced an empty file"

if [[ -f "$DB_PATH" ]]; then
    log "snapshotting SQLite"
    mkdir -p "$WORK/channel_tool"
    "$PYTHON" - "$DB_PATH" "$WORK/channel_tool/channel_tool.db" <<'PY'
import sqlite3
import sys

source = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
target = sqlite3.connect(sys.argv[2])
with target:
    source.backup(target)
target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
target.close()
source.close()
PY
else
    log "WARNING: SQLite database not found: $DB_PATH"
fi

if [[ -d "$SESSION_DIR" ]]; then
    log "copying Telethon sessions"
    mkdir -p "$WORK/sessions"
    find "$SESSION_DIR" -maxdepth 1 -type f -name '*.session*' \
        -exec cp -p {} "$WORK/sessions/" \;
fi

if [[ -f "$ENV_FILE" ]]; then
    cp -p "$ENV_FILE" "$WORK/env"
fi

if [[ "$INCLUDE_MEDIA" == "1" && -d "$IMAGE_DIR" ]]; then
    log "archiving generated images"
    tar -C "$(dirname "$IMAGE_DIR")" -czf "$WORK/images.tar.gz" "$(basename "$IMAGE_DIR")"
fi

if [[ "$INCLUDE_CLONE" == "1" && -d "$CLONE_DIR" ]]; then
    log "archiving clone content"
    tar -C "$(dirname "$CLONE_DIR")" -czf "$WORK/clone-content.tar.gz" "$(basename "$CLONE_DIR")"
fi

{
    printf 'created_at=%s\n' "$STAMP"
    printf 'database_url_masked=%s\n' "$(printf '%s' "$PG_URL" | sed -E 's#://[^@/]+@#://***@#')"
    printf 'sqlite=%s\n' "$DB_PATH"
    printf 'sessions=%s\n' "$SESSION_DIR"
    printf 'images_included=%s\n' "$INCLUDE_MEDIA"
    printf 'clone_content_included=%s\n' "$INCLUDE_CLONE"
    printf 'checksums:\n'
    (cd "$WORK" && find . -type f ! -name manifest.txt -print0 \
        | sort -z | xargs -0 sha256sum)
} > "$WORK/manifest.txt"

ARCHIVE="$BACKUP_DIR/adstg-$STAMP.tar.gz"
tar -C "$WORK" -czf "$ARCHIVE" .
chmod 600 "$ARCHIVE"
log "created $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"

find "$BACKUP_DIR" -maxdepth 1 -type d -name '.work-*' -mtime +1 -exec rm -rf {} + 2>/dev/null || true
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'adstg-*.tar.gz' -mtime "+$RETENTION_DAYS" -print -delete \
    | while read -r old; do log "removed old backup $old"; done

log "done"
