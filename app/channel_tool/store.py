"""Local SQLite store for the multi-account channel tool.

Account/channel metadata and Telethon session strings live here.  The
database file is chmod 0600; legacy ``.session`` files are migrated into the
database on the next successful connect.  A single connection is used under
an asyncio lock and all blocking sqlite calls run in a worker thread.
"""

from __future__ import annotations

import asyncio
import random
import sqlite3
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import structlog

from app.channel_tool.money import advertising_refund_limit, money_str, to_money
from app.channel_tool.secrets import SecretBox

logger = structlog.get_logger(__name__)

_PORTAL_RECHARGE_ORDER_ID_FLOOR = 10000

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

CREATE TABLE IF NOT EXISTS telegram_login_exchanges (
    exchange_hash TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_telegram_login_exchanges_expiry
    ON telegram_login_exchanges (expires_at);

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
    post_key TEXT,
    post_batch TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_traffic_orders_next
    ON traffic_orders (status, next_run_at);

CREATE TABLE IF NOT EXISTS portal_users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_user_id INTEGER NOT NULL UNIQUE,
    username TEXT NOT NULL DEFAULT '',
    first_name TEXT NOT NULL DEFAULT '',
    last_name TEXT NOT NULL DEFAULT '',
    photo_url TEXT NOT NULL DEFAULT '',
    balance_ton TEXT NOT NULL DEFAULT '0',
    is_blocked INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    bot_started_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_portal_users_last_login
    ON portal_users (last_login_at);

CREATE TABLE IF NOT EXISTS portal_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_portal_sessions_expires
    ON portal_sessions (expires_at);

CREATE TABLE IF NOT EXISTS portal_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'channel',
    entity_id INTEGER NOT NULL DEFAULT 0,
    username TEXT NOT NULL DEFAULT '',
    photo_url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    target_channels TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS portal_user_links (
    user_id INTEGER NOT NULL,
    link_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, link_id)
);

CREATE INDEX IF NOT EXISTS idx_portal_user_links_link
    ON portal_user_links (link_id);

