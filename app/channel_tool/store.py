"""Local SQLite store for the multi-account channel tool.

Account/channel metadata and Telethon session strings live here.  The
database file is chmod 0600; legacy ``.session`` files are migrated into the
database on the next successful connect.  A single connection is used under
an asyncio lock and all blocking sqlite calls run in a worker thread.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from app.channel_tool.secrets import SecretBox

logger = structlog.get_logger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    session_name TEXT PRIMARY KEY,
    tg_user_id INTEGER UNIQUE,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    phone_masked TEXT,
    phone_number TEXT,
    api_id INTEGER,
    api_hash TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    last_sync_at TEXT
);

CREATE TABLE IF NOT EXISTS channels (
    channel_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    username TEXT,
    kind TEXT NOT NULL,
    about TEXT,
    about_updated_at TEXT,
    creator_session TEXT,
    creator_source TEXT,
    transferred_to_username TEXT,
    transferred_to_user_id INTEGER,
    transferred_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_accounts (
    channel_id INTEGER NOT NULL,
    session_name TEXT NOT NULL,
    is_creator INTEGER NOT NULL DEFAULT 0,
    is_admin INTEGER NOT NULL DEFAULT 1,
    is_visible INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (channel_id, session_name)
);

CREATE INDEX IF NOT EXISTS idx_channel_accounts_session
    ON channel_accounts (session_name);
CREATE INDEX IF NOT EXISTS idx_channel_accounts_channel
    ON channel_accounts (channel_id);

CREATE TABLE IF NOT EXISTS entity_photos (
    entity_kind TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    data BLOB,
    media_type TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (entity_kind, entity_id, role)
);

CREATE TABLE IF NOT EXISTS telegram_sessions (
    session_name TEXT PRIMARY KEY,
    session_string TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS managed_bots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER UNIQUE,
    username TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    token TEXT NOT NULL,
    owner_session TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    short_description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    transferred_to_username TEXT,
    transferred_to_user_id INTEGER,
    transferred_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_managed_bots_owner
    ON managed_bots (owner_session);

CREATE TABLE IF NOT EXISTS ads_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL DEFAULT '',
    token TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL DEFAULT '',
    account_title TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT '',
    last_error TEXT,
    last_checked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_config (
    provider TEXT PRIMARY KEY,
    token TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT 'cogview-4',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS web_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS web_sessions (
    token_hash TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_web_sessions_expires
    ON web_sessions (expires_at);

CREATE TABLE IF NOT EXISTS telegram_api_apps (
    phone_number TEXT PRIMARY KEY,
    api_id INTEGER NOT NULL,
    api_hash TEXT NOT NULL,
    app_title TEXT NOT NULL DEFAULT '',
    app_shortname TEXT NOT NULL DEFAULT '',
    app_url TEXT NOT NULL DEFAULT '',
    app_platform TEXT NOT NULL DEFAULT '',
    app_desc TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS traffic_sites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    token TEXT NOT NULL,
    api_path TEXT NOT NULL DEFAULT '/api/v2',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS traffic_services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    service_id TEXT NOT NULL,
    min_quantity INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_traffic_services_site
    ON traffic_services (site_id);

CREATE TABLE IF NOT EXISTS traffic_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_row_id INTEGER NOT NULL,
    site_id INTEGER NOT NULL,
    service_id TEXT NOT NULL,
    service_title TEXT NOT NULL,
    target_link TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    kind TEXT NOT NULL,
    days INTEGER NOT NULL DEFAULT 1,
    daily_time TEXT,
    remaining_days INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    next_run_at TEXT,
    last_run_at TEXT,
    last_error TEXT,
    external_order_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_traffic_orders_next
    ON traffic_orders (status, next_run_at);
"""

_UPSERT_ACCOUNT_SQL = """
INSERT INTO accounts (
    session_name, tg_user_id, username, first_name, last_name, phone_masked,
    is_active, created_at, last_login_at
) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
ON CONFLICT(session_name) DO UPDATE SET
    tg_user_id = COALESCE(excluded.tg_user_id, accounts.tg_user_id),
    username = COALESCE(excluded.username, accounts.username),
    first_name = COALESCE(excluded.first_name, accounts.first_name),
    last_name = COALESCE(excluded.last_name, accounts.last_name),
    phone_masked = COALESCE(excluded.phone_masked, accounts.phone_masked),
    is_active = 1,
    last_login_at = COALESCE(excluded.last_login_at, accounts.last_login_at)
"""

_UPSERT_CHANNEL_SQL = """
INSERT INTO channels (
    channel_id, title, username, kind, creator_session, creator_source,
    created_at, updated_at
) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?)
ON CONFLICT(channel_id) DO UPDATE SET
    title = excluded.title,
    username = excluded.username,
    kind = excluded.kind,
    updated_at = excluded.updated_at
"""

_UPSERT_MEMBERSHIP_SQL = """
INSERT INTO channel_accounts (
    channel_id, session_name, is_creator, is_admin, is_visible, last_seen_at
) VALUES (?, ?, ?, ?, 1, ?)
ON CONFLICT(channel_id, session_name) DO UPDATE SET
    is_creator = excluded.is_creator,
    is_admin = excluded.is_admin,
    is_visible = 1,
    last_seen_at = excluded.last_seen_at
"""


class StoreError(Exception):
    """Unexpected local database failure."""


class DuplicateAccountError(StoreError):
    """The same Telegram user id is already bound to another session."""

    def __init__(self, session_name: str, existing_session: str | None = None) -> None:
        self.session_name = session_name
        self.existing_session = existing_session
        message = (
            f"该 Telegram 账号已由会话 {existing_session} 管理"
            if existing_session
            else "该 Telegram 账号已被其他会话管理"
        )
        super().__init__(message)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _display_name(
    session_name: str,
    username: str | None,
    first_name: str | None,
    last_name: str | None,
    is_active: bool,
) -> str:
    name = " ".join(part for part in (first_name, last_name) if part)
    if not name:
        name = f"@{username}" if username else session_name
    if not is_active:
        name = f"{name}（已移除）"
    return name


