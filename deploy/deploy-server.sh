#!/usr/bin/env bash
# Idempotent server-side deployment for adstg on Ubuntu 24.04.
#
# Run as root from a checkout of this repository:
#   git clone --depth=1 https://github.com/x97/adstg.git /opt/adstg-src
#   bash /opt/adstg-src/deploy/deploy-server.sh
#
# Options (environment variables):
#   APP_DIR=/opt/adstg          runtime directory (kept across deploys)
#   SOURCE_DIR=/opt/adstg-src   git checkout used as the deployment source
#   DOMAIN=adstg.org           certificate lineage / apex redirect name
#   ALT_DOMAIN=www.adstg.org   public login host (always included)
#   APEX_ENABLED=1             obtain a certificate for DOMAIN and 301 it to ALT_DOMAIN
#   PASSWORD_LOGIN_ALWAYS=true keep /passwd_login usable when Telegram is on
#   PORT=8090
#   DB_NAME=adstg DB_USER=adstg
#   CERT_EMAIL=                 optional Let's Encrypt account email
#   SKIP_NGINX=1                skip Nginx/TLS setup
#   REQUIRE_TLS=1               fail when DNS is not ready for a certificate

set -Eeuo pipefail
umask 077

APP_DIR="${APP_DIR:-/opt/adstg}"
SOURCE_DIR="${SOURCE_DIR:-/opt/adstg-src}"
APP_USER="${APP_USER:-adstg}"
DOMAIN="${DOMAIN:-adstg.org}"
ALT_DOMAIN="${ALT_DOMAIN:-www.$DOMAIN}"
PORT="${PORT:-8090}"
DB_NAME="${DB_NAME:-adstg}"
DB_USER="${DB_USER:-adstg}"
REPO_URL="${REPO_URL:-https://github.com/x97/adstg.git}"
DEPLOY_REVISION="${DEPLOY_REVISION:-main}"
CERT_EMAIL="${CERT_EMAIL:-}"
SKIP_NGINX="${SKIP_NGINX:-0}"
REQUIRE_TLS="${REQUIRE_TLS:-0}"
APEX_ENABLED="${APEX_ENABLED:-1}"
PASSWORD_LOGIN_ALWAYS="${PASSWORD_LOGIN_ALWAYS:-true}"
ENV_FILE="$APP_DIR/.env"
CREDENTIALS_FILE="/root/adstg-credentials.txt"
NGINX_SITE="/etc/nginx/sites-available/adstg"
CERT_DIR="/etc/letsencrypt/live/$DOMAIN"

log() { printf '[adstg-deploy] %s\n' "$*"; }
warn() { printf '[adstg-deploy] WARNING: %s\n' "$*" >&2; }
die() { printf '[adstg-deploy] ERROR: %s\n' "$*" >&2; exit 1; }

[[ "$(id -u)" -eq 0 ]] || die "run as root"
[[ "$DB_NAME" =~ ^[a-z_][a-z0-9_]*$ ]] || die "invalid DB_NAME"
[[ "$DB_USER" =~ ^[a-z_][a-z0-9_]*$ ]] || die "invalid DB_USER"

# ---- 1. packages -----------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
missing=()
for cmd in git rsync nginx certbot python3.12 pg_dump curl; do
    command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