CREATE TABLE IF NOT EXISTS portal_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'portal',
    link_id INTEGER,
    link_title TEXT NOT NULL DEFAULT '',
    link_url TEXT NOT NULL DEFAULT '',
    ads_account_id TEXT NOT NULL DEFAULT '',
    ads_token_id INTEGER,
    ads_account_title TEXT NOT NULL DEFAULT '',
    ad_id INTEGER,
    copy_of_order_id INTEGER,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    promote_url TEXT NOT NULL DEFAULT '',
    target_type TEXT NOT NULL DEFAULT 'channels',
    target_config TEXT NOT NULL DEFAULT '{}',
    target_channels TEXT NOT NULL DEFAULT '',
    photo_asset_id INTEGER,
    photo_url TEXT NOT NULL DEFAULT '',
    cpm_input TEXT NOT NULL DEFAULT '0',
    budget_input TEXT NOT NULL DEFAULT '0',
    cpm_ordered TEXT NOT NULL DEFAULT '0',
    budget_ordered TEXT NOT NULL DEFAULT '0',
    status TEXT NOT NULL DEFAULT 'creating',
    upstream_status TEXT NOT NULL DEFAULT '',
    spent_budget TEXT NOT NULL DEFAULT '0',
    remaining_budget TEXT NOT NULL DEFAULT '0',
    views INTEGER NOT NULL DEFAULT 0,
    clicks INTEGER NOT NULL DEFAULT 0,
    opens INTEGER NOT NULL DEFAULT 0,
    decline_reason TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    shared_note TEXT NOT NULL DEFAULT '',
    pricing_factor TEXT NOT NULL DEFAULT '',
    transfer_price_ton TEXT NOT NULL DEFAULT '0',
    transfer_spent_ton TEXT NOT NULL DEFAULT '0',
    transfer_remaining_ton TEXT NOT NULL DEFAULT '0',
    platform_subsidy_ton TEXT NOT NULL DEFAULT '0',
    transferred_at TEXT,
    hold_after_review INTEGER NOT NULL DEFAULT 0,
    impression_frequency INTEGER,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_synced_at TEXT,
    deleted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_portal_orders_user
    ON portal_orders (user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_portal_orders_account
    ON portal_orders (ads_account_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_portal_orders_shared_ad
    ON portal_orders (ads_account_id, ad_id)
    WHERE source IN ('admin_share', 'admin_transfer')
      AND revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS admin_ad_targets (
    account_id TEXT NOT NULL,
    ad_id INTEGER NOT NULL,
    target_channels TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, ad_id)
);

CREATE TABLE IF NOT EXISTS portal_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    amount_ton TEXT NOT NULL,
    balance_after_ton TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    order_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_portal_transactions_user
    ON portal_transactions (user_id, created_at);

CREATE TABLE IF NOT EXISTS portal_budget_operations (
    order_id INTEGER PRIMARY KEY,
    operation_key TEXT NOT NULL UNIQUE,
    target_budget TEXT NOT NULL,
    upstream_delta TEXT NOT NULL,
    debit TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS portal_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    data BLOB NOT NULL,
    media_type TEXT NOT NULL,
    price_ton TEXT NOT NULL DEFAULT '0',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_portal_assets_user
    ON portal_assets (user_id, created_at);

CREATE TABLE IF NOT EXISTS portal_action_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    link_id INTEGER,
    order_id INTEGER,
    action TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_portal_action_events_user
    ON portal_action_events (user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_portal_action_events_order
    ON portal_action_events (order_id, created_at);

CREATE TABLE IF NOT EXISTS portal_recharge_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    price_usdt TEXT NOT NULL,
    rate_ton_per_usdt TEXT NOT NULL,
    markup_percent TEXT NOT NULL DEFAULT '0.5',
    source TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS portal_recharge_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    wallet_address TEXT NOT NULL,
    base_amount_usdt TEXT NOT NULL,
    pay_amount_usdt TEXT NOT NULL,
    rate_ton_per_usdt TEXT NOT NULL,
    market_price_usdt TEXT NOT NULL DEFAULT '',
    markup_percent TEXT NOT NULL DEFAULT '',
    ton_amount TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    txid TEXT UNIQUE,
    from_address TEXT NOT NULL DEFAULT '',
    paid_at TEXT,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_portal_recharge_orders_user
    ON portal_recharge_orders (user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_portal_recharge_orders_status
    ON portal_recharge_orders (status, expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_portal_recharge_orders_pending_amount
    ON portal_recharge_orders (pay_amount_usdt)
    WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_portal_recharge_wallet_amount
    ON portal_recharge_orders (wallet_address, pay_amount_usdt);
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


class InsufficientPortalBalance(StoreError):
    """The user portal wallet does not have enough TON for this operation."""

    def __init__(self, balance: object = "0", required: object = "0") -> None:
        self.balance = to_money(balance)
        self.required = to_money(required)
        super().__init__(
            f"余额不足：当前 {money_str(self.balance)} TON，"
            f"需要 {money_str(self.required)} TON"
        )


class PortalLinkAdLimitExceeded(StoreError):
    """A user already has the maximum number of ads on a promotion link."""

    def __init__(self, limit: int, count: int = 0) -> None:
        self.limit = int(limit)
        self.count = int(count)
        super().__init__(
            f"promotion link ad limit reached ({self.count}/{self.limit})"
        )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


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


def _migrate_portal_recharge_order_ids(conn: sqlite3.Connection) -> None:
    """Renumber legacy recharge orders (IDs below 10001) from 10001 onward."""
    rows = conn.execute(
        "SELECT id FROM portal_recharge_orders WHERE id < ? ORDER BY id",
        (_PORTAL_RECHARGE_ORDER_ID_FLOOR + 1,),
    ).fetchall()
    if not rows:
        return
    used = {
        int(row["id"])
        for row in conn.execute(
            "SELECT id FROM portal_recharge_orders WHERE id >= ?",
            (_PORTAL_RECHARGE_ORDER_ID_FLOOR + 1,),
        )
    }
    next_id = _PORTAL_RECHARGE_ORDER_ID_FLOOR + 1
    for row in rows:
        old_id = int(row["id"])
        while next_id in used:
            next_id += 1
        if old_id != next_id:
            conn.execute(
                "UPDATE portal_recharge_orders SET id = ? WHERE id = ?",
                (next_id, old_id),
            )
            old_marker = f"（订单 #{old_id}）"
            new_marker = f"（订单 #{next_id}）"
            conn.execute(
                "UPDATE portal_transactions SET description = replace("
                "description, ?, ?) WHERE kind = 'recharge' AND description LIKE ?",
                (old_marker, new_marker, f"%{old_marker}%"),
            )
        used.add(next_id)
        next_id += 1


def _ensure_portal_recharge_order_sequence(conn: sqlite3.Connection) -> None:
    """Keep newly generated recharge order IDs starting from 10001.

    Existing order IDs are never rewritten; the AUTOINCREMENT counter is only
    raised so the next generated ID is at least 10001.
    """
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS max_id FROM portal_recharge_orders"
    ).fetchone()
    max_id = int(row["max_id"] or 0) if row is not None else 0
    target = max(max_id, _PORTAL_RECHARGE_ORDER_ID_FLOOR)
    seq_row = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'portal_recharge_orders'"
    ).fetchone()
    if seq_row is None:
        conn.execute(
            "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
            ("portal_recharge_orders", target),
        )
    elif int(seq_row["seq"] or 0) < target:
        conn.execute(
            "UPDATE sqlite_sequence SET seq = ? WHERE name = ?",
            (target, "portal_recharge_orders"),
        )


def _portal_link_ad_count(
    conn: sqlite3.Connection,
    *,
    user_id: int,
    link_id: int,
    exclude_order_id: int | None = None,
) -> int:
    """Count a user's non-deleted ads for one promotion link."""
    sql = (
        "SELECT COUNT(*) AS total FROM portal_orders "
        "WHERE user_id = ? AND link_id = ? "
        "AND status NOT IN ('deleted', 'failed', 'revoked') "
        "AND deleted_at IS NULL"
    )
    params: list[Any] = [int(user_id), int(link_id)]
    if exclude_order_id:
        sql += " AND id <> ?"
        params.append(int(exclude_order_id))
    row = conn.execute(sql, tuple(params)).fetchone()
    return int(row["total"] or 0) if row else 0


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
        _ensure_columns(
            conn,
            "portal_links",
            (
                ("entity_id", "INTEGER NOT NULL DEFAULT 0"),
                ("username", "TEXT NOT NULL DEFAULT ''"),
                ("photo_url", "TEXT NOT NULL DEFAULT ''"),
                ("source", "TEXT NOT NULL DEFAULT ''"),
            ),
        )
        _ensure_columns(
            conn,
            "portal_users",
            (("bot_started_at", "TEXT"),),
        )
        _ensure_columns(
            conn,
            "portal_orders",
            (
                ("copy_of_order_id", "INTEGER"),
                ("pricing_factor", "TEXT NOT NULL DEFAULT ''"),
                ("transfer_price_ton", "TEXT NOT NULL DEFAULT '0'"),
                ("transfer_spent_ton", "TEXT NOT NULL DEFAULT '0'"),
                ("transfer_remaining_ton", "TEXT NOT NULL DEFAULT '0'"),
                ("platform_subsidy_ton", "TEXT NOT NULL DEFAULT '0'"),
                ("transferred_at", "TEXT"),
                ("hold_after_review", "INTEGER NOT NULL DEFAULT 0"),
                ("impression_frequency", "INTEGER"),
                ("target_type", "TEXT NOT NULL DEFAULT 'channels'"),
                ("target_config", "TEXT NOT NULL DEFAULT '{}'"),
                ("version", "INTEGER NOT NULL DEFAULT 0"),
                ("sync_attempt_at", "TEXT"),
                ("delete_state", "TEXT NOT NULL DEFAULT ''"),
                ("delete_returned_budget", "TEXT NOT NULL DEFAULT '0'"),
                ("delete_attempt_budget", "TEXT"),
                ("request_key", "TEXT"),
                ("last_budget_operation_key", "TEXT"),
                ("last_budget_debit", "TEXT"),
            ),
        )
        _ensure_columns(
            conn,
            "portal_action_events",
            (("link_id", "INTEGER"),),
        )
        _ensure_columns(
            conn,
            "traffic_orders",
            (
                ("post_key", "TEXT"),
                ("post_batch", "TEXT"),
            ),
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_traffic_orders_post_key "
            "ON traffic_orders (post_key)"
        )
        _ensure_columns(conn, "portal_recharge_orders", (("chain_txid", "TEXT"),))
        _migrate_portal_recharge_order_ids(conn)
        _ensure_portal_recharge_order_sequence(conn)
        _ensure_columns(conn, "web_sessions", (("actor", "TEXT NOT NULL DEFAULT ''"),))
        _ensure_columns(conn, "portal_transactions", (("actor", "TEXT NOT NULL DEFAULT ''"),))
        _ensure_columns(conn, "portal_budget_operations", (("created_at", "TEXT"),))
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_portal_order_request_key "
            "ON portal_orders (user_id, request_key) WHERE request_key IS NOT NULL"
        )
        conn.execute(
            "UPDATE portal_orders SET request_key = NULL WHERE request_key IS NOT NULL "
            "AND status = 'failed' AND deleted_at IS NOT NULL AND ad_id IS NULL"
        )
        conn.execute(
            "DELETE FROM portal_action_events WHERE action = 'create' AND order_id IN ("
            "SELECT id FROM portal_orders WHERE status = 'failed' AND deleted_at IS NOT NULL "
            "AND upstream_status = 'rejected' AND ad_id IS NULL)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_portal_recharge_chain_txid "
            "ON portal_recharge_orders (chain_txid)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_portal_action_events_user_link "
            "ON portal_action_events (user_id, link_id, created_at)"
        )
        # Backfill link_id for events recorded before limits moved to links.
        conn.execute(
            "UPDATE portal_action_events SET link_id = ("
            "SELECT portal_orders.link_id FROM portal_orders "
            "WHERE portal_orders.id = portal_action_events.order_id"
            ") WHERE link_id IS NULL AND order_id IS NOT NULL"
        )
        # The old index only covered admin_share; recreate it so a transferred
        # ad cannot also be shared (or transferred twice).
        conn.execute("DROP INDEX IF EXISTS idx_portal_orders_shared_ad")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_portal_orders_shared_ad "
            "ON portal_orders (ads_account_id, ad_id) "
            "WHERE source IN ('admin_share', 'admin_transfer') "
            "AND revoked_at IS NULL"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_portal_links_entity "
            "ON portal_links (kind, entity_id) WHERE entity_id > 0"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_portal_links_username "
            "ON portal_links (username)"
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

            worker = asyncio.create_task(asyncio.to_thread(run))
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                # Keep the connection lock until the transaction has finished in its thread.
                with suppress(Exception):
                    await worker
                raise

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

    async def find_channel_by_username(
        self, username: str
    ) -> dict[str, Any] | None:
        """Look up a locally known channel by its public @username."""

        clean = (username or "").strip().lstrip("@").lower()
        if not clean:
            return None

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM channels WHERE lower(username) = ? "
                "ORDER BY COALESCE(about_updated_at, updated_at) DESC LIMIT 1",
                (clean,),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def cache_channel(
        self,
        *,
        channel_id: int,
        title: str,
        username: str,
        kind: str = "channel",
        source: str = "portal",
    ) -> None:
        """Remember a channel resolved through Ads API or Telegram.

        The row intentionally has no ``channel_accounts`` membership, so it
        does not appear in the channel-management list; it only serves as a
        reusable local profile for promotion links and target channels.
        """
        clean_username = (username or "").strip().lstrip("@")
        now = _now()

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO channels (
                        channel_id, title, username, kind, creator_session,
                        creator_source, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?)
                    ON CONFLICT(channel_id) DO UPDATE SET
                        title = CASE
                            WHEN excluded.title <> '' THEN excluded.title
                            ELSE channels.title
                        END,
                        username = CASE
                            WHEN excluded.username <> '' THEN excluded.username
                            ELSE channels.username
                        END,
                        kind = CASE
                            WHEN excluded.kind <> '' THEN excluded.kind
                            ELSE channels.kind
                        END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        int(channel_id),
                        title or clean_username or str(channel_id),
                        clean_username or None,
                        kind or "channel",
                        source or "portal",
                        now,
                        now,
                    ),
                )

        await self._call(do)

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

    async def find_managed_bot_by_username(
        self, username: str
    ) -> dict[str, Any] | None:
        clean = (username or "").strip().lstrip("@").lower()
        if not clean:
            return None

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM managed_bots WHERE lower(username) = ? "
                "ORDER BY updated_at DESC LIMIT 1",
                (clean,),
            ).fetchone()
            return self._decrypt_item(dict(row)) if row else None

        return await self._call(do)

    async def get_managed_bot_row_id(self, bot_id: int) -> int | None:
        if int(bot_id or 0) <= 0:
            return None

        def do() -> int | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT id FROM managed_bots WHERE bot_id = ? LIMIT 1",
                (int(bot_id),),
            ).fetchone()
            return int(row["id"]) if row else None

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

    async def update_ads_token(
        self,
        token_row_id: int,
        *,
        token: str | None = None,
        label: str | None = None,
        account_id: str | None = None,
        account_title: str | None = None,
        currency: str | None = None,
    ) -> dict[str, Any] | None:
        updates: dict[str, Any] = {
            "last_error": None,
            "updated_at": _now(),
        }
        if token is not None:
            updates["token"] = self._encrypt(token)
            updates["last_checked_at"] = _now()
        if label is not None:
            updates["label"] = label
        if account_id is not None:
            updates["account_id"] = account_id
        if account_title is not None:
            updates["account_title"] = account_title
        if currency is not None:
            updates["currency"] = currency

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            assignments = ", ".join(f"{key} = ?" for key in updates)
            values = list(updates.values())
            values.append(int(token_row_id))
            with self._conn:
                self._conn.execute(
                    f"UPDATE ads_tokens SET {assignments} WHERE id = ?",
                    tuple(values),
                )
                row = self._conn.execute(
                    "SELECT * FROM ads_tokens WHERE id = ?",
                    (int(token_row_id),),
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

    async def list_traffic_orders_matching(
        self, needles: list[str]
    ) -> list[dict[str, Any]]:
        clean = [str(value).strip().lower() for value in needles if str(value).strip()]
        if not clean:
            return []

        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            clauses = " OR ".join(
                "instr(lower(o.target_link), ?) > 0" for _ in clean
            )
            rows = self._conn.execute(
                "SELECT o.*, t.name AS site_name "
                "FROM traffic_orders o "
                "LEFT JOIN traffic_sites t ON t.id = o.site_id "
                f"WHERE {clauses} "
                "ORDER BY o.created_at DESC, o.id DESC",
                tuple(clean),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def list_traffic_orders_for_posts(
        self,
        *,
        post_keys: list[str],
        needles: list[str],
    ) -> list[dict[str, Any]]:
        clean_keys = [
            str(value).strip()
            for value in post_keys
            if str(value).strip()
        ]
        clean_needles = [
            str(value).strip().lower()
            for value in needles
            if str(value).strip()
        ]
        if not clean_keys and not clean_needles:
            return []

        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            clauses: list[str] = []
            params: list[str] = []
            if clean_keys:
                placeholders = ", ".join("?" for _ in clean_keys)
                clauses.append(f"o.post_key IN ({placeholders})")
                params.extend(clean_keys)
            for needle in clean_needles:
                clauses.append("instr(lower(o.target_link), ?) > 0")
                params.append(needle)
            rows = self._conn.execute(
                "SELECT o.*, t.name AS site_name "
                "FROM traffic_orders o "
                "LEFT JOIN traffic_sites t ON t.id = o.site_id "
                f"WHERE {' OR '.join(clauses)} "
                "ORDER BY o.created_at DESC, o.id DESC",
                tuple(params),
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
                "post_key": fields.get("post_key"),
                "post_batch": fields.get("post_batch"),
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

    async def create_web_session(
        self, token_hash: str, expires_at: int, *, actor: str = "",
    ) -> None:
        """Persist a login session so it survives process restarts.

        Only the SHA-256 of the cookie token is stored so a leaked database
        copy cannot be replayed as a valid session cookie.
        """

        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO web_sessions "
                    "(token_hash, created_at, expires_at, actor) VALUES (?, ?, ?, ?)",
                    (token_hash, _now(), int(expires_at), actor),
                )

        await self._call(do)

    async def get_web_session(
        self, token_hash: str, now: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT token_hash, created_at, expires_at, actor FROM web_sessions "
                "WHERE token_hash = ? AND expires_at > ?",
                (token_hash, int(now)),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def consume_telegram_login(
        self, state_hash: str, payload_hash: str, expires_at: int, now: int,
    ) -> bool:
        def do() -> bool:
            conn = self._conn
            assert conn is not None
            with conn:
                conn.execute("DELETE FROM telegram_login_exchanges WHERE expires_at <= ?", (now,))
                existing = conn.execute(
                    "SELECT 1 FROM telegram_login_exchanges WHERE exchange_hash IN (?, ?)",
                    (state_hash, payload_hash),
                ).fetchone()
                if existing is not None:
                    return False
                conn.executemany(
                    "INSERT INTO telegram_login_exchanges VALUES (?, ?)",
                    ((key, expires_at) for key in {state_hash, payload_hash}),
                )
            return True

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

    # ---- portal users ----------------------------------------------------

    @staticmethod
    def _portal_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    async def upsert_portal_user(
        self,
        *,
        tg_user_id: int,
        username: str = "",
        first_name: str = "",
        last_name: str = "",
        photo_url: str = "",
    ) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            assert self._conn is not None
            now = _now()
            with self._conn:
                row = self._conn.execute(
                    "SELECT id FROM portal_users WHERE tg_user_id = ?",
                    (int(tg_user_id),),
                ).fetchone()
                if row is None:
                    cursor = self._conn.execute(
                        "INSERT INTO portal_users ("
                        "tg_user_id, username, first_name, last_name, photo_url, "
                        "balance_ton, created_at, updated_at, last_login_at"
                        ") VALUES (?, ?, ?, ?, ?, '0', ?, ?, ?)",
                        (
                            int(tg_user_id),
                            username.strip(),
                            first_name.strip(),
                            last_name.strip(),
                            photo_url.strip(),
                            now,
                            now,
                            now,
                        ),
                    )
                    user_id = int(cursor.lastrowid or 0)
                else:
                    user_id = int(row["id"])
                    self._conn.execute(
                        "UPDATE portal_users SET username = ?, first_name = ?, "
                        "last_name = ?, photo_url = ?, updated_at = ?, "
                        "last_login_at = ? WHERE id = ?",
                        (
                            username.strip(),
                            first_name.strip(),
                            last_name.strip(),
                            photo_url.strip(),
                            now,
                            now,
                            user_id,
                        ),
                    )
                updated = self._conn.execute(
                    "SELECT * FROM portal_users WHERE id = ?", (user_id,)
                ).fetchone()
                assert updated is not None
                return dict(updated)

        return await self._call(do)

    async def get_portal_user(self, user_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_users WHERE id = ?", (int(user_id),)
            ).fetchone()
            return self._portal_user(row)

        return await self._call(do)

    async def get_portal_user_by_tg_id(
        self, tg_user_id: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_users WHERE tg_user_id = ?",
                (int(tg_user_id),),
            ).fetchone()
            return self._portal_user(row)

        return await self._call(do)

    async def mark_portal_user_bot_started(
        self, tg_user_id: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            now = _now()
            with self._conn:
                self._conn.execute(
                    "UPDATE portal_users SET "
                    "bot_started_at = COALESCE(bot_started_at, ?), "
                    "updated_at = ? WHERE tg_user_id = ?",
                    (now, now, int(tg_user_id)),
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_users WHERE tg_user_id = ?",
                    (int(tg_user_id),),
                ).fetchone()
                return self._portal_user(row)

        return await self._call(do)

    async def list_portal_users(self) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT u.*, "
                "(SELECT COUNT(*) FROM portal_orders o WHERE o.user_id = u.id) "
                "AS order_count FROM portal_users u "
                "ORDER BY COALESCE(u.last_login_at, '') DESC, u.id DESC"
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def set_portal_user_blocked(
        self, user_id: int, blocked: bool
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "UPDATE portal_users SET is_blocked = ?, updated_at = ? "
                    "WHERE id = ?",
                    (1 if blocked else 0, _now(), int(user_id)),
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_users WHERE id = ?", (int(user_id),)
                ).fetchone()
                return self._portal_user(row)

        return await self._call(do)

    @staticmethod
    def _adjust_portal_balance_tx(
        conn: sqlite3.Connection,
        *,
        user_id: int,
        amount: Decimal,
        kind: str,
        description: str,
        order_id: int | None = None,
        allow_negative: bool = False,
        actor: str = "",
    ) -> tuple[Decimal, dict[str, Any]]:
        row = conn.execute(
            "SELECT balance_ton FROM portal_users WHERE id = ?",
            (int(user_id),),
        ).fetchone()
        if row is None:
            raise StoreError("portal user not found")
        balance = to_money(row["balance_ton"])
        new_balance = to_money(balance + amount)
        if new_balance < 0 and not allow_negative:
            raise InsufficientPortalBalance(balance, -amount)
        now = _now()
        conn.execute(
            "UPDATE portal_users SET balance_ton = ?, updated_at = ? WHERE id = ?",
            (money_str(new_balance), now, int(user_id)),
        )
        cursor = conn.execute(
            "INSERT INTO portal_transactions ("
            "user_id, kind, amount_ton, balance_after_ton, description, "
            "order_id, created_at, actor"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(user_id),
                kind,
                money_str(amount),
                money_str(new_balance),
                description[:500],
                order_id,
                now,
                actor,
            ),
        )
        transaction = {
            "id": int(cursor.lastrowid or 0),
            "user_id": int(user_id),
            "kind": kind,
            "amount_ton": money_str(amount),
            "balance_after_ton": money_str(new_balance),
            "description": description[:500],
            "order_id": order_id,
            "created_at": now,
            "actor": actor,
        }
        return new_balance, transaction

    async def adjust_portal_balance(
        self,
        user_id: int,
        amount: object,
        *,
        kind: str,
        description: str,
        allow_negative: bool = False,
        actor: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Atomically change a user's TON balance and write the ledger row."""
        parsed = to_money(amount)
        if parsed == 0:
            raise StoreError("amount must not be zero")

        def do() -> tuple[dict[str, Any], dict[str, Any]]:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                _, transaction = self._adjust_portal_balance_tx(
                    self._conn,
                    user_id=int(user_id),
                    amount=parsed,
                    kind=kind,
                    description=description,
                    allow_negative=allow_negative,
                    actor=actor,
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_users WHERE id = ?", (int(user_id),)
                ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            if row is None:
                raise StoreError("portal user not found")
            return dict(row), transaction

        return await self._call(do)

    async def list_portal_transactions(
        self,
        user_id: int,
        *,
        limit: int = 100,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            where = "user_id = ?"
            params: list[Any] = [int(user_id)]
            if since:
                where += " AND created_at >= ?"
                params.append(since)
            params.append(int(limit))
            rows = self._conn.execute(
                "SELECT * FROM portal_transactions WHERE "
                f"{where} ORDER BY id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    # ---- USDT auto recharge ----------------------------------------------

    async def save_portal_recharge_rate(
        self,
        *,
        price_usdt: str,
        rate_ton_per_usdt: str,
        markup_percent: str,
        source: str,
        fetched_at: str | None = None,
    ) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            assert self._conn is not None
            fetched = fetched_at or _now()
            with self._conn:
                cursor = self._conn.execute(
                    "INSERT INTO portal_recharge_rates ("
                    "price_usdt, rate_ton_per_usdt, markup_percent, "
                    "source, fetched_at"
                    ") VALUES (?, ?, ?, ?, ?)",
                    (
                        price_usdt,
                        rate_ton_per_usdt,
                        markup_percent,
                        source[:64],
                        fetched,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_recharge_rates WHERE id = ?",
                    (int(cursor.lastrowid or 0),),
                ).fetchone()
                assert row is not None
                return dict(row)

        return await self._call(do)

    async def get_latest_portal_recharge_rate(
        self,
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_recharge_rates "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row is not None else None

        return await self._call(do)

    async def create_portal_recharge_order(
        self,
        *,
        user_id: int,
        base_amount_usdt: str,
        rate_ton_per_usdt: str,
        market_price_usdt: str,
        markup_percent: str,
        ton_amount: str,
        wallets: list[str],
        ttl_minutes: int,
        amount_decimals: int = 2,
        now: str | None = None,
    ) -> dict[str, Any]:
        if not wallets:
            raise StoreError("no recharge wallet configured")

        def do() -> dict[str, Any]:
            assert self._conn is not None
            now_iso = now or _now()
            now_dt = datetime.fromisoformat(now_iso)
            if now_dt.tzinfo is None:
                now_dt = now_dt.replace(tzinfo=UTC)
            expires_at = (now_dt + timedelta(minutes=ttl_minutes)).isoformat(
                timespec="seconds"
            )
            base = Decimal(base_amount_usdt)
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "UPDATE portal_recharge_orders SET status = 'expired', "
                    "updated_at = ? WHERE status = 'pending' "
                    "AND expires_at <= ?",
                    (now_iso, now_iso),
                )
                existing = self._conn.execute(
                    "SELECT * FROM portal_recharge_orders "
                    "WHERE user_id = ? AND base_amount_usdt = ? "
                    "AND status = 'pending' AND expires_at > ? "
                    "ORDER BY id DESC LIMIT 1",
                    (int(user_id), base_amount_usdt, now_iso),
                ).fetchone()
                if existing is not None:
                    # Selecting the same amount again refreshes the pending
                    # order's expiry window while keeping its locked quote,
                    # wallet and unique pay amount.
                    self._conn.execute(
                        "UPDATE portal_recharge_orders SET expires_at = ?, "
                        "updated_at = ? WHERE id = ? AND status = 'pending'",
                        (expires_at, now_iso, int(existing["id"])),
                    )
                    refreshed = self._conn.execute(
                        "SELECT * FROM portal_recharge_orders WHERE id = ?",
                        (int(existing["id"]),),
                    ).fetchone()
                    self._conn.commit()
                    assert refreshed is not None
                    return dict(refreshed)

                count_row = self._conn.execute(
                    "SELECT COUNT(*) AS total FROM portal_recharge_orders "
                    "WHERE user_id = ?",
                    (int(user_id),),
                ).fetchone()
                wallet = wallets[int(count_row["total"]) % len(wallets)]

                pay_amount: str | None = None
                for decimals in range(max(amount_decimals, 1), 7):
                    scale_int = 10**decimals
                    step = Decimal(1) / Decimal(scale_int)
                    for _ in range(200):
                        suffix = (
                            Decimal(random.randint(1, scale_int - 1))
                            / Decimal(scale_int)
                        )
                        candidate = (base + suffix).quantize(step)
                        candidate_text = _decimal_text(candidate)
                        conflict = self._conn.execute(
                            "SELECT 1 FROM portal_recharge_orders "
                            "WHERE pay_amount_usdt = ? AND "
                            "(wallet_address = ? OR status = 'pending') LIMIT 1",
                            (candidate_text, wallet),
                        ).fetchone()
                        if conflict is None:
                            pay_amount = candidate_text
                            break
                    if pay_amount is not None:
                        break
                if pay_amount is None:
                    raise StoreError("生成唯一支付金额失败，请稍后重试")

                cursor = self._conn.execute(
                    "INSERT INTO portal_recharge_orders ("
                    "user_id, wallet_address, base_amount_usdt, "
                    "pay_amount_usdt, rate_ton_per_usdt, market_price_usdt, "
                    "markup_percent, ton_amount, status, expires_at, "
                    "created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                    (
                        int(user_id),
                        wallet,
                        base_amount_usdt,
                        pay_amount,
                        rate_ton_per_usdt,
                        market_price_usdt,
                        markup_percent,
                        ton_amount,
                        expires_at,
                        now_iso,
                        now_iso,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_recharge_orders WHERE id = ?",
                    (int(cursor.lastrowid or 0),),
                ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            assert row is not None
            return dict(row)

        return await self._call(do)

    async def list_portal_recharge_orders(
        self, user_id: int, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT * FROM portal_recharge_orders WHERE user_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (int(user_id), int(limit)),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def get_portal_recharge_order(
        self, order_id: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_recharge_orders WHERE id = ?",
                (int(order_id),),
            ).fetchone()
            return dict(row) if row is not None else None

        return await self._call(do)

    async def list_pending_portal_recharge_orders(
        self, *, confirmed_since: str | None = None,
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT * FROM portal_recharge_orders "
                "WHERE status = 'pending' OR "
                "(status = 'expired' AND expires_at >= ?) ORDER BY id ASC",
                (confirmed_since,),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def expire_portal_recharge_orders(
        self, now: str | None = None
    ) -> int:
        def do() -> int:
            assert self._conn is not None
            now_iso = now or _now()
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE portal_recharge_orders SET status = 'expired', "
                    "updated_at = ? WHERE status = 'pending' "
                    "AND expires_at <= ?",
                    (now_iso, now_iso),
                )
                return int(cursor.rowcount or 0)

        return await self._call(do)

    async def settle_portal_recharge_order(
        self,
        order_id: int,
        *,
        txid: str,
        event_index: int | None = None,
        from_address: str = "",
        paid_at: str | None = None,
    ) -> tuple[
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, Any] | None,
    ]:
        """Mark a pending order paid and credit TON exactly once."""

        def do() -> tuple[
            dict[str, Any] | None,
            dict[str, Any] | None,
            dict[str, Any] | None,
        ]:
            assert self._conn is not None
            now = _now()
            paid_iso = paid_at or now
            paid_time = datetime.fromisoformat(paid_iso)
            event_key = txid if event_index is None else f"{txid}:{event_index}"
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT * FROM portal_recharge_orders WHERE id = ?",
                    (int(order_id),),
                ).fetchone()
                if row is None or str(row["status"]) not in {"pending", "expired"}:
                    self._conn.rollback()
                    return None, None, None
                if not (
                    datetime.fromisoformat(row["created_at"]) <= paid_time
                    < datetime.fromisoformat(row["expires_at"])
                ):
                    self._conn.rollback()
                    return None, None, None
                if self._conn.execute(
                    "SELECT 1 FROM portal_recharge_orders WHERE id <> ? "
                    "AND wallet_address = ? AND pay_amount_usdt = ? "
                    "AND created_at <= ? AND expires_at > ? LIMIT 1",
                    (order_id, row["wallet_address"], row["pay_amount_usdt"], paid_iso, paid_iso),
                ).fetchone():
                    self._conn.rollback()
                    return None, None, None
                duplicate = self._conn.execute(
                    "SELECT 1 FROM portal_recharge_orders "
                    "WHERE (txid IN (?, ?) OR (? IS NULL AND chain_txid = ?)) "
                    "AND id <> ? LIMIT 1",
                    (txid, event_key, event_index, txid, int(order_id)),
                ).fetchone()
                if duplicate is not None:
                    self._conn.rollback()
                    return None, None, None
                cursor = self._conn.execute(
                    "UPDATE portal_recharge_orders SET status = 'paid', "
                    "txid = ?, chain_txid = ?, from_address = ?, paid_at = ?, updated_at = ? "
                    "WHERE id = ? AND status IN ('pending', 'expired')",
                    (
                        event_key,
                        txid,
                        from_address[:128],
                        paid_iso,
                        now,
                        int(order_id),
                    ),
                )
                if cursor.rowcount != 1:
                    self._conn.rollback()
                    return None, None, None
                order_row = self._conn.execute(
                    "SELECT * FROM portal_recharge_orders WHERE id = ?",
                    (int(order_id),),
                ).fetchone()
                assert order_row is not None
                _, transaction = self._adjust_portal_balance_tx(
                    self._conn,
                    user_id=int(order_row["user_id"]),
                    amount=to_money(order_row["ton_amount"]),
                    kind="recharge",
                    description=(
                        f"USDT 充值 {order_row['base_amount_usdt']} USDT"
                        f"（订单 #{int(order_id)}）"
                    ),
                )
                user_row = self._conn.execute(
                    "SELECT * FROM portal_users WHERE id = ?",
                    (int(order_row["user_id"]),),
                ).fetchone()
                self._conn.commit()
                return (
                    dict(order_row),
                    transaction,
                    dict(user_row) if user_row is not None else None,
                )
            except Exception:
                self._conn.rollback()
                raise

        return await self._call(do)

    # ---- portal action rate limits ---------------------------------------

    async def count_portal_link_ads(
        self,
        user_id: int,
        link_id: int,
        *,
        exclude_order_id: int | None = None,
    ) -> int:
        def do() -> int:
            assert self._conn is not None
            return _portal_link_ad_count(
                self._conn,
                user_id=int(user_id),
                link_id=int(link_id),
                exclude_order_id=exclude_order_id,
            )

        return await self._call(do)

    async def reserve_portal_action(
        self,
        *,
        user_id: int,
        link_id: int | None = None,
        action: str,
        order_id: int | None = None,
        cooldown_seconds: int = 0,
        limit_24h: int = 0,
    ) -> tuple[dict[str, Any] | None, str | None, int]:
        """Reserve a portal action slot, enforcing per-(user, link) limits.

        Cooldowns and the rolling 24h quota are scoped to ``user_id`` and the
        promotion link (``link_id``): a user with several links gets one quota
        per link, and different users promoting the same link do not share a
        quota.  When an older order has no link, the scope falls back to the
        order (or user for creation).

        Returns ``(event_row, deny_reason, wait_seconds)``.  ``deny_reason`` is
        ``"cooldown"`` or ``"limit"`` when the action is refused.  The caller
        must delete the returned event with :meth:`release_portal_action` if
        the upstream operation fails.
        """

        def do() -> tuple[dict[str, Any] | None, str | None, int]:
            assert self._conn is not None
            now = datetime.now(UTC)
            now_iso = now.isoformat(timespec="seconds")
            user_key = int(user_id)
            link_key = int(link_id or 0)
            order_key = int(order_id or 0)
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if limit_24h > 0:
                    since = (now - timedelta(hours=24)).isoformat(
                        timespec="seconds"
                    )
                    if link_key > 0:
                        scope_sql = "user_id = ? AND link_id = ?"
                        scope_params: tuple[Any, ...] = (user_key, link_key)
                    elif order_key > 0:
                        scope_sql = "user_id = ? AND order_id = ?"
                        scope_params = (user_key, order_key)
                    else:
                        scope_sql = "user_id = ?"
                        scope_params = (user_key,)
                    row = self._conn.execute(
                        "SELECT COUNT(*) AS total, MIN(created_at) AS oldest "
                        f"FROM portal_action_events WHERE {scope_sql} "
                        "AND created_at >= ? "
                        "AND action IN ('create', 'submit')",
                        (*scope_params, since),
                    ).fetchone()
                    total = int(row["total"] or 0) if row else 0
                    if total >= limit_24h:
                        wait = 24 * 3600
                        oldest = str(row["oldest"] or "") if row else ""
                        if oldest:
                            try:
                                next_at = datetime.fromisoformat(oldest) + (
                                    timedelta(hours=24)
                                )
                                wait = max(
                                    1,
                                    int((next_at - now).total_seconds()),
                                )
                            except ValueError:
                                pass
                        self._conn.rollback()
                        return None, "limit", wait
                if cooldown_seconds > 0:
                    if action == "create":
                        if link_key > 0:
                            scope_sql = "user_id = ? AND link_id = ?"
                            scope_params = (user_key, link_key)
                        else:
                            scope_sql = "user_id = ?"
                            scope_params = (user_key,)
                        row = self._conn.execute(
                            "SELECT created_at FROM portal_action_events "
                            f"WHERE {scope_sql} AND action = 'create' "
                            "ORDER BY created_at DESC LIMIT 1",
                            scope_params,
                        ).fetchone()
                    elif action == "submit":
                        if link_key > 0:
                            scope_sql = "user_id = ? AND link_id = ?"
                            scope_params = (user_key, link_key)
                        else:
                            scope_sql = "user_id = ? AND order_id = ?"
                            scope_params = (user_key, order_key)
                        row = self._conn.execute(
                            "SELECT created_at FROM portal_action_events "
                            f"WHERE {scope_sql} "
                            "AND action IN ('create', 'submit') "
                            "ORDER BY created_at DESC LIMIT 1",
                            scope_params,
                        ).fetchone()
                    else:
                        if link_key > 0:
                            scope_sql = "user_id = ? AND link_id = ?"
                            scope_params = (user_key, link_key)
                        else:
                            scope_sql = "user_id = ? AND order_id = ?"
                            scope_params = (user_key, order_key)
                        row = self._conn.execute(
                            "SELECT created_at FROM portal_action_events "
                            f"WHERE {scope_sql} AND action = ? "
                            "ORDER BY created_at DESC LIMIT 1",
                            (*scope_params, action),
                        ).fetchone()
                    if row:
                        try:
                            last = datetime.fromisoformat(
                                str(row["created_at"])
                            )
                        except ValueError:
                            last = None
                        if last is not None:
                            elapsed = (now - last).total_seconds()
                            if elapsed < cooldown_seconds:
                                wait = max(
                                    1,
                                    int(cooldown_seconds - elapsed) + 1,
                                )
                                self._conn.rollback()
                                return None, "cooldown", wait
                cursor = self._conn.execute(
                    "INSERT INTO portal_action_events "
                    "(user_id, link_id, order_id, action, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        int(user_id),
                        link_key if link_key > 0 else None,
                        order_key if order_key > 0 else None,
                        action,
                        now_iso,
                    ),
                )
                event_id = int(cursor.lastrowid or 0)
                event = self._conn.execute(
                    "SELECT * FROM portal_action_events WHERE id = ?",
                    (event_id,),
                ).fetchone()
                self._conn.commit()
                return (dict(event) if event else None), None, 0
            except Exception:
                self._conn.rollback()
                raise

        return await self._call(do)

    async def release_portal_action(self, event_id: int) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM portal_action_events WHERE id = ?",
                    (int(event_id),),
                )

        await self._call(do)

    # ---- portal promotion links -----------------------------------------

    async def create_portal_link(
        self,
        *,
        title: str,
        url: str,
        kind: str,
        entity_id: int = 0,
        username: str = "",
        photo_url: str = "",
        description: str = "",
        target_channels: str = "",
        is_active: bool = True,
        source: str = "",
    ) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            assert self._conn is not None
            now = _now()
            with self._conn:
                cursor = self._conn.execute(
                    "INSERT INTO portal_links ("
                    "title, url, kind, entity_id, username, photo_url, "
                    "description, target_channels, is_active, source, "
                    "created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        title,
                        url,
                        kind,
                        int(entity_id or 0),
                        (username or "").strip().lstrip("@"),
                        photo_url,
                        description,
                        target_channels,
                        1 if is_active else 0,
                        source,
                        now,
                        now,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_links WHERE id = ?",
                    (int(cursor.lastrowid or 0),),
                ).fetchone()
                assert row is not None
                return dict(row)

        return await self._call(do)

    async def update_portal_link(
        self, link_id: int, **fields: Any
    ) -> dict[str, Any] | None:
        allowed = {
            "title",
            "url",
            "kind",
            "username",
            "photo_url",
            "source",
            "description",
            "target_channels",
            "is_active",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return await self.get_portal_link(link_id)

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            if "is_active" in updates:
                updates["is_active"] = 1 if updates["is_active"] else 0
            assignments = ", ".join(f"{key} = ?" for key in updates)
            values = list(updates.values())
            values.append(_now())
            values.append(int(link_id))
            with self._conn:
                self._conn.execute(
                    f"UPDATE portal_links SET {assignments}, updated_at = ? "
                    "WHERE id = ?",
                    tuple(values),
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_links WHERE id = ?", (int(link_id),)
                ).fetchone()
                return self._portal_user(row)

        return await self._call(do)

    async def get_portal_link(self, link_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_links WHERE id = ?", (int(link_id),)
            ).fetchone()
            return self._portal_user(row)

        return await self._call(do)

    async def find_portal_link_by_entity(
        self, kind: str, entity_id: int
    ) -> dict[str, Any] | None:
        if int(entity_id or 0) <= 0:
            return None

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_links WHERE kind = ? AND entity_id = ? "
                "ORDER BY is_active DESC, id LIMIT 1",
                (kind, int(entity_id)),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def find_portal_link_by_username(
        self, username: str
    ) -> dict[str, Any] | None:
        clean = (username or "").strip().lstrip("@").lower()
        if not clean:
            return None

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_links WHERE lower(username) = ? "
                "ORDER BY is_active DESC, id LIMIT 1",
                (clean,),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def find_portal_link_by_url(
        self, url: str
    ) -> dict[str, Any] | None:
        clean = (url or "").strip()
        if not clean:
            return None

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_links WHERE lower(url) = lower(?) "
                "ORDER BY is_active DESC, id LIMIT 1",
                (clean,),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def assign_portal_link(self, user_id: int, link_id: int) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "INSERT OR IGNORE INTO portal_user_links "
                    "(user_id, link_id, created_at) VALUES (?, ?, ?)",
                    (int(user_id), int(link_id), _now()),
                )

        await self._call(do)

    async def unassign_portal_link(self, user_id: int, link_id: int) -> bool:
        def do() -> bool:
            assert self._conn is not None
            with self._conn:
                cursor = self._conn.execute(
                    "DELETE FROM portal_user_links "
                    "WHERE user_id = ? AND link_id = ?",
                    (int(user_id), int(link_id)),
                )
                return bool(cursor.rowcount)

        return await self._call(do)

    async def list_portal_links(
        self, *, active_only: bool = False
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            where = "WHERE l.is_active = 1" if active_only else ""
            rows = self._conn.execute(
                "SELECT l.*, "
                "(SELECT COUNT(*) FROM portal_user_links ul "
                " WHERE ul.link_id = l.id) AS user_count "
                f"FROM portal_links l {where} ORDER BY l.id DESC"
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def delete_portal_link(self, link_id: int) -> bool:
        def do() -> bool:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM portal_user_links WHERE link_id = ?",
                    (int(link_id),),
                )
                cursor = self._conn.execute(
                    "DELETE FROM portal_links WHERE id = ?", (int(link_id),)
                )
                return bool(cursor.rowcount)

        return await self._call(do)

    async def set_portal_user_links(
        self, user_id: int, link_ids: list[int]
    ) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM portal_user_links WHERE user_id = ?",
                    (int(user_id),),
                )
                now = _now()
                for link_id in sorted(set(int(item) for item in link_ids)):
                    exists = self._conn.execute(
                        "SELECT 1 FROM portal_links WHERE id = ?", (link_id,)
                    ).fetchone()
                    if exists is None:
                        continue
                    self._conn.execute(
                        "INSERT OR IGNORE INTO portal_user_links "
                        "(user_id, link_id, created_at) VALUES (?, ?, ?)",
                        (int(user_id), link_id, now),
                    )

        await self._call(do)

    async def list_portal_user_links(
        self, user_id: int, *, active_only: bool = True
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            active = "AND l.is_active = 1" if active_only else ""
            rows = self._conn.execute(
                "SELECT l.*, ("
                "SELECT COUNT(*) FROM portal_orders o "
                "WHERE o.user_id = ul.user_id AND o.link_id = l.id "
                "AND o.status NOT IN ('deleted', 'failed', 'revoked') "
                "AND o.deleted_at IS NULL"
                ") AS ad_count FROM portal_user_links ul "
                "JOIN portal_links l ON l.id = ul.link_id "
                f"WHERE ul.user_id = ? {active} ORDER BY l.id DESC",
                (int(user_id),),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def portal_user_can_use_link(
        self, user_id: int, link_id: int
    ) -> bool:
        def do() -> bool:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT l.id FROM portal_user_links ul "
                "JOIN portal_links l ON l.id = ul.link_id "
                "WHERE ul.user_id = ? AND ul.link_id = ? AND l.is_active = 1",
                (int(user_id), int(link_id)),
            ).fetchone()
            return row is not None

        return await self._call(do)

    async def portal_user_has_link(self, user_id: int, link_id: int) -> bool:
        def do() -> bool:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT 1 FROM portal_user_links "
                "WHERE user_id = ? AND link_id = ?",
                (int(user_id), int(link_id)),
            ).fetchone()
            return row is not None

        return await self._call(do)

    async def purchase_portal_link(
        self,
        user_id: int,
        link_id: int,
        *,
        price: object,
        description: str,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
        """Assign a link to a user, charging the fee only on first purchase."""
        fee = to_money(price)

        def do() -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
            assert self._conn is not None
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                link_row = self._conn.execute(
                    "SELECT * FROM portal_links WHERE id = ?", (int(link_id),)
                ).fetchone()
                if link_row is None:
                    raise StoreError("portal link not found")
                owned = self._conn.execute(
                    "SELECT 1 FROM portal_user_links "
                    "WHERE user_id = ? AND link_id = ?",
                    (int(user_id), int(link_id)),
                ).fetchone()
                transaction: dict[str, Any] | None = None
                if owned is None:
                    if not bool(link_row["is_active"]):
                        raise StoreError("portal link is inactive")
                    if fee > 0:
                        _, transaction = self._adjust_portal_balance_tx(
                            self._conn,
                            user_id=int(user_id),
                            amount=-fee,
                            kind="link_purchase",
                            description=description,
                        )
                    self._conn.execute(
                        "INSERT OR IGNORE INTO portal_user_links "
                        "(user_id, link_id, created_at) VALUES (?, ?, ?)",
                        (int(user_id), int(link_id), _now()),
                    )
                user_row = self._conn.execute(
                    "SELECT * FROM portal_users WHERE id = ?", (int(user_id),)
                ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            if user_row is None:
                raise StoreError("portal user not found")
            return dict(user_row), transaction, owned is None

        return await self._call(do)

    # ---- portal assets ---------------------------------------------------

    async def create_portal_asset(
        self,
        user_id: int,
        data: bytes,
        media_type: str,
        *,
        price_ton: object = "0",
    ) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            assert self._conn is not None
            with self._conn:
                cursor = self._conn.execute(
                    "INSERT INTO portal_assets ("
                    "user_id, data, media_type, price_ton, created_at"
                    ") VALUES (?, ?, ?, ?, ?)",
                    (
                        int(user_id),
                        data,
                        media_type,
                        money_str(price_ton),
                        _now(),
                    ),
                )
                row = self._conn.execute(
                    "SELECT id, user_id, media_type, price_ton, created_at "
                    "FROM portal_assets WHERE id = ?",
                    (int(cursor.lastrowid or 0),),
                ).fetchone()
                assert row is not None
                return dict(row)

        return await self._call(do)

    async def get_portal_asset(
        self, asset_id: int, *, user_id: int | None = None
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            if user_id is None:
                row = self._conn.execute(
                    "SELECT * FROM portal_assets WHERE id = ?", (int(asset_id),)
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM portal_assets WHERE id = ? AND user_id = ?",
                    (int(asset_id), int(user_id)),
                ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    # ---- portal orders ---------------------------------------------------

    async def create_portal_order(
        self,
        *,
        user_id: int,
        source: str,
        copy_of_order_id: int | None = None,
        link_id: int | None,
        link_title: str,
        link_url: str,
        ads_account_id: str,
        ads_token_id: int | None,
        ads_account_title: str,
        ad_id: int | None = None,
        the_title: str,
        text: str,
        promote_url: str,
        target_type: str = "channels",
        target_config: str = "{}",
        target_channels: str = "",
        photo_asset_id: int | None,
        photo_url: str,
        cpm_input: object,
        budget_input: object,
        cpm_ordered: object,
        budget_ordered: object,
        status: str,
        upstream_status: str = "",
        shared_note: str = "",
        pricing_factor: object = "",
        transfer_price_ton: object = "0",
        transfer_spent_ton: object = "0",
        transfer_remaining_ton: object = "0",
        platform_subsidy_ton: object = "0",
        transferred_at: str | None = None,
        hold_after_review: bool = False,
        impression_frequency: int | None = None,
        debit_amount: object = "0",
        debit_description: str = "",
        actor: str = "",
        allow_negative: bool = False,
        link_ad_limit: int = 0,
        request_key: str | None = None,
        create_event_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Create an order; when ``debit_amount`` > 0 debit the wallet atomically.

        ``link_ad_limit`` enforces the per-user, per-link ad capacity inside the
        same transaction so concurrent creates cannot exceed the cap.
        """
        debit = to_money(debit_amount)

        def do() -> tuple[dict[str, Any], dict[str, Any] | None]:
            assert self._conn is not None
            now = _now()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if link_ad_limit > 0 and link_id:
                    count = _portal_link_ad_count(
                        self._conn,
                        user_id=int(user_id),
                        link_id=int(link_id),
                    )
                    if count >= link_ad_limit:
                        raise PortalLinkAdLimitExceeded(link_ad_limit, count)
                columns = (
                    "user_id",
                    "source",
                    "copy_of_order_id",
                    "link_id",
                    "link_title",
                    "link_url",
                    "ads_account_id",
                    "ads_token_id",
                    "ads_account_title",
                    "ad_id",
                    "title",
                    "text",
                    "promote_url",
                    "target_type",
                    "target_config",
                    "target_channels",
                    "photo_asset_id",
                    "photo_url",
                    "cpm_input",
                    "budget_input",
                    "cpm_ordered",
                    "budget_ordered",
                    "status",
                    "upstream_status",
                    "shared_note",
                    "pricing_factor",
                    "transfer_price_ton",
                    "transfer_spent_ton",
                    "transfer_remaining_ton",
                    "platform_subsidy_ton",
                    "transferred_at",
                    "hold_after_review",
                    "impression_frequency",
                    "request_key",
                    "created_at",
                    "updated_at",
                )
                values = (
                    int(user_id),
                    source,
                    int(copy_of_order_id) if copy_of_order_id else None,
                    link_id,
                    link_title,
                    link_url,
                    ads_account_id,
                    ads_token_id,
                    ads_account_title,
                    int(ad_id) if ad_id else None,
                    the_title,
                    text,
                    promote_url,
                    target_type or "channels",
                    target_config or "{}",
                    target_channels,
                    photo_asset_id,
                    photo_url,
                    money_str(cpm_input),
                    money_str(budget_input),
                    money_str(cpm_ordered),
                    money_str(budget_ordered),
                    status,
                    upstream_status,
                    shared_note,
                    money_str(pricing_factor) if pricing_factor != "" else "",
                    money_str(transfer_price_ton),
                    money_str(transfer_spent_ton),
                    money_str(transfer_remaining_ton),
                    money_str(platform_subsidy_ton),
                    transferred_at,
                    1 if hold_after_review else 0,
                    int(impression_frequency)
                    if impression_frequency is not None
                    else None,
                    request_key,
                    now,
                    now,
                )
                cursor = self._conn.execute(
                    f"INSERT INTO portal_orders ({', '.join(columns)}) "
                    f"VALUES ({', '.join('?' for _ in columns)})",
                    values,
                )
                order_id = int(cursor.lastrowid or 0)
                if create_event_id is not None:
                    self._conn.execute(
                        "UPDATE portal_action_events SET order_id = ? "
                        "WHERE id = ? AND user_id = ? AND action = 'create'",
                        (order_id, create_event_id, user_id),
                    )
                transaction: dict[str, Any] | None = None
                if debit > 0:
                    _, transaction = self._adjust_portal_balance_tx(
                        self._conn,
                        user_id=int(user_id),
                        amount=-debit,
                        kind="order",
                        description=debit_description or f"投流订单 #{order_id}",
                        order_id=order_id,
                        actor=actor,
                        allow_negative=allow_negative,
                    )
                row = self._conn.execute(
                    "SELECT * FROM portal_orders WHERE id = ?", (order_id,)
                ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            assert row is not None
            return dict(row), transaction

        return await self._call(do)

    async def begin_portal_budget_change(
        self, order_id: int, *, operation_key: str, target: Decimal,
        factor: Decimal,
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            conn = self._conn
            assert conn is not None
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                order = conn.execute(
                    "SELECT * FROM portal_orders WHERE id = ?", (order_id,)
                ).fetchone()
                if (
                    order is None
                    or order["deleted_at"]
                    or order["revoked_at"]
                    or order["delete_state"]
                    or order["status"]
                    in {"deleted", "failed", "revoked", "completed", "reconciling", "unknown"}
                ):
                    return None
                existing = conn.execute(
                    "SELECT * FROM portal_budget_operations WHERE order_id = ?", (order_id,)
                ).fetchone()
                if existing is not None:
                    return {**dict(existing), "fresh": False}
                debit = target - to_money(order["budget_input"])
                if debit < to_money("0.01"):
                    return None
                operation = {
                    "order_id": order_id, "operation_key": operation_key,
                    "target_budget": money_str(target), "upstream_delta": money_str(debit * factor),
                    "debit": money_str(debit),
                    "created_at": _now(),
                }
                conn.execute(
                    "INSERT INTO portal_budget_operations (order_id, operation_key, "
                    "target_budget, upstream_delta, debit, created_at) VALUES "
                    "(:order_id, :operation_key, :target_budget, :upstream_delta, "
                    ":debit, :created_at)",
                    operation,
                )
                self._adjust_portal_balance_tx(
                    conn, user_id=int(order["user_id"]), amount=-debit, kind="order",
                    description=f"投流订单 #{order_id} 追加预算", order_id=order_id,
                )
                return {**operation, "fresh": True}

        return await self._call(do)

    async def finish_portal_budget_change(
        self, order_id: int, operation_key: str, *, applied: bool, actor: str = "", note: str = "",
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            conn = self._conn
            assert conn is not None
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                order = conn.execute(
                    "SELECT * FROM portal_orders WHERE id = ?", (order_id,)
                ).fetchone()
                change = conn.execute(
                    "SELECT * FROM portal_budget_operations WHERE order_id = ? "
                    "AND operation_key = ?", (order_id, operation_key),
                ).fetchone()
                if order is None:
                    return None
                if change is None:
                    return dict(order)
                if applied:
                    total = to_money(order["budget_ordered"]) + to_money(change["upstream_delta"])
                    conn.execute(
                        "UPDATE portal_orders SET budget_input = ?, budget_ordered = ?, "
                        "last_budget_operation_key = ?, last_budget_debit = ?, "
                        "version = version + 1, updated_at = ? WHERE id = ?",
                        (change["target_budget"], money_str(total), operation_key,
                         change["debit"], _now(), order_id),
                    )
                else:
                    self._adjust_portal_balance_tx(
                        conn, user_id=int(order["user_id"]), amount=to_money(change["debit"]),
                        kind="refund", description=note or f"投流订单 #{order_id} 追加预算失败退款",
                        order_id=order_id, actor=actor,
                    )
                if actor:
                    conn.execute(
                        "UPDATE portal_orders SET error = ?, version = version + 1 WHERE id = ?",
                        (f"{actor}: {note}", order_id),
                    )
                conn.execute("DELETE FROM portal_budget_operations WHERE order_id = ?", (order_id,))
                row = conn.execute(
                    "SELECT * FROM portal_orders WHERE id = ?", (order_id,)
                ).fetchone()
                return dict(row) if row else None

        return await self._call(do)

    async def get_portal_budget_change(self, order_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_budget_operations WHERE order_id = ?", (order_id,)
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def begin_portal_order_delete(self, order_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            conn = self._conn
            assert conn is not None
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                order = conn.execute(
                    "SELECT * FROM portal_orders WHERE id = ?", (order_id,)
                ).fetchone()
                if order is None or order["deleted_at"] or order["revoked_at"]:
                    return None
                if conn.execute(
                    "SELECT 1 FROM portal_budget_operations WHERE order_id = ?", (order_id,)
                ).fetchone():
                    return None
                if order["delete_state"] == "withdrawn":
                    return dict(order)
                if order["delete_state"]:
                    return None
                conn.execute(
                    "UPDATE portal_orders SET delete_state = 'checking', version = version + 1 "
                    "WHERE id = ?", (order_id,),
                )
                return {**dict(order), "delete_state": "checking", "version": order["version"] + 1}

        return await self._call(do)

    async def update_portal_order(
        self, order_id: int, *, expected_version: int | None = None, **fields: Any
    ) -> dict[str, Any] | None:
        allowed = {
            "ads_account_id",
            "ads_token_id",
            "ads_account_title",
            "ad_id",
            "link_id",
            "link_title",
            "link_url",
            "status",
            "upstream_status",
            "spent_budget",
            "remaining_budget",
            "views",
            "clicks",
            "opens",
            "decline_reason",
            "error",
            "photo_url",
            "promote_url",
            "cpm_input",
            "cpm_ordered",
            "budget_input",
            "budget_ordered",
            "pricing_factor",
            "transfer_price_ton",
            "transfer_spent_ton",
            "transfer_remaining_ton",
            "platform_subsidy_ton",
            "transferred_at",
            "hold_after_review",
            "impression_frequency",
            "last_synced_at",
            "deleted_at",
            "revoked_at",
            "title",
            "text",
            "target_type",
            "target_config",
            "delete_state",
            "delete_returned_budget",
            "delete_attempt_budget",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return await self.get_portal_order(order_id)

        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            assignments = ", ".join(f"{key} = ?" for key in updates)
            values = list(updates.values())
            values.append(_now())
            values.append(int(order_id))
            with self._conn:
                self._conn.execute(
                    f"UPDATE portal_orders SET {assignments}, updated_at = ?, "
                    "version = version + 1 WHERE id = ? "
                    "AND deleted_at IS NULL AND revoked_at IS NULL "
                    "AND (? IS NULL OR version = ?)",
                    (*values, expected_version, expected_version),
                )
                row = self._conn.execute(
                    "SELECT * FROM portal_orders WHERE id = ?", (int(order_id),)
                ).fetchone()
                return dict(row) if row else None

        return await self._call(do)

    async def close_portal_order(
        self,
        order_id: int,
        *,
        refund: object = "0",
        upstream_status: str = "deleted",
        reason: str = "",
        final_status: str = "deleted",
        revoked: bool = False,
        expected_version: int | None = None,
        actor: str = "",
    ) -> tuple[
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, Any] | None,
        Decimal,
    ]:
        """Mark an order deleted and refund it at most once.

        The conditional ``UPDATE`` is the idempotency anchor: concurrent sync
        workers or a user delete race can only let one caller through.  Portal
        and admin-transfer orders can be refunded, capped at ``budget_input``.
        """
        parsed = max(to_money(refund), Decimal("0"))

        def do() -> tuple[
            dict[str, Any] | None,
            dict[str, Any] | None,
            dict[str, Any] | None,
            Decimal,
        ]:
            assert self._conn is not None
            now = _now()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                order_row = self._conn.execute(
                    "SELECT * FROM portal_orders WHERE id = ?",
                    (int(order_id),),
                ).fetchone()
                if order_row is None:
                    self._conn.rollback()
                    return None, None, None, Decimal("0")
                order = dict(order_row)
                user_row = self._conn.execute(
                    "SELECT * FROM portal_users WHERE id = ?",
                    (int(order["user_id"]),),
                ).fetchone()
                transaction: dict[str, Any] | None = None
                actual = Decimal("0")
                closed = (
                    order.get("deleted_at") is not None
                    or order.get("revoked_at") is not None
                    or str(order.get("status") or "") == "deleted"
                    or (expected_version is not None and order["version"] != expected_version)
                    or self._conn.execute(
                        "SELECT 1 FROM portal_budget_operations WHERE order_id = ?", (order_id,)
                    ).fetchone() is not None
                )
                if not closed:
                    cursor = self._conn.execute(
                        "UPDATE portal_orders SET status = ?, "
                        "upstream_status = ?, deleted_at = ?, "
                        "revoked_at = CASE WHEN ? THEN ? ELSE revoked_at END, "
                        "remaining_budget = '0', last_synced_at = ?, "
                        "updated_at = ?, version = version + 1 "
                        "WHERE id = ? AND deleted_at IS NULL "
                        "AND revoked_at IS NULL AND status <> 'deleted'",
                        (
                            str(final_status or "deleted"),
                            str(upstream_status or "deleted"),
                            now,
                            1 if revoked else 0,
                            now,
                            now,
                            now,
                            int(order_id),
                        ),
                    )
                    if cursor.rowcount == 1:
                        if final_status == "failed" and not order["ad_id"]:
                            self._conn.execute(
                                "UPDATE portal_orders SET request_key = NULL WHERE id = ?",
                                (order_id,),
                            )
                            self._conn.execute(
                                "DELETE FROM portal_action_events "
                                "WHERE order_id = ? AND action = 'create'",
                                (order_id,),
                            )
                        if (
                            str(order.get("source") or "")
                            in {"portal", "admin_transfer"}
                            and parsed > 0
                        ):
                            amount = min(parsed, advertising_refund_limit(order))
                            if amount > 0:
                                _, transaction = (
                                    self._adjust_portal_balance_tx(
                                        self._conn,
                                        user_id=int(order["user_id"]),
                                        amount=amount,
                                        kind="refund",
                                        description=reason
                                        or f"投流订单 #{order_id} 删除退款",
                                        order_id=int(order_id),
                                        actor=actor,
                                    )
                                )
                                actual = amount
                        order_row = self._conn.execute(
                            "SELECT * FROM portal_orders WHERE id = ?",
                            (int(order_id),),
                        ).fetchone()
                        user_row = self._conn.execute(
                            "SELECT * FROM portal_users WHERE id = ?",
                            (int(order["user_id"]),),
                        ).fetchone()
                self._conn.commit()
                return (
                    dict(order_row) if order_row else None,
                    dict(user_row) if user_row else None,
                    transaction,
                    actual,
                )
            except Exception:
                self._conn.rollback()
                raise

        return await self._call(do)

    async def get_portal_order(self, order_id: int) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT o.*, u.tg_user_id AS owner_tg_user_id, "
                "u.username AS owner_username, "
                "u.first_name AS owner_first_name, "
                "u.last_name AS owner_last_name "
                "FROM portal_orders o JOIN portal_users u ON u.id = o.user_id "
                "WHERE o.id = ?",
                (int(order_id),),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def portal_paid_order_for_ad(self, account_id: str, ad_id: int) -> int | None:
        def do() -> int | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT id FROM portal_orders WHERE ads_account_id = ? AND ad_id = ? "
                "AND source IN ('portal', 'admin_transfer') AND revoked_at IS NULL "
                "AND deleted_at IS NULL LIMIT 1", (account_id, ad_id),
            ).fetchone()
            return int(row["id"]) if row else None

        return await self._call(do)

    async def portal_order_by_request(self, user_id: int, key: str) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM portal_orders WHERE user_id = ? AND request_key = ? "
                "AND NOT (status = 'failed' AND ad_id IS NULL)", (user_id, key),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def attach_reconciled_ad(
        self, order_id: int, *, account_id: str, ad_id: int, expected_version: int,
    ) -> bool:
        def do() -> bool:
            conn = self._conn
            assert conn is not None
            with conn:
                cursor = conn.execute(
                    "UPDATE portal_orders SET ad_id = ?, version = version + 1 "
                    "WHERE id = ? AND version = ? AND ad_id IS NULL AND deleted_at IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM portal_orders WHERE ads_account_id = ? "
                    "AND ad_id = ? AND deleted_at IS NULL AND revoked_at IS NULL)",
                    (ad_id, order_id, expected_version, account_id, ad_id),
                )
                return cursor.rowcount == 1

        return await self._call(do)

    async def list_portal_orders(
        self,
        *,
        user_id: int | None = None,
        limit: int = 100,
        include_revoked: bool = False,
        before_id: int | None = None,
        reconciliation_only: bool = False,
    ) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            clauses: list[str] = []
            params: list[Any] = []
            if user_id is not None:
                clauses.append("o.user_id = ?")
                params.append(int(user_id))
            if not include_revoked:
                clauses.append("o.revoked_at IS NULL")
            if before_id is not None:
                clauses.append("o.id < ?")
                params.append(int(before_id))
            if reconciliation_only:
                clauses.append(
                    "o.deleted_at IS NULL AND (o.status = 'reconciling' "
                    "OR (o.status = 'creating' AND o.created_at <= ?) OR o.delete_state <> '' "
                    "OR EXISTS (SELECT 1 FROM portal_budget_operations b WHERE b.order_id = o.id))"
                )
                params.append(
                    (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="seconds")
                )
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(int(limit))
            rows = self._conn.execute(
                "SELECT o.*, u.tg_user_id AS owner_tg_user_id, "
                "u.username AS owner_username, "
                "u.first_name AS owner_first_name, "
                "u.last_name AS owner_last_name, "
                "EXISTS (SELECT 1 FROM portal_budget_operations b WHERE b.order_id = o.id) "
                "AS budget_pending "
                "FROM portal_orders o JOIN portal_users u ON u.id = o.user_id "
                f"{where} ORDER BY o.id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def orders_due_for_sync(self, limit: int = 200) -> list[dict[str, Any]]:
        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            return [
                dict(row) for row in self._conn.execute(
                    "SELECT * FROM portal_orders WHERE ad_id > 0 AND revoked_at IS NULL "
                    "AND deleted_at IS NULL AND status NOT IN ('deleted', 'failed', 'revoked') "
                    "ORDER BY COALESCE(sync_attempt_at, last_synced_at, ''), id LIMIT ?", (limit,),
                )
            ]

        return await self._call(do)

    async def portal_order_statistics(
        self, user_id: int, fallback_factor: Decimal, active_statuses: set[str],
    ) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            assert self._conn is not None
            placeholders = ", ".join("?" for _ in active_statuses)
            totals = self._conn.execute(
                "SELECT COUNT(*) AS order_count, "
                f"COALESCE(SUM(status IN ({placeholders})), 0) AS active_count, "
                "COALESCE(SUM(views), 0) AS views, COALESCE(SUM(clicks), 0) AS clicks, "
                "COALESCE(SUM(opens), 0) AS opens "
                "FROM portal_orders WHERE user_id = ? AND revoked_at IS NULL",
                (*sorted(active_statuses), user_id),
            ).fetchone()
            budget_total = spent_total = Decimal("0")
            for row in self._conn.execute(
                "SELECT budget_input, spent_budget, pricing_factor, source FROM portal_orders "
                "WHERE user_id = ? AND revoked_at IS NULL", (user_id,),
            ):
                budget = to_money(row["budget_input"])
                factor = (
                    Decimal("1") if row["source"] == "admin_share"
                    else to_money(row["pricing_factor"] or "0")
                )
                spent = to_money(to_money(row["spent_budget"]) / (factor or fallback_factor))
                budget_total += budget
                spent_total += min(budget, spent)
            return dict(totals) | {
                "budget_total_ton": money_str(budget_total),
                "spent_total_ton": money_str(spent_total),
            }

        return await self._call(do)

    async def mark_portal_sync_attempt(self, order_id: int) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "UPDATE portal_orders SET sync_attempt_at = ? WHERE id = ?", (_now(), order_id)
                )

        await self._call(do)

    async def portal_account_loads(self) -> dict[str, int]:
        def do() -> dict[str, int]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT ads_account_id, COUNT(*) AS load FROM portal_orders "
                "WHERE ads_account_id <> '' AND revoked_at IS NULL AND "
                "status NOT IN ('deleted', 'failed', 'completed', 'stopped') "
                "GROUP BY ads_account_id"
            ).fetchall()
            return {
                str(row["ads_account_id"]): int(row["load"] or 0)
                for row in rows
            }

        return await self._call(do)

    async def portal_account_affinity(
        self, channels: list[str]
    ) -> dict[str, int]:
        """Count how many of *channels* each ads account already advertises.

        Only orders with a real upstream ad (``ad_id > 0``) count, so a
        failed creation never pins a channel to an account.  Matching is
        case-insensitive and exact per channel token, so ``@news`` does not
        match ``@news_extra``.
        """
        wanted = {
            channel.strip().lower() for channel in channels if channel.strip()
        }
        if not wanted:
            return {}

        def do() -> dict[str, int]:
            assert self._conn is not None
            patterns = [f"%{channel}%" for channel in sorted(wanted)]
            clauses = " OR ".join(
                "lower(target_channels) LIKE ?" for _ in patterns
            )
            rows = self._conn.execute(
                "SELECT ads_account_id, target_channels FROM portal_orders "
                "WHERE ads_account_id <> '' AND ad_id > 0 "
                f"AND ({clauses})",
                tuple(patterns),
            ).fetchall()
            matches: dict[str, set[str]] = {}
            for row in rows:
                account_id = str(row["ads_account_id"] or "")
                if not account_id:
                    continue
                found = matches.setdefault(account_id, set())
                tokens = (
                    str(row["target_channels"] or "")
                    .replace(",", " ")
                    .replace("，", " ")
                    .replace(";", " ")
                    .replace("；", " ")
                    .split()
                )
                for token in tokens:
                    key = token.strip().lower()
                    if key in wanted:
                        found.add(key)
            return {
                account_id: len(found)
                for account_id, found in matches.items()
            }

        return await self._call(do)

    async def find_shared_portal_order(
        self, account_id: str, ad_id: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT o.*, u.tg_user_id AS owner_tg_user_id, "
                "u.username AS owner_username "
                "FROM portal_orders o JOIN portal_users u ON u.id = o.user_id "
                "WHERE o.ads_account_id = ? AND o.ad_id = ? AND "
                "o.source IN ('admin_share', 'admin_transfer') "
                "AND o.revoked_at IS NULL",
                (account_id, int(ad_id)),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def list_active_transfer_orders(self) -> list[dict[str, Any]]:
        """Return every ad currently transferred to a user."""

        def do() -> list[dict[str, Any]]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT o.*, u.tg_user_id AS owner_tg_user_id, "
                "u.username AS owner_username, "
                "u.first_name AS owner_first_name, "
                "u.last_name AS owner_last_name "
                "FROM portal_orders o JOIN portal_users u ON u.id = o.user_id "
                "WHERE o.source = 'admin_transfer' "
                "AND o.revoked_at IS NULL ORDER BY o.id DESC"
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._call(do)

    async def get_active_transfer_order(
        self, account_id: str, ad_id: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT o.*, u.tg_user_id AS owner_tg_user_id, "
                "u.username AS owner_username "
                "FROM portal_orders o JOIN portal_users u ON u.id = o.user_id "
                "WHERE o.ads_account_id = ? AND o.ad_id = ? AND "
                "o.source = 'admin_transfer' AND o.revoked_at IS NULL",
                (account_id, int(ad_id)),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def save_admin_ad_targets(
        self, account_id: str, ad_id: int, target_channels: str
    ) -> None:
        def do() -> None:
            assert self._conn is not None
            now = _now()
            self._conn.execute(
                "INSERT INTO admin_ad_targets "
                "(account_id, ad_id, target_channels, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(account_id, ad_id) DO UPDATE SET "
                "target_channels = excluded.target_channels, "
                "updated_at = excluded.updated_at",
                (
                    str(account_id),
                    int(ad_id),
                    str(target_channels)[:20000],
                    now,
                    now,
                ),
            )
            self._conn.commit()

        await self._call(do)

    async def get_admin_ad_targets(
        self, account_id: str, ad_id: int
    ) -> str:
        def do() -> str:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT target_channels FROM admin_ad_targets "
                "WHERE account_id = ? AND ad_id = ?",
                (str(account_id), int(ad_id)),
            ).fetchone()
            return str(row["target_channels"] or "") if row else ""

        return await self._call(do)

    async def portal_user_order_stats(self, user_id: int) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT status, budget_input, spent_budget, views, clicks, "
                "opens FROM portal_orders WHERE user_id = ? AND revoked_at IS NULL",
                (int(user_id),),
            ).fetchall()
            total_budget = Decimal("0")
            total_spent = Decimal("0")
            views = clicks = opens = 0
            active = 0
            for row in rows:
                total_budget += to_money(row["budget_input"])
                total_spent += to_money(row["spent_budget"])
                views += int(row["views"] or 0)
                clicks += int(row["clicks"] or 0)
                opens += int(row["opens"] or 0)
                if row["status"] in {"active", "paused", "in_review", "on_hold"}:
                    active += 1
            return {
                "order_count": len(rows),
                "active_count": active,
                "budget_total_ton": money_str(total_budget),
                "spent_total_ton": money_str(total_spent),
                "views": views,
                "clicks": clicks,
                "opens": opens,
            }

        return await self._call(do)

    async def portal_admin_stats(self) -> dict[str, Any]:
        def do() -> dict[str, Any]:
            assert self._conn is not None
            user_row = self._conn.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(CAST(balance_ton AS REAL)), 0) AS balance "
                "FROM portal_users"
            ).fetchone()
            order_row = self._conn.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(CAST(budget_input AS REAL)), 0) AS budget, "
                "COALESCE(SUM(CAST(spent_budget AS REAL)), 0) AS spent "
                "FROM portal_orders WHERE revoked_at IS NULL"
            ).fetchone()
            active_row = self._conn.execute(
                "SELECT COUNT(*) AS total FROM portal_orders WHERE "
                "revoked_at IS NULL AND status IN "
                "('active', 'paused', 'in_review', 'on_hold', 'creating')"
            ).fetchone()
            assert user_row is not None
            assert order_row is not None
            assert active_row is not None
            return {
                "user_count": int(user_row["total"] or 0),
                "balance_total_ton": money_str(user_row["balance"]),
                "order_count": int(order_row["total"] or 0),
                "order_budget_total_ton": money_str(order_row["budget"]),
                "order_spent_total_ton": money_str(order_row["spent"]),
                "active_order_count": int(active_row["total"] or 0),
            }

        return await self._call(do)

    # ---- portal sessions -------------------------------------------------

    async def create_portal_session(
        self, token_hash: str, user_id: int, expires_at: int
    ) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO portal_sessions "
                    "(token_hash, user_id, created_at, expires_at) "
                    "VALUES (?, ?, ?, ?)",
                    (token_hash, int(user_id), _now(), int(expires_at)),
                )

        await self._call(do)

    async def get_portal_session(
        self, token_hash: str, now: int
    ) -> dict[str, Any] | None:
        def do() -> dict[str, Any] | None:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT token_hash, user_id, created_at, expires_at "
                "FROM portal_sessions WHERE token_hash = ? AND expires_at > ?",
                (token_hash, int(now)),
            ).fetchone()
            return dict(row) if row else None

        return await self._call(do)

    async def delete_portal_session(self, token_hash: str) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM portal_sessions WHERE token_hash = ?",
                    (token_hash,),
                )

        await self._call(do)

    async def delete_expired_portal_sessions(self, now: int) -> None:
        def do() -> None:
            assert self._conn is not None
            with self._conn:
                self._conn.execute(
                    "DELETE FROM portal_sessions WHERE expires_at <= ?",
                    (int(now),),
                )

        await self._call(do)
