# Deployment

This is the production checklist for a single-server adstg deployment.
The app is a single FastAPI process with Telethon sessions and an in-process
scheduler. Run exactly one instance; never use `--workers`.

## 0. Automated deployment

On a fresh Ubuntu 24.04 server:

```bash
git clone --depth=1 https://github.com/x97/adstg.git /opt/adstg-src
sudo bash /opt/adstg-src/deploy/deploy-server.sh
```

The script is idempotent and creates/updates:

- the `adstg` system user and `/opt/adstg` runtime directory;
- the `adstg` PostgreSQL role and database, the initial schema and migrations;
- a Python virtualenv with the application installed, including Chromium for
  Playwright (downloaded under `/opt/adstg/data/playwright`);
- `/etc/systemd/system/adstg.service`;
- an Nginx reverse proxy for `adstg.org`;
- a Let's Encrypt certificate when the domain's A record already points at
  the server.

The initial web password is written to `/root/adstg-credentials.txt` (mode
`0600`). The default page at `/` uses Telegram authorization; the password
form is available only at `/tgadmin/passwd_login` (controlled by
`CHANNEL_TOOL_PASSWORD_LOGIN_ALWAYS`, default `true` in the generated env).
To update later, rerun the same command after pulling:

```bash
sudo git -C /opt/adstg-src pull --ff-only
sudo bash /opt/adstg-src/deploy/deploy-server.sh
```

The default public host is `www.adstg.org`. Create this DNS record:

```text
www.adstg.org.  A  104.160.39.154
```

A wildcard `*.adstg.org` covers `www.adstg.org` but not the apex
`adstg.org`. To redirect the apex to www, add an A record for `adstg.org`
pointing at the server. `APEX_ENABLED=1` (the default) makes the deploy
script request a certificate for the apex and configure Nginx to 301
`adstg.org` to `www.adstg.org`; if the apex record is not live yet, the
script installs a timer that expands the certificate once DNS resolves.
Set `APEX_ENABLED=0` to proxy both names instead.

The deploy script requests a certificate for every enabled name that resolves
to the server. Normal renewal is handled by the distribution's
`certbot.timer`; `certbot renew --dry-run` verifies it.

Pass `CERT_EMAIL=you@example.com` to register the Let's Encrypt account with an
email.

To decommission the previous Telegram Review Miniapp on this server:

```bash
sudo BACKUP_ONLY=1 bash /opt/adstg-src/deploy/retire-telegram-review.sh
sudo bash /opt/adstg-src/deploy/retire-telegram-review.sh
```

It dumps PostgreSQL, snapshots Redis, archives the project and systemd/Nginx
configuration under `/root/backups/telegram-review-<timestamp>/`, verifies the
dump, then stops/disables the old services and deletes the project directory.
The old PostgreSQL database and role are kept by default; set
`KEEP_DATABASE=0` to drop them after the verified backup.

## 1. Server requirements

| Resource | Minimum | Recommended |
| --- | --- | --- |
| CPU | 2 vCPU | 3+ vCPU |
| RAM | 2 GB | 4 GB |
| Disk | 40 GB SSD | 80 GB SSD |
| OS | Debian 12 / Ubuntu 22.04+ | same |
| Software | Python 3.12, PostgreSQL 16, Caddy or Nginx | same |

2 GB works for a few Telegram accounts and modest cloning, but image generation,
clone runtimes and PostgreSQL leave little headroom. If the VPS supports it,
add a 2–4 GB swap file.

Open only `80/443` in the firewall. Keep `8090` bound to `127.0.0.1`.

## 2. First-time setup

```bash
sudo apt update
sudo apt install -y python3.12 python3.12-venv postgresql postgresql-client caddy git
sudo useradd --system --create-home --shell /usr/sbin/nologin adstg
sudo mkdir -p /opt/adstg
sudo chown adstg:adstg /opt/adstg
sudo -u adstg git clone <repo-url> /opt/adstg
```

Create the database:

```bash
sudo -u postgres psql <<'SQL'
CREATE USER autotg WITH PASSWORD 'replace-with-a-long-password';
CREATE DATABASE autotg OWNER autotg;
SQL
```

Install the app:

```bash
cd /opt/adstg
sudo -u adstg python3.12 -m venv .venv
sudo -u adstg .venv/bin/pip install --upgrade pip
sudo -u adstg .venv/bin/pip install .
sudo -u adstg cp .env.example .env
sudo -u adstg chmod 600 .env
```

Edit `.env` and set at least:

```env
APP_ENV=production
LOG_LEVEL=INFO
DATABASE_URL=postgresql+asyncpg://autotg:PASSWORD@127.0.0.1:5432/autotg
CHANNEL_TOOL_PASSWORD=<at-least-16-random-characters>
CHANNEL_TOOL_HOST=127.0.0.1
CHANNEL_TOOL_PORT=8090
CHANNEL_TOOL_PUBLIC_URL=https://adstg.example.com
# Optional: keep password login even after Telegram login is active.
CHANNEL_TOOL_PASSWORD_LOGIN_ALWAYS=false
CLONE_TOKEN_KEY=<long-random-secret; never change after clones exist>
TOKEN_ENCRYPTION_KEY=<long-random-secret; encrypts SQLite credentials>
ADMIN_ENABLE_SCHEDULER=true
```