def _ensure_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    """Add missing columns to an existing table (idempotent migration)."""
    existing = {
        str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")
    }
    for column, declaration in columns:
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def _upsert_entity_photo_tx(
    conn: sqlite3.Connection,
    entity_kind: str,
    entity_id: int,
    role: str,
    *,
    data: bytes | None,
    media_type: str | None,
    fetched_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO entity_photos (
            entity_kind, entity_id, role, data, media_type, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(entity_kind, entity_id, role) DO UPDATE SET
            data = excluded.data,
            media_type = excluded.media_type,
            fetched_at = excluded.fetched_at
        """,
        (entity_kind, entity_id, role, data, media_type, fetched_at),
    )


_BOT_SELECT = """
SELECT m.*,
       avatar.fetched_at AS avatar_fetched_at,
       CASE
           WHEN avatar.fetched_at IS NULL THEN NULL
           WHEN avatar.data IS NOT NULL THEN 1
           ELSE 0
       END AS avatar_has_data,
       picture.fetched_at AS description_picture_fetched_at,
       CASE
           WHEN picture.fetched_at IS NULL THEN NULL
           WHEN picture.data IS NOT NULL THEN 1
           ELSE 0
       END AS description_picture_has_data
FROM managed_bots m
LEFT JOIN entity_photos avatar
    ON avatar.entity_kind = 'bot'
   AND avatar.entity_id = m.id
   AND avatar.role = 'avatar'
LEFT JOIN entity_photos picture
    ON picture.entity_kind = 'bot'
   AND picture.entity_id = m.id
   AND picture.role = 'description_picture'
"""

_CHANNEL_SELECT = """
SELECT c.*,
       avatar.fetched_at AS avatar_fetched_at,
       CASE
           WHEN avatar.fetched_at IS NULL THEN NULL
           WHEN avatar.data IS NOT NULL THEN 1
           ELSE 0
       END AS avatar_has_data
FROM channels c
LEFT JOIN entity_photos avatar
    ON avatar.entity_kind = 'channel'
   AND avatar.entity_id = c.channel_id
   AND avatar.role = 'avatar'
"""


class ChannelStore:
    """SQLite-backed account/channel metadata store."""

    def __init__(
        self, db_path: str, cipher: SecretBox | None = None
    ) -> None:
        self._path = Path(db_path).expanduser()
        self._lock = asyncio.Lock()
        self._conn: sqlite3.Connection | None = None
        self._cipher = cipher

    _SECRET_FIELDS = frozenset(
        {
            "token",
            "site_token",
            "api_hash",
            "phone_number",
            "session_string",
        }
    )

    def _encrypt(self, value: str) -> str:
        return self._cipher.encrypt(value) if self._cipher is not None else value

    def _decrypt(self, value: str, field: str) -> str:
        if not value or self._cipher is None:
            return value
        try:
            return self._cipher.decrypt(value)
        except Exception:
            logger.error(
                "channel_tool_secret_decrypt_failed",
                field=field,
                hint="TOKEN_ENCRYPTION_KEY/CLONE_TOKEN_KEY changed?",
            )
            return ""

    def _decrypt_item(self, item: dict[str, Any]) -> dict[str, Any]:
        if self._cipher is None:
            return item
        for field in self._SECRET_FIELDS & item.keys():
            value = item[field]
            if isinstance(value, str) and value:
                item[field] = self._decrypt(value, field)
        return item

    def _decrypt_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self._decrypt_item(item) for item in items]

    # ---- lifecycle -------------------------------------------------------

    async def init(self) -> None:
        async with self._lock:
            if self._conn is not None:
                return
            self._conn = await asyncio.to_thread(self._connect)

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with suppress(OSError):
            self._path.parent.chmod(0o700)
        conn = sqlite3.connect(str(self._path), timeout=5, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
        _ensure_columns(
            conn,
            "accounts",
            (
                ("phone_number", "TEXT"),
                ("api_id", "INTEGER"),
                ("api_hash", "TEXT"),
            ),
        )
        _ensure_columns(
            conn,
            "channels",
            (
                ("about", "TEXT"),
                ("about_updated_at", "TEXT"),
            ),
        )
        self._encrypt_legacy_values(conn)
        conn.commit()
        self._chmod_files()
        return conn

    def _encrypt_legacy_values(self, conn: sqlite3.Connection) -> None:
        """Encrypt plaintext credential columns in place (idempotent)."""
        if self._cipher is None:
            return
        targets = (
            ("accounts", "phone_number"),
            ("accounts", "api_hash"),
            ("telegram_api_apps", "phone_number"),
            ("telegram_api_apps", "api_hash"),
            ("telegram_sessions", "session_string"),
            ("managed_bots", "token"),
            ("ads_tokens", "token"),
            ("ai_config", "token"),
            ("traffic_sites", "token"),
        )
        for table, field in targets:
            rows = conn.execute(
                f"SELECT rowid AS secret_rowid, {field} FROM {table} "
                f"WHERE {field} IS NOT NULL AND {field} <> ''"
            ).fetchall()
            for row in rows:
                value = str(row[field])
                if value.startswith("enc:v1:"):
                    continue
                conn.execute(
                    f"UPDATE {table} SET {field} = ? WHERE rowid = ?",
                    (self._cipher.encrypt(value), row["secret_rowid"]),
                )

    async def close(self) -> None:
        async with self._lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                await asyncio.to_thread(conn.close)

    def _chmod_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            path = Path(f"{self._path}{suffix}")
            if path.exists():
                with suppress(OSError):
                    path.chmod(0o600)

    async def ping(self) -> bool:
        """Return True when the SQLite connection answers a trivial query."""

        def do() -> bool:
            if self._conn is None:
                return False
            row = self._conn.execute("SELECT 1 AS ok").fetchone()
            return bool(row and row["ok"] == 1)

        try:
            return bool(await self._call(do))
        except Exception:
            return False

    async def _call(self, func: Any, *args: Any) -> Any:
        async with self._lock:
            if self._conn is None:
                raise StoreError("store is not initialized")

            def run() -> Any:
                try:
                    return func(*args)
                finally:
                    self._chmod_files()

            return await asyncio.to_thread(run)

    # ---- account rows ----------------------------------------------------

    def _upsert_account_tx(
        self,
        session_name: str,
        account: dict[str, Any],
        *,
        now: str,
        touch_login: bool,
    ) -> None:
        assert self._conn is not None
        tg_user_id = account.get("id")
        if tg_user_id is not None:
            # Allow re-adding a Telegram account under a new session after the
            # old session was removed; history rows keep their display names.
            self._conn.execute(
                """
                UPDATE accounts SET tg_user_id = NULL
                WHERE tg_user_id = ? AND is_active = 0 AND session_name <> ?
                """,
                (tg_user_id, session_name),
            )
        try:
            self._conn.execute(
                _UPSERT_ACCOUNT_SQL,
                (
                    session_name,
                    account.get("id"),
                    account.get("username"),
                    account.get("first_name"),
                    account.get("last_name"),
                    account.get("phone_masked"),
                    now,
                    now if touch_login else None,
                ),
            )
        except sqlite3.IntegrityError as exc:
            existing: str | None = None
            tg_user_id = account.get("id")
            if tg_user_id is not None:
                row = self._conn.execute(
                    "SELECT session_name FROM accounts WHERE tg_user_id = ?",
                    (tg_user_id,),
                ).fetchone()
                existing = str(row["session_name"]) if row else None
            raise DuplicateAccountError(session_name, existing) from exc

    async def upsert_account(
        self,
        session_name: str,
        account: dict[str, Any],
        *,
        touch_login: bool = False,
    ) -> None:
        now = _now()

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._upsert_account_tx(
                    session_name,
                    account,
                    now=now,
                    touch_login=touch_login,
                )

        await self._call(do)

    async def upsert_login_account(
        self,
        session_name: str,
        *,
        phone_number: str,
        api_id: int,
        api_hash: str,
    ) -> None:
        now = _now()
        phone_number = self._encrypt(phone_number)
        api_hash = self._encrypt(api_hash)

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO accounts (
                        session_name, phone_number, api_id, api_hash,
                        is_active, created_at
                    ) VALUES (?, ?, ?, ?, 1, ?)
                    ON CONFLICT(session_name) DO UPDATE SET
                        phone_number = excluded.phone_number,
                        api_id = excluded.api_id,
                        api_hash = excluded.api_hash,
                        is_active = 1
                    """,
                    (session_name, phone_number, api_id, api_hash, now),
                )

        await self._call(do)

    async def get_account(self, session_name: str) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE session_name = ?",
                (session_name,),
            ).fetchone()
            return self._decrypt_item(dict(row)) if row else None

        return await self._call(do)

    async def set_account_inactive(self, session_name: str) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "UPDATE accounts SET is_active = 0 WHERE session_name = ?",
                    (session_name,),
                )

        await self._call(do)

    async def list_accounts(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            sql = "SELECT * FROM accounts"
            if active_only:
                sql += " WHERE is_active = 1"
            sql += " ORDER BY created_at, session_name"
            rows = self._conn.execute(sql).fetchall()
            accounts: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["is_active"] = bool(item["is_active"])
                item["display_name"] = _display_name(
                    item["session_name"],
                    item.get("username"),
                    item.get("first_name"),
                    item.get("last_name"),
                    item["is_active"],
                )
                accounts.append(self._decrypt_item(item))
            return accounts

        return await self._call(do)

    # ---- Telethon sessions ----------------------------------------------

    async def save_session_string(
        self,
        session_name: str,
        session_string: str,
    ) -> None:
        now = _now()
        session_string = self._encrypt(session_string)

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO telegram_sessions (
                        session_name, session_string, created_at, updated_at
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(session_name) DO UPDATE SET
                        session_string = excluded.session_string,
                        updated_at = excluded.updated_at
                    """,
                    (session_name, session_string, now, now),
                )

        await self._call(do)

    async def get_session_string(self, session_name: str) -> str | None:
        def do() -> str | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT session_string FROM telegram_sessions WHERE session_name = ?",
                (session_name,),
            ).fetchone()
            if not row:
                return None
            return self._decrypt(str(row["session_string"]), "session_string")

        return await self._call(do)

    async def delete_session_string(self, session_name: str) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM telegram_sessions WHERE session_name = ?",
                    (session_name,),
                )

        await self._call(do)

    async def list_session_names(self) -> list[str]:
        def do() -> list[str]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT session_name FROM telegram_sessions ORDER BY session_name"
            ).fetchall()
            return [str(row["session_name"]) for row in rows]

        return await self._call(do)

    async def get_account_by_tg_user_id(
        self, tg_user_id: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE tg_user_id = ? AND is_active = 1",
                (tg_user_id,),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def get_account_by_username(self, username: str) -> dict[str, Any] | None:
        clean = (username or "").lstrip("@").lower()
        if not clean:
            return None

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE lower(username) = ? AND is_active = 1",
                (clean,),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def upsert_telegram_api_app(
        self,
        *,
        phone_number: str,
        api_id: int,
        api_hash: str,
        app_title: str = "",
        app_shortname: str = "",
        app_url: str = "",
        app_platform: str = "",
        app_desc: str = "",
    ) -> None:
        """Save an app created at my.telegram.org, keyed by the account phone.

        The phone and hash are encrypted because deterministic encryption keeps
        the phone key stable for later lookups.
        """
        now = _now()
        encrypted_phone = self._encrypt(phone_number)
        encrypted_hash = self._encrypt(api_hash)

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO telegram_api_apps (
                        phone_number, api_id, api_hash, app_title, app_shortname,
                        app_url, app_platform, app_desc, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(phone_number) DO UPDATE SET
                        api_id = excluded.api_id,
                        api_hash = excluded.api_hash,
                        app_title = excluded.app_title,
                        app_shortname = excluded.app_shortname,
                        app_url = excluded.app_url,
                        app_platform = excluded.app_platform,
                        app_desc = excluded.app_desc,
                        updated_at = excluded.updated_at
                    """,
                    (
                        encrypted_phone,
                        int(api_id),
                        encrypted_hash,
                        app_title,
                        app_shortname,
                        app_url,
                        app_platform,
                        app_desc,
                        now,
                        now,
                    ),
                )

        await self._call(do)

    async def get_telegram_api_app(
        self, phone_number: str
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM telegram_api_apps WHERE phone_number = ?",
                (self._encrypt(phone_number),),
            ).fetchone()
            return self._decrypt_item(dict(row)) if row else None

        return await self._call(do)

    async def get_account_by_phone(self, phone_number: str) -> dict[str, Any] | None:
        """Find an active account with saved API credentials for this phone."""
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                """
                SELECT * FROM accounts
                WHERE phone_number = ? AND is_active = 1
                  AND api_id IS NOT NULL AND api_hash IS NOT NULL AND api_hash <> ''
                ORDER BY last_login_at DESC
                LIMIT 1
                """,
                (self._encrypt(phone_number),),
            ).fetchone()
            return self._decrypt_item(dict(row)) if row else None

        return await self._call(do)

    async def owned_channel_count(self, session_name: str) -> int:
        def do() -> int:
            assert self._conn is not None
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS n FROM channel_accounts
                WHERE session_name = ? AND is_creator = 1 AND is_visible = 1
                """,
                (session_name,),
            ).fetchone()
            return int(row["n"] if row else 0)

        return await self._call(do)

    # ---- sync ------------------------------------------------------------

    def _apply_account_observation(
        self,
        observation: dict[str, Any],
        now: str,
    ) -> None:
        assert self._conn is not None
        session_name = str(observation["session_name"])
        account = observation["account"]
        channels = observation["channels"]
        self._upsert_account_tx(session_name, account, now=now, touch_login=False)

        seen: list[int] = []
        for channel in channels:
            channel_id = int(channel["id"])
            seen.append(channel_id)
            self._conn.execute(
                _UPSERT_CHANNEL_SQL,
                (
                    channel_id,
                    channel.get("title") or "",
                    channel.get("username"),
                    channel.get("kind") or "channel",
                    now,
                    now,
                ),
            )
            is_creator = 1 if channel.get("is_owner") else 0
            self._conn.execute(
                _UPSERT_MEMBERSHIP_SQL,
                (channel_id, session_name, is_creator, 1, now),
            )
            if is_creator:
                self._conn.execute(
                    """
                    UPDATE channels
                    SET creator_session = ?, creator_source = 'inferred'
                    WHERE channel_id = ? AND creator_session IS NULL
                    """,
                    (session_name, channel_id),
                )
            if channel.get("about_fetched"):
                self._conn.execute(
                    """
                    UPDATE channels
                    SET about = ?, about_updated_at = ?
                    WHERE channel_id = ?
                    """,
                    (channel.get("about") or "", now, channel_id),
                )
            if channel.get("avatar_fetched"):
                _upsert_entity_photo_tx(
                    self._conn,
                    "channel",
                    channel_id,
                    "avatar",
                    data=channel.get("avatar"),
                    media_type=channel.get("avatar_media_type"),
                    fetched_at=now,
                )

        if seen:
            placeholders = ",".join("?" for _ in seen)
            self._conn.execute(
                f"""
                UPDATE channel_accounts
                SET is_visible = 0
                WHERE session_name = ? AND channel_id NOT IN ({placeholders})
                """,
                (session_name, *seen),
            )
        else:
            self._conn.execute(
                "UPDATE channel_accounts SET is_visible = 0 WHERE session_name = ?",
                (session_name,),
            )
        self._conn.execute(
            "UPDATE accounts SET last_sync_at = ? WHERE session_name = ?",
            (now, session_name),
        )

    async def apply_sync(self, observations: list[dict[str, Any]]) -> None:
        now = _now()

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                for observation in observations:
                    self._apply_account_observation(observation, now)

        await self._call(do)

    # ---- channel rows ----------------------------------------------------

    async def record_created_channel(
        self,
        session_name: str,
        account: dict[str, Any],
        channel: dict[str, Any],
        *,
        about: str | None = None,
        avatar_absent: bool = False,
    ) -> None:
        now = _now()
        channel_id = int(channel["id"])

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._upsert_account_tx(
                    session_name,
                    account,
                    now=now,
                    touch_login=False,
                )
                self._conn.execute(
                    """
                    INSERT INTO channels (
                        channel_id, title, username, kind, about,
                        about_updated_at, creator_session, creator_source,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'tool', ?, ?)
                    ON CONFLICT(channel_id) DO UPDATE SET
                        title = excluded.title,
                        username = excluded.username,
                        kind = excluded.kind,
                        about = COALESCE(excluded.about, channels.about),
                        about_updated_at = COALESCE(
                            excluded.about_updated_at, channels.about_updated_at
                        ),
                        updated_at = excluded.updated_at,
                        creator_session = COALESCE(
                            channels.creator_session, excluded.creator_session
                        ),
                        creator_source = CASE
                            WHEN channels.creator_session IS NULL
                              OR channels.creator_session = excluded.creator_session
                            THEN 'tool'
                            ELSE channels.creator_source
                        END
                    """,
                    (
                        channel_id,
                        channel.get("title") or "",
                        channel.get("username"),
                        channel.get("kind") or "channel",
                        about,
                        now if about is not None else None,
                        session_name,
                        now,
                        now,
                    ),
                )
                self._conn.execute(
                    _UPSERT_MEMBERSHIP_SQL,
                    (channel_id, session_name, 1, 1, now),
                )
                if avatar_absent:
                    _upsert_entity_photo_tx(
                        self._conn,
                        "channel",
                        channel_id,
                        "avatar",
                        data=None,
                        media_type=None,
                        fetched_at=now,
                    )

        await self._call(do)

    async def record_transfer(
        self,
        channel_id: int,
        *,
        from_session: str,
        to_username: str | None,
        to_user_id: int | None,
        to_session: str | None,
    ) -> None:
        now = _now()

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE channels
                    SET transferred_to_username = ?,
                        transferred_to_user_id = ?,
                        transferred_at = ?,
                        updated_at = ?
                    WHERE channel_id = ?
                    """,
                    (to_username, to_user_id, now, now, channel_id),
                )
                self._conn.execute(
                    """
                    UPDATE channel_accounts
                    SET is_creator = 0
                    WHERE channel_id = ? AND session_name = ?
                    """,
                    (channel_id, from_session),
                )
                if to_session:
                    self._conn.execute(
                        _UPSERT_MEMBERSHIP_SQL,
                        (channel_id, to_session, 1, 1, now),
                    )

        await self._call(do)

    async def update_channel_meta(
        self,
        channel_id: int,
        *,
        title: str | None = None,
        username: str | None = None,
        about: str | None = None,
        avatar: bytes | None = None,
        avatar_media_type: str | None = None,
    ) -> None:
        now = _now()
        assignments: list[str] = []
        params: list[Any] = []
        if title is not None:
            assignments.append("title = ?")
            params.append(title)
        if username is not None:
            assignments.append("username = ?")
            params.append(username)
        if about is not None:
            assignments.append("about = ?")
            params.append(about)
            assignments.append("about_updated_at = ?")
            params.append(now)
        if not assignments and avatar is None:
            return
        assignments.append("updated_at = ?")
        params.append(now)

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                if assignments:
                    self._conn.execute(
                        f"UPDATE channels SET {', '.join(assignments)} "
                        "WHERE channel_id = ?",
                        (*params, channel_id),
                    )
                if avatar is not None:
                    _upsert_entity_photo_tx(
                        self._conn,
                        "channel",
                        channel_id,
                        "avatar",
                        data=avatar,
                        media_type=avatar_media_type,
                        fetched_at=now,
                    )

        await self._call(do)

    async def apply_channel_refresh(self, snapshot: dict[str, Any]) -> None:
        """Apply a live channel snapshot fetched outside sync."""
        now = _now()
        channel_id = int(snapshot["id"])

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                assignments = [
                    "title = ?",
                    "username = ?",
                    "kind = ?",
                    "updated_at = ?",
                ]
                params: list[Any] = [
                    snapshot.get("title") or "",
                    snapshot.get("username"),
                    snapshot.get("kind") or "channel",
                    now,
                ]
                if snapshot.get("about_fetched"):
                    assignments.extend(["about = ?", "about_updated_at = ?"])
                    params.extend([snapshot.get("about") or "", now])
                self._conn.execute(
                    f"UPDATE channels SET {', '.join(assignments)} "
                    "WHERE channel_id = ?",
                    (*params, channel_id),
                )
                if snapshot.get("avatar_fetched"):
                    _upsert_entity_photo_tx(
                        self._conn,
                        "channel",
                        channel_id,
                        "avatar",
                        data=snapshot.get("avatar"),
                        media_type=snapshot.get("avatar_media_type"),
                        fetched_at=now,
                    )

        await self._call(do)

    # ---- entity photos ---------------------------------------------------

    async def save_entity_photo(
        self,
        entity_kind: str,
        entity_id: int,
        role: str,
        *,
        data: bytes | None,
        media_type: str | None = None,
    ) -> None:
        now = _now()

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                _upsert_entity_photo_tx(
                    self._conn,
                    entity_kind,
                    entity_id,
                    role,
                    data=data,
                    media_type=media_type,
                    fetched_at=now,
                )

        await self._call(do)

    async def get_entity_photo(
        self,
        entity_kind: str,
        entity_id: int,
        role: str,
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                """
                SELECT entity_kind, entity_id, role, data, media_type, fetched_at
                FROM entity_photos
                WHERE entity_kind = ? AND entity_id = ? AND role = ?
                """,
                (entity_kind, entity_id, role),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    def _hydrate_channel(self, row: sqlite3.Row) -> dict[str, Any]:
        assert self._conn is not None
        membership_rows = self._conn.execute(
            """
            SELECT ca.*, a.username AS account_username, a.first_name,
                   a.last_name, a.is_active
            FROM channel_accounts ca
            LEFT JOIN accounts a ON a.session_name = ca.session_name
            WHERE ca.channel_id = ? AND ca.is_visible = 1
            ORDER BY ca.is_creator DESC, ca.is_admin DESC, ca.session_name
            """,
            (row["channel_id"],),
        ).fetchall()

        members: list[dict[str, Any]] = []
        for member in membership_rows:
            is_active = bool(member["is_active"]) if member["is_active"] is not None else False
            members.append(
                {
                    "session_name": member["session_name"],
                    "display_name": _display_name(
                        member["session_name"],
                        member["account_username"],
                        member["first_name"],
                        member["last_name"],
                        is_active,
                    ),
                    "username": member["account_username"],
                    "is_creator": bool(member["is_creator"]),
                    "is_admin": bool(member["is_admin"]),
                    "is_active": is_active,
                }
            )

        owner = next(
            (
                member
                for member in members
                if member["is_creator"] and member["is_active"]
            ),
            None,
        )
        creator_session = row["creator_session"]
        creator: dict[str, Any] | None = None
        if creator_session:
            account_row = self._conn.execute(
                "SELECT * FROM accounts WHERE session_name = ?",
                (creator_session,),
            ).fetchone()
            if account_row:
                creator = {
                    "session_name": creator_session,
                    "display_name": _display_name(
                        creator_session,
                        account_row["username"],
                        account_row["first_name"],
                        account_row["last_name"],
                        bool(account_row["is_active"]),
                    ),
                    "is_active": bool(account_row["is_active"]),
                }
            else:
                creator = {
                    "session_name": creator_session,
                    "display_name": f"{creator_session}（已移除）",
                    "is_active": False,
                }

        avatar_fetched_at = (
            row["avatar_fetched_at"]
            if "avatar_fetched_at" in row.keys()
            else None
        )
        avatar_available: bool | None = None
        if avatar_fetched_at is not None:
            avatar_available = bool(row["avatar_has_data"])

        return {
            "id": int(row["channel_id"]),
            "title": row["title"],
            "username": row["username"],
            "kind": row["kind"],
            "about": row["about"],
            "about_updated_at": row["about_updated_at"],
            "avatar_available": avatar_available,
            "avatar_updated_at": avatar_fetched_at,
            "creator": creator,
            "creator_source": row["creator_source"],
            "owner": owner,
            "accounts": members,
            "transferred_to_username": row["transferred_to_username"],
            "transferred_to_user_id": row["transferred_to_user_id"],
            "transferred_at": row["transferred_at"],
            "updated_at": row["updated_at"],
        }

    async def list_channels(self, account: str | None = None) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                _CHANNEL_SELECT
                + """
                WHERE EXISTS (
                    SELECT 1
                    FROM channel_accounts ca
                    JOIN accounts a ON a.session_name = ca.session_name
                    WHERE ca.channel_id = c.channel_id
                      AND ca.is_visible = 1
                      AND a.is_active = 1
                      AND (? IS NULL OR ca.session_name = ?)
                )
                ORDER BY c.updated_at DESC, c.channel_id DESC
                """,
                (account, account),
            ).fetchall()
            return [self._hydrate_channel(row) for row in rows]

        return await self._call(do)

    async def get_channel(self, channel_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                _CHANNEL_SELECT + " WHERE c.channel_id = ?",
                (channel_id,),
            ).fetchone()
            return self._hydrate_channel(row) if row else None

        return await self._call(do)

    # ---- managed bots ----------------------------------------------------

    async def save_managed_bot(
        self,
        *,
        bot_id: int | None,
        username: str,
        name: str,
        token: str,
        owner_session: str,
        description: str = "",
        short_description: str = "",
    ) -> dict[str, Any]:
        now = _now()
        token = self._encrypt(token)

        def do() -> dict[str, Any]:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO managed_bots (
                        bot_id, username, name, token, owner_session,
                        description, short_description, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        bot_id = COALESCE(excluded.bot_id, managed_bots.bot_id),
                        name = excluded.name,
                        token = excluded.token,
                        owner_session = excluded.owner_session,
                        description = excluded.description,
                        short_description = excluded.short_description,
                        transferred_to_username = NULL,
                        transferred_to_user_id = NULL,
                        transferred_at = NULL,
                        updated_at = excluded.updated_at
                    """,
                    (
                        bot_id,
                        username,
                        name,
                        token,
                        owner_session,
                        description,
                        short_description,
                        now,
                        now,
                    ),
                )
                row = self._conn.execute(
                    _BOT_SELECT + " WHERE m.username = ?",
                    (username,),
                ).fetchone()
            assert row is not None
            return self._hydrate_bot_row(row)

        return await self._call(do)

    def _hydrate_bot_row(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        avatar_fetched_at = item.pop("avatar_fetched_at", None)
        avatar_has_data = item.pop("avatar_has_data", None)
        picture_fetched_at = item.pop(
            "description_picture_fetched_at", None
        )
        picture_has_data = item.pop(
            "description_picture_has_data", None
        )
        item["avatar_available"] = (
            None if avatar_fetched_at is None else bool(avatar_has_data)
        )
        item["avatar_updated_at"] = avatar_fetched_at
        item["description_picture_available"] = (
            None if picture_fetched_at is None else bool(picture_has_data)
        )
        item["description_picture_updated_at"] = picture_fetched_at
        return self._decrypt_item(item)

    async def list_managed_bots(self) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                _BOT_SELECT + " ORDER BY m.created_at DESC, m.id DESC"
            ).fetchall()
            return [self._hydrate_bot_row(row) for row in rows]

        return await self._call(do)

    async def get_managed_bot(self, bot_row_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                _BOT_SELECT + " WHERE m.id = ?",
                (bot_row_id,),
            ).fetchone()
            return self._hydrate_bot_row(row) if row else None

        return await self._call(do)

    async def update_managed_bot_token(
        self, bot_row_id: int, token: str
    ) -> None:
        token = self._encrypt(token)

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "UPDATE managed_bots SET token = ?, updated_at = ? WHERE id = ?",
                    (token, _now(), bot_row_id),
                )

        await self._call(do)

    async def update_managed_bot_identity(
        self,
        bot_row_id: int,
        *,
        name: str,
        username: str,
    ) -> None:
        now = _now()

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "UPDATE managed_bots SET name = ?, username = ?, "
                    "updated_at = ? WHERE id = ?",
                    (name, username, now, bot_row_id),
                )

        await self._call(do)

    async def update_managed_bot_profile(
        self,
        bot_row_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        short_description: str | None = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        for column, value in (
            ("name", name),
            ("description", description),
            ("short_description", short_description),
        ):
            if value is not None:
                fields.append(f"{column} = ?")
                values.append(value)
        if not fields:
            return
        fields.append("updated_at = ?")
        values.append(_now())
        values.append(bot_row_id)

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    f"UPDATE managed_bots SET {', '.join(fields)} WHERE id = ?",
                    tuple(values),
                )

        await self._call(do)

    async def mark_managed_bot_transferred(
        self,
        bot_row_id: int,
        *,
        username: str,
        user_id: int | None,
    ) -> None:
        now = _now()

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "UPDATE managed_bots SET transferred_to_username = ?, "
                    "transferred_to_user_id = ?, transferred_at = ?, updated_at = ? "
                    "WHERE id = ?",
                    (username, user_id, now, now, bot_row_id),
                )

        await self._call(do)

    # ---- Telegram Ads API tokens ----------------------------------------

    async def save_ads_token(
        self,
        *,
        token: str,
        label: str,
        account_id: str,
        account_title: str,
        currency: str,
    ) -> dict[str, Any]:
        now = _now()
        token = self._encrypt(token)

        def do() -> dict[str, Any]:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO ads_tokens (
                        label, token, account_id, account_title, currency,
                        last_error, last_checked_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?)
                    ON CONFLICT(token) DO UPDATE SET
                        label = CASE
                            WHEN excluded.label <> '' THEN excluded.label
                            ELSE ads_tokens.label
                        END,
                        account_id = excluded.account_id,
                        account_title = excluded.account_title,
                        currency = excluded.currency,
                        last_error = NULL,
                        last_checked_at = excluded.last_checked_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        label,
                        token,
                        account_id,
                        account_title,
                        currency,
                        now,
                        now,
                        now,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM ads_tokens WHERE token = ?", (token,)
                ).fetchone()
            assert row is not None
            return self._decrypt_item(dict(row))

        return await self._call(do)

    async def list_ads_tokens(self) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT * FROM ads_tokens ORDER BY created_at DESC, id DESC"
            ).fetchall()
            return self._decrypt_items([dict(row) for row in rows])

        return await self._call(do)

    async def get_ads_token(self, token_row_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM ads_tokens WHERE id = ?", (token_row_id,)
            ).fetchone()
            return self._decrypt_item(dict(row)) if row else None

        return await self._call(do)

    async def delete_ads_token(self, token_row_id: int) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM ads_tokens WHERE id = ?", (token_row_id,)
                )

        await self._call(do)

    # ---- AI image provider config ---------------------------------------

    async def save_ai_config(
        self,
        *,
        provider: str,
        token: str,
        model: str,
    ) -> dict[str, Any]:
        now = _now()
        token = self._encrypt(token)

        def do() -> dict[str, Any]:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO ai_config (provider, token, model, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(provider) DO UPDATE SET
                        token = excluded.token,
                        model = excluded.model,
                        updated_at = excluded.updated_at
                    """,
                    (provider, token, model, now),
                )
                row = self._conn.execute(
                    "SELECT * FROM ai_config WHERE provider = ?", (provider,)
                ).fetchone()
            assert row is not None
            return self._decrypt_item(dict(row))

        return await self._call(do)

    async def get_ai_config(self, provider: str) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM ai_config WHERE provider = ?", (provider,)
            ).fetchone()
            return self._decrypt_item(dict(row)) if row else None

        return await self._call(do)

    async def delete_ai_config(self, provider: str) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM ai_config WHERE provider = ?", (provider,)
                )

        await self._call(do)

    async def update_ads_token_check(
        self,
        token_row_id: int,
        *,
        account_id: str | None = None,
        account_title: str | None = None,
        currency: str | None = None,
        last_error: str | None = None,
    ) -> None:
        fields = ["last_checked_at = ?", "last_error = ?"]
        values: list[Any] = [_now(), last_error]
        for column, value in (
            ("account_id", account_id),
            ("account_title", account_title),
            ("currency", currency),
        ):
            if value is not None:
                fields.append(f"{column} = ?")
                values.append(value)
        values.append(token_row_id)

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    f"UPDATE ads_tokens SET {', '.join(fields)} WHERE id = ?",
                    tuple(values),
                )

        await self._call(do)

    # ---- traffic / third-party orders ----------------------------------

    async def list_traffic_sites(self) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT * FROM traffic_sites ORDER BY created_at DESC, id DESC"
            ).fetchall()
            return self._decrypt_items([dict(row) for row in rows])

        return await self._call(do)

    async def create_traffic_site(
        self,
        *,
        name: str,
        base_url: str,
        token: str,
        api_path: str,
    ) -> dict[str, Any]:
        now = _now()
        token = self._encrypt(token)

        def do() -> dict[str, Any]:
            assert self._conn is not None
            with self._conn:
                cursor = self._conn.execute(
                    "INSERT INTO traffic_sites "
                    "(name, base_url, token, api_path, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (name, base_url, token, api_path, now, now),
                )
                row = self._conn.execute(
                    "SELECT * FROM traffic_sites WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
            assert row is not None
            return self._decrypt_item(dict(row))

        return await self._call(do)

    async def delete_traffic_site(self, site_id: int) -> bool:
        def do() -> bool:
            assert self._conn is not None
            with self._conn:
                row = self._conn.execute(
                    "SELECT id FROM traffic_sites WHERE id = ?", (site_id,)
                ).fetchone()
                if row is None:
                    return False
                now = _now()
                self._conn.execute(
                    "UPDATE traffic_orders SET status = 'cancelled', "
                    "next_run_at = NULL, updated_at = ? "
                    "WHERE site_id = ? AND status = 'scheduled'",
                    (now, site_id),
                )
                self._conn.execute(
                    "DELETE FROM traffic_services WHERE site_id = ?", (site_id,)
                )
                self._conn.execute(
                    "DELETE FROM traffic_sites WHERE id = ?", (site_id,)
                )
            return True

        return await self._call(do)

    async def list_traffic_services(self) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT s.*, t.name AS site_name, t.base_url, t.api_path, "
                "t.token AS site_token "
                "FROM traffic_services s "
                "JOIN traffic_sites t ON t.id = s.site_id "
                "ORDER BY t.name, s.title, s.id"
            ).fetchall()
            return self._decrypt_items([dict(row) for row in rows])

        return await self._call(do)

    async def create_traffic_service(
        self,
        *,
        site_id: int,
        title: str,
        service_id: str,
        min_quantity: int,
    ) -> dict[str, Any]:
        now = _now()

        def do() -> dict[str, Any]:
            assert self._conn is not None
            with self._conn:
                cursor = self._conn.execute(
                    "INSERT INTO traffic_services "
                    "(site_id, title, service_id, min_quantity, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (site_id, title, service_id, min_quantity, now, now),
                )
                row = self._conn.execute(
                    "SELECT * FROM traffic_services WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
            assert row is not None
            return dict(row)

        return await self._call(do)

    async def delete_traffic_service(self, service_row_id: int) -> bool:
        def do() -> bool:
            assert self._conn is not None
            with self._conn:
                row = self._conn.execute(
                    "SELECT id FROM traffic_services WHERE id = ?",
                    (service_row_id,),
                ).fetchone()
                if row is None:
                    return False
                self._conn.execute(
                    "UPDATE traffic_orders SET status = 'cancelled', "
                    "next_run_at = NULL, updated_at = ? "
                    "WHERE service_row_id = ? AND status = 'scheduled'",
                    (_now(), service_row_id),
                )
                self._conn.execute(
                    "DELETE FROM traffic_services WHERE id = ?",
                    (service_row_id,),
                )
            return True

        return await self._call(do)

    async def list_traffic_orders(
        self, limit: int = 100
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT o.*, t.name AS site_name "
                "FROM traffic_orders o "
                "LEFT JOIN traffic_sites t ON t.id = o.site_id "
                "ORDER BY o.created_at DESC, o.id DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def create_traffic_order(self, **fields: Any) -> dict[str, Any]:
        now = _now()

        def do() -> dict[str, Any]:
            assert self._conn is not None
            values = {
                "service_row_id": fields["service_row_id"],
                "site_id": fields["site_id"],
                "service_id": fields["service_id"],
                "service_title": fields["service_title"],
                "target_link": fields["target_link"],
                "quantity": fields["quantity"],
                "kind": fields["kind"],
                "days": fields.get("days", 1),
                "daily_time": fields.get("daily_time"),
                "remaining_days": fields.get("remaining_days", 0),
                "status": fields["status"],
                "next_run_at": fields.get("next_run_at"),
                "last_run_at": fields.get("last_run_at"),
                "last_error": fields.get("last_error"),
                "external_order_id": fields.get("external_order_id"),
                "created_at": now,
                "updated_at": now,
            }
            columns = ", ".join(values)
            placeholders = ", ".join("?" for _ in values)
            with self._conn:
                cursor = self._conn.execute(
                    f"INSERT INTO traffic_orders ({columns}) "
                    f"VALUES ({placeholders})",
                    tuple(values.values()),
                )
                row = self._conn.execute(
                    "SELECT * FROM traffic_orders WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
            assert row is not None
            return dict(row)

        return await self._call(do)

    async def update_traffic_order(
        self, order_id: int, **fields: Any
    ) -> dict[str, Any] | None:
        allowed = {
            "status",
            "next_run_at",
            "last_run_at",
            "last_error",
            "external_order_id",
            "remaining_days",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return None
        updates["updated_at"] = _now()

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            assignments = ", ".join(f"{key} = ?" for key in updates)
            with self._conn:
                self._conn.execute(
                    f"UPDATE traffic_orders SET {assignments} WHERE id = ?",
                    (*updates.values(), order_id),
                )
                row = self._conn.execute(
                    "SELECT * FROM traffic_orders WHERE id = ?", (order_id,)
                ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def current_traffic_orders(self) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT o.*, s.id AS service_row_id, "
                "t.id AS site_row_id, t.base_url, t.api_path, t.token "
                "FROM traffic_orders o "
                "JOIN traffic_services s ON s.id = o.service_row_id "
                "JOIN traffic_sites t ON t.id = o.site_id "
                "WHERE o.status = 'scheduled' AND o.next_run_at IS NOT NULL "
                "ORDER BY o.next_run_at"
            ).fetchall()
            return self._decrypt_items([dict(row) for row in rows])

        return await self._call(do)

    async def due_traffic_orders(
        self, now_iso: str
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT o.*, s.id AS service_row_id, "
                "t.id AS site_row_id, t.base_url, t.api_path, t.token, "
                "t.name AS site_name "
                "FROM traffic_orders o "
                "JOIN traffic_services s ON s.id = o.service_row_id "
                "JOIN traffic_sites t ON t.id = o.site_id "
                "WHERE o.status = 'scheduled' AND o.next_run_at IS NOT NULL "
                "AND o.next_run_at <= ? "
                "ORDER BY o.next_run_at LIMIT 20",
                (now_iso,),
            ).fetchall()
            return self._decrypt_items([dict(row) for row in rows])

        return await self._call(do)

    async def cancel_traffic_order(self, order_id: int) -> bool:
        def do() -> bool:
            assert self._conn is not None
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE traffic_orders SET status = 'cancelled', "
                    "next_run_at = NULL, updated_at = ? "
                    "WHERE id = ? AND status = 'scheduled'",
                    (_now(), order_id),
                )
                return bool(cursor.rowcount)

        return await self._call(do)

    # ---- generic web settings -------------------------------------------

    async def get_web_setting(self, key: str) -> str | None:
        def do() -> str | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT value FROM web_settings WHERE key = ?", (key,)
            ).fetchone()
            return str(row[0]) if row else None

        return await self._call(do)

    async def set_web_setting(self, key: str, value: str) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "INSERT INTO web_settings (key, value, updated_at) "
                    "VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                    "value = excluded.value, updated_at = excluded.updated_at",
                    (key, value, _now()),
                )

        await self._call(do)

    async def get_web_secret(self, key: str) -> str | None:
        raw = await self.get_web_setting(key)
        if not raw:
            return None
        return self._decrypt(raw, key)

    async def set_web_secret(self, key: str, value: str) -> None:
        await self.set_web_setting(key, self._encrypt(value))

    async def delete_web_setting(self, key: str) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM web_settings WHERE key = ?", (key,)
                )

        await self._call(do)

    # ---- web sessions ----------------------------------------------------

    async def create_web_session(self, token_hash: str, expires_at: int) -> None:
        """Persist a login session so it survives process restarts.

        Only the SHA-256 of the cookie token is stored so a leaked database
        copy cannot be replayed as a valid session cookie.
        """

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO web_sessions "
                    "(token_hash, created_at, expires_at) VALUES (?, ?, ?)",
                    (token_hash, _now(), int(expires_at)),
                )

        await self._call(do)

    async def get_web_session(
        self, token_hash: str, now: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT token_hash, created_at, expires_at FROM web_sessions "
                "WHERE token_hash = ? AND expires_at > ?",
                (token_hash, int(now)),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def delete_web_session(self, token_hash: str) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM web_sessions WHERE token_hash = ?",
                    (token_hash,),
                )

        await self._call(do)

    async def delete_expired_web_sessions(self, now: int) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM web_sessions WHERE expires_at <= ?",
                    (int(now),),
                )

        await self._call(do)