done
if ((${#missing[@]})); then
    log "installing base packages (missing: ${missing[*]})"
    apt-get update -qq
    apt-get install -y --no-install-recommends \
        ca-certificates git rsync nginx certbot python3-certbot-nginx \
        python3.12 python3.12-venv python3-pip postgresql-client curl
fi
systemctl is-active --quiet postgresql || die "PostgreSQL is not running"
systemctl is-active --quiet nginx || systemctl start nginx

# ---- 2. service user -------------------------------------------------------
if ! id -u "$APP_USER" >/dev/null 2>&1; then
    log "creating system user $APP_USER"
    useradd --system --home-dir "$APP_DIR" --create-home \
        --shell /usr/sbin/nologin "$APP_USER"
fi

# ---- 3. source checkout ----------------------------------------------------
# Update the checkout first, then re-exec so the rest of this run comes from
# the freshly pulled script. Without this, git replacing the running file can
# mix an old and a new version of the deploy logic.
if [[ "${ADSTG_DEPLOY_REEXEC:-0}" != "1" ]]; then
    if [[ -d "$SOURCE_DIR/.git" ]]; then
        log "updating source checkout $SOURCE_DIR"
        git -C "$SOURCE_DIR" fetch --depth=1 origin "$DEPLOY_REVISION"
        git -C "$SOURCE_DIR" reset --hard FETCH_HEAD
    else
        log "cloning $REPO_URL to $SOURCE_DIR"
        rm -rf "$SOURCE_DIR"
        git clone --depth=1 --branch "$DEPLOY_REVISION" "$REPO_URL" "$SOURCE_DIR"
    fi
    [[ -f "$SOURCE_DIR/pyproject.toml" ]] || die "source checkout is incomplete"
    [[ -f "$SOURCE_DIR/docs/schema.sql" ]] || die "docs/schema.sql is missing"
    export ADSTG_DEPLOY_REEXEC=1
    exec bash "$SOURCE_DIR/deploy/deploy-server.sh" "$@"
fi
[[ -f "$SOURCE_DIR/pyproject.toml" ]] || die "source checkout is incomplete"
[[ -f "$SOURCE_DIR/docs/schema.sql" ]] || die "docs/schema.sql is missing"

# ---- 4. sync runtime -------------------------------------------------------
log "syncing code to $APP_DIR"
mkdir -p "$APP_DIR"
rsync -a --delete \
    --exclude='.env' \
    --exclude='.venv' \
    --exclude='.git' \
    --exclude='data' \
    --exclude='content/v2' \
    --exclude='__pycache__' \
    --exclude='*.py[cod]' \
    "$SOURCE_DIR/" "$APP_DIR/"
mkdir -p "$APP_DIR/data/channel_tool" "$APP_DIR/data/images" "$APP_DIR/content"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 700 "$APP_DIR/data"

# ---- 5. environment --------------------------------------------------------
if [[ ! -f "$ENV_FILE" ]]; then
    log "generating $ENV_FILE"
    DB_PASSWORD="$(openssl rand -hex 24)"
    WEB_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
    TOKEN_KEY="$(openssl rand -hex 32)"
    CLONE_KEY="$(openssl rand -hex 32)"
    cat > "$ENV_FILE" <<EOF
APP_ENV=production
LOG_LEVEL=INFO
DATABASE_URL=postgresql+asyncpg://$DB_USER:$DB_PASSWORD@127.0.0.1:5432/$DB_NAME

CHANNEL_TOOL_HOST=127.0.0.1
CHANNEL_TOOL_PORT=$PORT
CHANNEL_TOOL_PASSWORD=$WEB_PASSWORD
CHANNEL_TOOL_PUBLIC_URL=https://$DOMAIN
CHANNEL_TOOL_PASSWORD_LOGIN_ALWAYS=$PASSWORD_LOGIN_ALWAYS
CHANNEL_TOOL_SESSION_DIR=$APP_DIR/data/channel_tool
CHANNEL_TOOL_DB_PATH=$APP_DIR/data/channel_tool/channel_tool.db
CHANNEL_TOOL_AUTH_TTL_HOURS=168
CHANNEL_TOOL_SYNC_CONCURRENCY=3
CHANNEL_TOOL_AUTO_CONNECT=true

CLONE_TOKEN_KEY=$CLONE_KEY
TOKEN_ENCRYPTION_KEY=$TOKEN_KEY
CLONE_CONTENT_DIR=$APP_DIR/content/clone
IMAGE_STORAGE_DIR=$APP_DIR/data/images
MAX_CLONES_GLOBAL=20
MAX_CLONES_PER_USER=20

ADMIN_ENABLE_SCHEDULER=true
SCHEDULER_INTERVAL_SECONDS=15
DEFAULT_TIMEZONE=Asia/Shanghai

TELEGRAM_PROXY=
TELEGRAM_ADS_PROXY=
ZHIPU_API_PROXY=
SEEDREAM_API_PROXY=
EOF
    chown "$APP_USER:$APP_USER" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    cat > "$CREDENTIALS_FILE" <<EOF
adstg deployment
URL=https://$DOMAIN
WEB_PASSWORD=$WEB_PASSWORD
ENV_FILE=$ENV_FILE

The password login is disabled automatically after Telegram login is
configured in the web UI. Keep this file private.
EOF
    chown root:root "$CREDENTIALS_FILE"
    chmod 600 "$CREDENTIALS_FILE"
    log "initial web password written to $CREDENTIALS_FILE"
else
    log "keeping existing $ENV_FILE"
    chown "$APP_USER:$APP_USER" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
DATABASE_URL="${DATABASE_URL:?DATABASE_URL missing from .env}"
DB_PASSWORD="$(python3 - "$DATABASE_URL" <<'PY'
import sys
from urllib.parse import unquote, urlsplit

url = urlsplit(sys.argv[1])
print(unquote(url.password or ""))
PY
)"
[[ -n "$DB_PASSWORD" ]] || die "could not parse database password from .env"
[[ "$DB_PASSWORD" =~ ^[A-Za-z0-9._~-]+$ ]] || die "database password contains unsupported characters"
DB_NAME_FROM_URL="$(python3 - "$DATABASE_URL" <<'PY'
import sys
from urllib.parse import urlsplit
print(urlsplit(sys.argv[1]).path.lstrip("/") or "")
PY
)"
[[ "$DB_NAME_FROM_URL" == "$DB_NAME" ]] || die "DATABASE_URL points to '$DB_NAME_FROM_URL', expected '$DB_NAME'"

# ---- 6. database -----------------------------------------------------------
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1; then
    log "creating database role $DB_USER"
    sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
CREATE ROLE "$DB_USER" LOGIN PASSWORD '$DB_PASSWORD';
SQL
else
    sudo -u postgres psql -v ON_ERROR_STOP=1 >/dev/null <<SQL
ALTER ROLE "$DB_USER" WITH LOGIN PASSWORD '$DB_PASSWORD';
SQL
fi
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
    log "creating database $DB_NAME"
    sudo -u postgres createdb -O "$DB_USER" "$DB_NAME"
fi

# ---- 7. virtualenv + schema ------------------------------------------------
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    log "creating virtualenv"
    runuser -u "$APP_USER" -- python3.12 -m venv "$APP_DIR/.venv"
fi
log "installing Python dependencies"
runuser -u "$APP_USER" -- "$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
runuser -u "$APP_USER" -- "$APP_DIR/.venv/bin/pip" install --quiet "$APP_DIR"

# Playwright drives my.telegram.org for automatic API app registration.
if [[ -x "$APP_DIR/.venv/bin/playwright" ]]; then
    if [[ ! -d "$APP_DIR/data/playwright" ]] \
        || [[ -z "$(ls -A "$APP_DIR/data/playwright" 2>/dev/null)" ]]; then
        log "installing Playwright Chromium"
        "$APP_DIR/.venv/bin/playwright" install-deps chromium
        runuser -u "$APP_USER" -- env \
            PLAYWRIGHT_BROWSERS_PATH="$APP_DIR/data/playwright" \
            "$APP_DIR/.venv/bin/playwright" install chromium
        chown -R "$APP_USER:$APP_USER" "$APP_DIR/data/playwright"
    fi
fi

schema_present="$(
    PGPASSWORD="$DB_PASSWORD" psql -h 127.0.0.1 -U "$DB_USER" -d "$DB_NAME" \
        -tAc "SELECT to_regclass('public.users')" || true
)"
if [[ -z "$schema_present" ]]; then
    log "loading initial schema"
    PGPASSWORD="$DB_PASSWORD" psql -h 127.0.0.1 -U "$DB_USER" -d "$DB_NAME" \
        -v ON_ERROR_STOP=1 -f "$APP_DIR/docs/schema.sql" >/dev/null
