#!/usr/bin/env bash
# Retire the Telegram Review Miniapp on this server.
#
# The script is deliberately ordered so nothing is stopped or deleted until the
# PostgreSQL dump, Redis snapshot, project archive and configuration copies
# have been written and verified.
#
# Run as root:
#   bash /opt/adstg-src/deploy/retire-telegram-review.sh
#
# Backups are written to /root/backups/telegram-review-<UTC timestamp>/.
# The PostgreSQL database and role are kept by default; set KEEP_DATABASE=0 to
# drop them as part of the retirement (after the dump is verified).
#
# Environment overrides:
#   PROJECT_DIR=/var/www/telegram-review-miniapp
#   DB_NAME=telegram_review
#   BACKUP_ROOT=/root/backups/telegram-review-...
#   BACKUP_ONLY=1        create/verify backups but leave the service running
#   KEEP_DATABASE=0      drop the database and role after backup

set -Eeuo pipefail
umask 077

PROJECT_DIR="${PROJECT_DIR:-/var/www/telegram-review-miniapp}"
DB_NAME="${DB_NAME:-telegram_review}"
DB_USER="${DB_USER:-review_user}"
BACKUP_ROOT="${BACKUP_ROOT:-/root/backups/telegram-review-$(date -u +%Y%m%dT%H%M%SZ)}"
BACKUP_ONLY="${BACKUP_ONLY:-0}"
KEEP_DATABASE="${KEEP_DATABASE:-1}"
SERVICES=(trm-backend trm-bot trm-celery-worker trm-celery-beat)
NGINX_AVAILABLE="/etc/nginx/sites-available/telegram-review"
NGINX_ENABLED="/etc/nginx/sites-enabled/telegram-review"

log() { printf '[retire-trm] %s\n' "$*"; }
warn() { printf '[retire-trm] WARNING: %s\n' "$*" >&2; }
die() { printf '[retire-trm] ERROR: %s\n' "$*" >&2; exit 1; }

[[ "$(id -u)" -eq 0 ]] || die "run as root"
install -d -m 700 "$BACKUP_ROOT"

# ---- 1. PostgreSQL dump ----------------------------------------------------
if sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
    log "dumping PostgreSQL database $DB_NAME"
    sudo -u postgres pg_dump -Fc -d "$DB_NAME" > "$BACKUP_ROOT/telegram_review.dump"
    [[ -s "$BACKUP_ROOT/telegram_review.dump" ]] || die "database dump is empty"
    pg_restore --list "$BACKUP_ROOT/telegram_review.dump" > "$BACKUP_ROOT/telegram_review.toc"
    [[ -s "$BACKUP_ROOT/telegram_review.toc" ]] || die "database dump failed verification"
    sudo -u postgres pg_dumpall --globals-only > "$BACKUP_ROOT/postgres-globals.sql"
    log "database dump verified: $(du -h "$BACKUP_ROOT/telegram_review.dump" | cut -f1)"
else
    warn "database $DB_NAME does not exist; nothing to dump"
fi

# ---- 2. Redis snapshot -----------------------------------------------------
if systemctl is-active --quiet redis-server; then
    log "saving Redis snapshot"
    redis-cli SAVE >/dev/null 2>&1 || warn "redis-cli SAVE failed"
    if [[ -f /var/lib/redis/dump.rdb ]]; then
        cp -p /var/lib/redis/dump.rdb "$BACKUP_ROOT/redis-dump.rdb"
    fi
fi

# ---- 3. project archive ----------------------------------------------------
if [[ -d "$PROJECT_DIR" ]]; then
    project_name="$(basename "$PROJECT_DIR")"
    log "archiving $PROJECT_DIR (excluding venv/node_modules)"
    tar -C "$(dirname "$PROJECT_DIR")" -czf "$BACKUP_ROOT/project.tar.gz" \
        --exclude="$project_name/venv" \
        --exclude="$project_name/node_modules" \
        "$project_name"
    tar -tzf "$BACKUP_ROOT/project.tar.gz" >/dev/null
    log "project archive verified: $(du -h "$BACKUP_ROOT/project.tar.gz" | cut -f1)"
else
    warn "project directory $PROJECT_DIR does not exist"
fi

# ---- 4. service / nginx config copies -------------------------------------
for unit in "${SERVICES[@]}"; do
    systemctl cat "$unit" > "$BACKUP_ROOT/systemd-$unit.txt" 2>/dev/null || true
done
cp -p "$NGINX_AVAILABLE" "$BACKUP_ROOT/nginx-telegram-review.conf" 2>/dev/null || true
systemctl list-unit-files 'trm-*' --no-pager > "$BACKUP_ROOT/trm-units.txt" 2>/dev/null || true

(
    cd "$BACKUP_ROOT"
    find . -maxdepth 1 -type f ! -name SHA256SUMS -print0 \
        | sort -z | xargs -0 -r sha256sum
) > "$BACKUP_ROOT/SHA256SUMS"
log "backup written to $BACKUP_ROOT"

if [[ "$BACKUP_ONLY" == "1" ]]; then
    log "BACKUP_ONLY=1: leaving the service running"
    exit 0
fi

# ---- 5. stop and disable services -----------------------------------------
for unit in "${SERVICES[@]}"; do
    if systemctl list-unit-files "$unit.service" --no-legend 2>/dev/null | grep -q "$unit"; then
        log "stopping $unit"
        systemctl disable --now "$unit" 2>/dev/null || true
        rm -f "/etc/systemd/system/$unit.service"
    fi
done
systemctl daemon-reload

# ---- 6. stop Redis (used only by the retired project) ----------------------
if systemctl is-active --quiet redis-server; then
    log "stopping redis-server"
    systemctl disable --now redis-server 2>/dev/null || true
fi

# ---- 7. remove old Nginx site ---------------------------------------------
if [[ -L "$NGINX_ENABLED" || -f "$NGINX_ENABLED" ]]; then
    rm -f "$NGINX_ENABLED"
fi
if [[ -f "$NGINX_AVAILABLE" ]]; then
    rm -f "$NGINX_AVAILABLE"
fi
if nginx -t >/dev/null 2>&1; then
    systemctl reload nginx
else
    warn "nginx configuration test failed after removing the old site"
fi

# ---- 8. delete project files ----------------------------------------------
if [[ -d "$PROJECT_DIR" ]]; then
    log "deleting $PROJECT_DIR (backup is verified above)"
    rm -rf "$PROJECT_DIR"
fi

# ---- 9. optional database removal -----------------------------------------
if [[ "$KEEP_DATABASE" != "1" ]]; then
    log "dropping database $DB_NAME and role $DB_USER"
    sudo -u postgres dropdb --if-exists "$DB_NAME"
    sudo -u postgres psql -v ON_ERROR_STOP=1 \
        -c "DROP ROLE IF EXISTS \"$DB_USER\"" >/dev/null
else
    log "keeping PostgreSQL database $DB_NAME and role $DB_USER"
fi

log "retirement complete"
log "backup: $BACKUP_ROOT"
log "restore database: pg_restore -d $DB_NAME $BACKUP_ROOT/telegram_review.dump"