Generate secrets without shell history surprises:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Apply the schema:

```bash
cd /opt/adstg
sudo -u adstg .venv/bin/python scripts/apply_migrations.py
```

Start the service:

```bash
sudo install -m 0644 deploy/systemd/adstg.service /etc/systemd/system/adstg.service
sudo systemctl daemon-reload
sudo systemctl enable --now adstg
journalctl -u adstg -f
curl -fsS http://127.0.0.1:8090/healthz
curl -fsS http://127.0.0.1:8090/readyz
```

`/readyz` returns `503` until SQLite, the data directory and PostgreSQL are
all reachable. With `APP_ENV=production`, startup refuses to proceed unless
`CHANNEL_TOOL_PASSWORD` is at least 12 characters and
`TOKEN_ENCRYPTION_KEY`/`CLONE_TOKEN_KEY` is at least 16 characters and not a
sample placeholder.

## 3. HTTPS reverse proxy

Use Caddy for automatic certificates:

```bash
sudo cp deploy/caddy/Caddyfile /etc/caddy/Caddyfile
sudo sed -i 's/adstg.example.com/your-domain.example/' /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Nginx users can adapt `deploy/nginx/adstg.conf` and obtain a certificate with
`certbot --nginx -d your-domain.example`.

Keep the app on `127.0.0.1:8090`. The proxy terminates TLS and forwards
`X-Forwarded-Proto`. The systemd service enables
`CHANNEL_TOOL_REQUIRE_SECURE_TRANSPORT`, which requires a credential encryption
key and rejects plain HTTP for application routes. Keep the existing
`TOKEN_ENCRYPTION_KEY` stable across deployments. Session cookies use the
scheme reported by the trusted proxy. Use the supplied Nginx log formats to
keep Telegram login query parameters out of access logs.
Administrators must sign in through Telegram to use production balance,
refund, transfer and reconciliation controls.

### CDN origin (Bunny)

A pull CDN can sit in front of Nginx. Enable the dedicated HTTPS origin
listener once; it lives in its own file so `deploy-server.sh` never overwrites
it:

```bash
sudo cp deploy/nginx/adstg-cdn-origin.conf /etc/nginx/sites-available/adstg-cdn
sudo ln -sfn /etc/nginx/sites-available/adstg-cdn /etc/nginx/sites-enabled/adstg-cdn
sudo nginx -t && sudo systemctl reload nginx
```

Open TCP 8443 in any upstream firewall; the deployment host has no local ufw
rules by default. In the Bunny pull zone:

- **Origin URL**: `https://104.160.39.154:8443`. Use the IP when the public
  hostname also points at Bunny, otherwise the origin lookup loops back to the
  CDN edge. A separate origin hostname (`origin.example.com` → origin IP) works
  too.
- **Origin Host Header**: `www.adstg.org`. Required for an IP origin: Bunny
  otherwise sends the visitor hostname as SNI, and the origin certificate only
  covers `adstg.org`/`www.adstg.org`.
- **Verify Origin SSL**: on.

Responses default to `Cache-Control: no-store`; only a few image routes opt
into caching, so API, portal and login responses are not cached by the CDN.
If the public hostname changes, also update `CHANNEL_TOOL_PUBLIC_URL`, the
BotFather `/setdomain` value and the Mini App URL, or Telegram logins will
return to the old domain.

## 4. Telegram OAuth login

The optional “Login with Telegram” button needs a BotFather bot whose token is
managed in adstg:

1. Create or import a bot under **机器人** (BotFather).
2. In BotFather run `/setdomain`, choose that bot and enter the bare domain,
   e.g. `adstg.example.com` (no scheme, no path).
3. Set `CHANNEL_TOOL_PUBLIC_URL=https://adstg.example.com` in `.env` and
   restart adstg.
4. Find your numeric Telegram user ID (for example via `@userinfobot`).
5. Open the **授权登录** sidebar entry, paste the BotFather token, enter the
   allowed user IDs (comma or space separated) and save. The token is verified
   with `getMe` before it is stored.
6. Log out and confirm the Telegram button authorizes and returns to the app.
   The default login page is Telegram authorization; the password form lives
   at `https://<domain>/tgadmin/passwd_login` and is not linked from the main page.

The bot token is encrypted in SQLite and never sent to Telegram’s OAuth page.
As soon as both a token and allowed user IDs are configured, password login is
disabled automatically and the login page shows only Telegram authorization.
Everyone not on the allowlist is rejected. To recover from a Telegram outage,
set `CHANNEL_TOOL_PASSWORD_LOGIN_ALWAYS=true` and restart, or clear the token
from the 授权登录 page while still logged in. The OAuth redirect carries its
signed payload in the URL fragment; `telegram-callback.js` decodes it and posts
it to the app for HMAC verification.

## 5. Backups