fi
log "applying migrations"
runuser -u "$APP_USER" -- bash -c "cd '$APP_DIR' && .venv/bin/python scripts/apply_migrations.py"

# ---- 8. systemd ------------------------------------------------------------
log "installing systemd service"
sed \
    -e "s#/opt/adstg#$APP_DIR#g" \
    -e "s#^User=adstg#User=$APP_USER#" \
    -e "s#^Group=adstg#Group=$APP_USER#" \
    "$APP_DIR/deploy/systemd/adstg.service" > /etc/systemd/system/adstg.service
chmod 644 /etc/systemd/system/adstg.service
systemctl daemon-reload
systemctl enable adstg >/dev/null
systemctl restart adstg

log "waiting for the application to become ready"
ready=0
for _ in $(seq 1 60); do
    if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
if [[ "$ready" != "1" ]]; then
    journalctl -u adstg -n 60 --no-pager >&2 || true
    die "adstg did not become ready on port $PORT"
fi
log "application is ready on 127.0.0.1:$PORT"

# ---- 9. nginx + TLS --------------------------------------------------------
render_nginx() {
    local tls="$1"
    local app_names="$ALT_DOMAIN"
    if [[ "$APEX_ENABLED" != "1" ]]; then
        app_names="$ALT_DOMAIN $DOMAIN"
    fi
    if [[ "$tls" == "1" ]]; then
        cat > "$NGINX_SITE" <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name $app_names;
    return 301 https://\$host\$request_uri;
}
EOF
        if [[ "$APEX_ENABLED" == "1" ]]; then
            cat >> "$NGINX_SITE" <<EOF

server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    return 301 https://$ALT_DOMAIN\$request_uri;
}
EOF
        fi
        cat >> "$NGINX_SITE" <<EOF

server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    server_name $app_names;

    ssl_certificate     $CERT_DIR/fullchain.pem;
    ssl_certificate_key $CERT_DIR/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "no-referrer" always;

    client_max_body_size 20m;

    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
EOF
        if [[ "$APEX_ENABLED" == "1" ]]; then
            cat >> "$NGINX_SITE" <<EOF

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name $DOMAIN;

    ssl_certificate     $CERT_DIR/fullchain.pem;
    ssl_certificate_key $CERT_DIR/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

    return 301 https://$ALT_DOMAIN\$request_uri;
}
EOF
        fi
    else
        cat > "$NGINX_SITE" <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name $app_names;

    client_max_body_size 20m;

    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
EOF
        if [[ "$APEX_ENABLED" == "1" ]]; then
            cat >> "$NGINX_SITE" <<EOF

server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    return 301 \$scheme://$ALT_DOMAIN\$request_uri;
}
EOF
        fi
    fi
    chmod 644 "$NGINX_SITE"
}

if [[ "$SKIP_NGINX" != "1" ]]; then
    log "configuring Nginx for $DOMAIN"
    if [[ -f "$CERT_DIR/fullchain.pem" ]]; then
        render_nginx 1
    else
        render_nginx 0
    fi
    ln -sfn "$NGINX_SITE" /etc/nginx/sites-enabled/adstg
    nginx -t
    systemctl reload nginx

    server_ip="$(curl -4 -fsS --max-time 10 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')"
    cert_has_domain() {
        [[ -f "$CERT_DIR/cert.pem" ]] || return 1
        openssl x509 -in "$CERT_DIR/cert.pem" -noout -text 2>/dev/null \
            | grep -q "DNS:$1"
    }
    resolves_here() {
        [[ "$(getent ahostsv4 "$1" | awk 'NR==1{print $1}')" == "$server_ip" ]]
    }

    eligible=()
    missing=()
    candidates=("$ALT_DOMAIN")
    if [[ "$APEX_ENABLED" == "1" ]]; then
        candidates=("$DOMAIN" "$ALT_DOMAIN")
    fi
    for name in "${candidates[@]}"; do
        [[ -n "$name" ]] || continue
        if resolves_here "$name"; then
            eligible+=("$name")
            cert_has_domain "$name" || missing+=("$name")
        fi
    done

    if ((${#missing[@]})); then
        if ((${#eligible[@]})); then
            log "requesting Let's Encrypt certificate for: ${eligible[*]}"
            certbot_args=(certonly --nginx --cert-name "$DOMAIN" --expand \
                --non-interactive --agree-tos --keep-until-expiring)
            for name in "${eligible[@]}"; do
                certbot_args+=(-d "$name")
            done
            if [[ -n "$CERT_EMAIL" ]]; then
                certbot_args+=(--email "$CERT_EMAIL")
            else
                certbot_args+=(--register-unsafely-without-email)
            fi
            if certbot "${certbot_args[@]}"; then
                render_nginx 1
                nginx -t
                systemctl reload nginx
                log "HTTPS enabled for: ${eligible[*]}"
            else
                warn "certbot failed; the site remains on HTTP"
            fi
        else
            msg="DNS for ${candidates[*]} does not point to $server_ip"
            warn "$msg"
            warn "add an A record for the login domain, then rerun this script"
            if [[ "$REQUIRE_TLS" == "1" ]]; then
                die "$msg"
            fi
        fi
    elif [[ -f "$CERT_DIR/fullchain.pem" ]]; then
        render_nginx 1
        nginx -t
        systemctl reload nginx
    fi

    if [[ "$APEX_ENABLED" == "1" && -f "$CERT_DIR/fullchain.pem" ]] \
        && ! cert_has_domain "$DOMAIN"; then
        log "apex certificate pending DNS; installing the automatic cert watcher"
        install -m 0755 "$APP_DIR/deploy/ensure-cert.sh" /usr/local/sbin/adstg-ensure-cert
        install -m 0644 "$APP_DIR/deploy/systemd/adstg-cert-watch.service" /etc/systemd/system/
        install -m 0644 "$APP_DIR/deploy/systemd/adstg-cert-watch.timer" /etc/systemd/system/
        systemctl daemon-reload
        systemctl enable --now adstg-cert-watch.timer >/dev/null
    fi
fi

# ---- 10. summary -----------------------------------------------------------
log "deployment complete"
log "app:       http://127.0.0.1:$PORT"
log "domain:    https://$ALT_DOMAIN"
log "health:    $(curl -fsS "http://127.0.0.1:$PORT/readyz")"
if [[ -f "$CERT_DIR/fullchain.pem" ]]; then
    if openssl x509 -in "$CERT_DIR/cert.pem" -noout -text 2>/dev/null | grep -q "DNS:$ALT_DOMAIN"; then
        log "TLS:       enabled for https://$ALT_DOMAIN"
    else
        log "TLS:       enabled (certificate lineage $DOMAIN)"
    fi
else
    log "TLS:       pending DNS/certificate (HTTP is active)"
fi
log "password:  $CREDENTIALS_FILE"