`deploy/backup.sh` snapshots PostgreSQL (`pg_dump`), SQLite (online backup),
Telethon sessions, `.env`, generated images and clone content, then applies
retention. Install the daily timer:

```bash
sudo install -m 0750 deploy/backup.sh /usr/local/sbin/adstg-backup
sudo install -m 0644 deploy/systemd/adstg-backup.service /etc/systemd/system/
sudo install -m 0644 deploy/systemd/adstg-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now adstg-backup.timer
sudo /usr/local/sbin/adstg-backup   # test once
```

Defaults: `/opt/adstg`, `/var/backups/adstg`, 14-day retention. Override with
`APP_DIR`, `BACKUP_DIR`, `RETENTION_DAYS`, `INCLUDE_MEDIA=0`,
`INCLUDE_CLONE=0` in the service unit.

Copy backups off the server (rsync/rclone/S3). A backup on the same disk does
not protect against disk failure.

### Restore

```bash
sudo systemctl stop adstg
sudo tar -xzf /var/backups/adstg/adstg-YYYY...tar.gz -C /tmp/adstg-restore
# PostgreSQL
pg_restore --clean --if-exists --no-owner \
  --dbname=postgresql://autotg:PASSWORD@127.0.0.1:5432/autotg \
  /tmp/adstg-restore/postgres.dump
# SQLite (remove stale -wal/-shm first)
sudo -u adstg cp /tmp/adstg-restore/channel_tool/channel_tool.db \
  /opt/adstg/data/channel_tool/channel_tool.db
sudo -u adstg rm -f /opt/adstg/data/channel_tool/channel_tool.db-wal \
  /opt/adstg/data/channel_tool/channel_tool.db-shm
# Sessions
sudo -u adstg cp -p /tmp/adstg-restore/sessions/*.session* \
  /opt/adstg/data/channel_tool/
# Media
sudo -u adstg tar -xzf /tmp/adstg-restore/images.tar.gz -C /opt/adstg/data
sudo systemctl start adstg
```

Restore `.env` only if the secrets or database URL changed.

## 6. Updates

```bash
cd /opt/adstg
sudo -u adstg git pull --ff-only
sudo -u adstg .venv/bin/pip install .
sudo -u adstg .venv/bin/python scripts/apply_migrations.py
sudo systemctl restart adstg
curl -fsS http://127.0.0.1:8090/readyz
```

Always back up before applying migrations. Migrations are idempotent but not
automatically reversible.

### Frontend version updates

`/version` returns a content hash of the landing/portal HTML, CSS and JS
files. HTML responses carry `<meta name="app-version">`, local CSS/JS URLs are
rewritten to `/assets/<version>/<file>`, and the landing/portal pages load
`/assets/<version>/version-check.js`. Open pages check `/version` on load, on
focus, when they become visible, when a Telegram Mini App is activated, and
every 60 seconds. When the version changes the page reloads with
`?_v=<version>` while keeping the Telegram WebApp hash (initData) intact.

Versioned asset paths are served as
`public, max-age=31536000, immutable` (`CDN-Cache-Control` is set too), so a
CDN can cache them safely even when it ignores query strings. Every other
response stays `no-store`. The hash is computed when the service starts, so
restart adstg after changing frontend files.

## 7. Logs and monitoring

systemd captures stdout/stderr in journald:

```bash
journalctl -u adstg --since today
journalctl -u adstg -p warning
```

Bound journal size if the disk is small:

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=1G\n' | \
  sudo tee /etc/systemd/journald.conf.d/adstg.conf
sudo systemctl restart systemd-journald
```

Caddy rotates its own access log via the `roll_size`/`roll_keep` directives;
Nginx uses logrotate. Monitor:

- `GET /healthz` — process is alive (no auth).
- `GET /readyz` — SQLite, data dir and PostgreSQL are usable (no auth).
- `journalctl -u adstg -p warning` for scheduler, clone and Telegram errors.

## 8. Security notes

- `.env`, SQLite, Telethon `.session` files and generated content contain
  credentials. Keep `0600`/`0700` permissions and never commit them.
- SQLite credentials are encrypted with AES-SIV using `TOKEN_ENCRYPTION_KEY`
  (or `CLONE_TOKEN_KEY` as fallback): Telethon session strings, phone numbers,
  API hashes, bot tokens and Ads/AI/traffic tokens. Keep the key stable — a
  changed key makes existing secrets unreadable. The app still needs the
  `.env` key to decrypt, so protect it with `0600` and restrict access.
- Expose the app only over HTTPS. Do not put it on a public IP without a
  password; the process refuses to bind non-loopback without
  `CHANNEL_TOOL_PASSWORD`.
- One process only: the Telethon session directory lock prevents a second
  instance, and the scheduler assumes exclusive ownership.
- Rotate the web password by editing `.env` and restarting; it invalidates
  in-memory sessions.
- Keep `CLONE_TOKEN_KEY` and `TOKEN_ENCRYPTION_KEY` stable. Changing either
  makes existing clone bot tokens or SQLite credentials undecryptable.
- Restrict SSH to keys and keep the OS and Python dependencies patched.
