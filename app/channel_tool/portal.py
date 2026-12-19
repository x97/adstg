"""User-facing TON portal business logic.

The portal is a reseller front for Telegram Ads: users top up a TON balance,
pick one of their activated promotion links (assigned by an administrator or
added themselves for a fee), and place an ad order.  The order is created with
our own Telegram Ads account and the upstream values are adjusted by
``PORTAL_ORDER_FACTOR`` while the portal keeps showing the values the user
entered.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import sqlite3
import uuid
import weakref
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog

from app.channel_tool.money import advertising_refund_limit, money_str, to_money
from app.channel_tool.service import ToolError
from app.channel_tool.store import (
    ChannelStore,
    InsufficientPortalBalance,
    PortalLinkAdLimitExceeded,
    StoreError,
)
from app.config import Settings

logger = structlog.get_logger(__name__)
_FETCH_AD = object()

_PORTAL_STATUS_LABELS = {
    "active": "投放中",
    "paused": "已暂停",
    "in_review": "审核中",
    "ready_for_review": "待提交审核",
    "on_hold": "已搁置",
    "declined": "审核未通过",
    "stopped": "已停止",
    "completed": "已完成",
    "deleted": "已删除",
    "failed": "创建失败",
    "creating": "创建中",
    "reconciling": "待核对",
    "unknown": "状态待确认",
    "revoked": "已收回",
}

_TERMINAL_STATUSES = {"deleted", "failed", "revoked"}
_ACTIVE_STATUSES = {"active", "paused", "in_review", "on_hold", "creating"}
_IMAGE_MAX_BYTES = 12 * 1024 * 1024
_PORTAL_AD_TITLE_MAX_BYTES = 128
_PORTAL_AD_TEXT_MAX = 160
_ENTITY_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _order_status_label(status: str) -> str:
    return _PORTAL_STATUS_LABELS.get(status, status or "未知")


def _split_channels(value: str) -> list[str]:
    return [
        item
        for item in (value or "").replace(",", "\n").splitlines()
        if item.strip()
    ]


def _parse_link_username(value: str) -> str:
    """Extract a public channel/bot username from a main t.me profile link.

    Post links (``t.me/name/123``), invite/private links, preview links and
    usernames with extra path segments are rejected here; groups and personal
    accounts are additionally rejected after entity resolution.
    """
    raw = (value or "").strip()
    if not raw:
        raise ToolError("PORTAL_LINK_REQUIRED", "请输入频道或机器人链接", status=400)
    if raw.startswith("@"):
        name = raw[1:]
    else:
        text = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE)
        text = re.sub(
            r"^(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/",
            "",
            text,
            flags=re.IGNORECASE,
        )
        target = text.split("?", 1)[0].split("#", 1)[0].rstrip("/")
        if "/" in target or ":" in target or "@" in target:
            raise ToolError(
                "PORTAL_LINK_INVALID",
                "仅支持公开频道或机器人的主页链接，不能使用帖子、群组、私密链接或个人账号",
                status=400,
            )
        name = target.lstrip("@")
    if (
        not name
        or name.startswith("+")
        or name.lower() in {"joinchat", "c", "s"}
        or not _ENTITY_USERNAME_RE.fullmatch(name)
    ):
        raise ToolError(
            "PORTAL_LINK_INVALID",
            (
                f"链接无效或不支持：{value}；仅支持公开频道或机器人的主页链接"
                "（不能使用帖子、群组、私密链接或个人账号）"
            ),
            status=400,
        )
    return name


def _entity_url(username: str, kind: str) -> str:
    if username:
        return f"https://t.me/{username}"
    if kind == "channel":
        return "https://t.me/"
    return ""


def _image_media_type(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def _decode_data_url(value: str) -> tuple[bytes, str]:
    header, separator, payload = (value or "").partition(",")
    if not separator or not header.startswith("data:") or ";base64" not in header:
        raise ToolError("PORTAL_IMAGE_INVALID", "生成的图片数据不合法", status=502)
    media_type = header[5:].split(";", 1)[0] or "image/png"
    try:
        data = base64.b64decode(payload, validate=True)
    except (ValueError, TypeError):
        raise ToolError(
            "PORTAL_IMAGE_INVALID", "生成的图片无法解码", status=502
        ) from None
    if not data or len(data) > _IMAGE_MAX_BYTES:
        raise ToolError("PORTAL_IMAGE_INVALID", "生成的图片为空或过大", status=502)
    return data, media_type


class PortalService:
    """Wallet, promotion links, ad orders and admin sharing."""

    def __init__(
        self,
        settings: Settings,
        store: ChannelStore,
        ads_service: Any = None,
        ai_service: Any = None,
        *,
        recharge: Any = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._order_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._ads = ads_service
        self._ai = ai_service
        self._recharge = recharge

    # ---- helpers ---------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._settings.portal_enabled)

    def _factor(self) -> Decimal:
        return to_money(self._settings.portal_order_factor)

    def _image_price(self) -> Decimal:
        return to_money(self._settings.portal_ai_image_price_ton)

    def _link_price(self) -> Decimal:
        return to_money(self._settings.portal_link_price_ton)

    @staticmethod
    def _ensure_link_kind_allowed(kind: str) -> None:
        if kind not in {"channel", "bot"}:
            raise ToolError(
                "PORTAL_LINK_UNSUPPORTED",
                (
                    "仅支持公开频道或机器人的主页链接，"
                    "不支持帖子、群组、私密频道或个人账号"
                ),
                status=400,
            )

    def _currency(self) -> str:
        return (self._settings.portal_currency_label or "Gram").strip()

    def _ordered(self, value: Decimal) -> Decimal:
        product = value * self._factor()
        # Keep at least nine decimals for tiny CPM bids.
        return to_money(product)

    def _factor_for(self, order: dict[str, Any]) -> Decimal:
        """Return the pricing factor stored with an order.

        Older portal orders have no stored factor and fall back to the global
        setting. Admin-transfer orders record the factor at transfer time so
        future setting changes never alter their display or refunds.
        """
        if str(order.get("source") or "") == "admin_share":
            return Decimal("1")
        raw = str(order.get("pricing_factor") or "").strip()
        if raw:
            factor = to_money(raw)
            if factor > 0:
                return factor
        return self._factor()

    def _display_amount(
        self, order: dict[str, Any], value: object
    ) -> Decimal:
        """Convert an upstream amount back to the user-facing scale."""
        raw = to_money(value)
        if str(order.get("source") or "") == "admin_share":
            return raw
        factor = self._factor_for(order)
        if factor <= 0:
            return raw
        return to_money(raw / factor)

    @staticmethod
    def public_user(row: dict[str, Any]) -> dict[str, Any]:
        name = " ".join(
            str(part)
            for part in (row.get("first_name"), row.get("last_name"))
            if str(part or "").strip()
        ).strip()
        return {
            "id": int(row["id"]),
            "tg_user_id": int(row["tg_user_id"]),
            "username": str(row.get("username") or ""),
            "first_name": str(row.get("first_name") or ""),
            "last_name": str(row.get("last_name") or ""),
            "display_name": name
            or (f"@{row.get('username')}" if row.get("username") else "Telegram 用户"),
            "photo_url": str(row.get("photo_url") or ""),
            "balance_ton": money_str(row.get("balance_ton") or "0"),
            "is_blocked": bool(row.get("is_blocked")),
            "note": str(row.get("note") or ""),
            "bot_started_at": row.get("bot_started_at"),
            "created_at": row.get("created_at"),
            "last_login_at": row.get("last_login_at"),
        }

    def _public_link(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "title": str(row.get("title") or ""),
            "url": str(row.get("url") or ""),
            "kind": str(row.get("kind") or "channel"),
            "entity_id": int(row.get("entity_id") or 0),
            "username": str(row.get("username") or ""),
            "photo_url": str(row.get("photo_url") or ""),
            "source": str(row.get("source") or ""),
            "description": str(row.get("description") or ""),
            "target_channels": _split_channels(
                str(row.get("target_channels") or "")
            ),
            "is_active": bool(row.get("is_active")),
            "user_count": int(row.get("user_count") or 0),
            "ad_count": int(row.get("ad_count") or 0),
            "created_at": row.get("created_at"),
        }

    def _public_transaction(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "kind": str(row.get("kind") or ""),
            "amount_ton": money_str(row.get("amount_ton") or "0"),
            "balance_after_ton": money_str(
                row.get("balance_after_ton") or "0"
            ),
            "description": str(row.get("description") or ""),
            "order_id": row.get("order_id"),
            "created_at": row.get("created_at"),
        }

    def _public_order(
        self, row: dict[str, Any], *, admin: bool = False
    ) -> dict[str, Any]:
        decline: dict[str, str] | None = None
        raw_decline = str(row.get("decline_reason") or "").strip()
        if raw_decline:
            try:
                parsed = json.loads(raw_decline)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                decline = {
                    "text": str(parsed.get("text") or ""),
                    "description": str(parsed.get("description") or ""),
                }
            else:
                decline = {"text": "", "description": raw_decline}
        has_photo = bool(row.get("photo_asset_id") or row.get("photo_url"))
        photo_url = ""
        if has_photo:
            prefix = (
                f"/api/admin/portal/orders/{row['id']}/photo"
                if admin
                else f"/portal/api/orders/{row['id']}/photo"
            )
            photo_url = prefix
        status = str(row.get("status") or "")
        source = str(row.get("source") or "")
        shared = source == "admin_share"
        transferred = source == "admin_transfer"
        budget_input = to_money(row.get("budget_input") or "0")
        if admin:
            spent_display = to_money(row.get("spent_budget") or "0")
            remaining_display = to_money(row.get("remaining_budget") or "0")
        else:
            spent_display = min(
                budget_input,
                self._display_amount(row, row.get("spent_budget")),
            )
            remaining_display = min(
                budget_input,
                self._display_amount(row, row.get("remaining_budget")),
            )
        target_type = str(row.get("target_type") or "channels")
        refund_estimate = None
        if not shared and not row.get("deleted_at") and row.get("ad_id"):
            if row.get("delete_state") == "withdrawn":
                refund_estimate = row.get("delete_returned_budget")
            elif status not in {"creating", "reconciling", "unknown"}:
                refund_estimate = row.get("remaining_budget")
        try:
            target_config_raw = json.loads(
                str(row.get("target_config") or "{}")
            )
        except ValueError:
            target_config_raw = {}
        if not isinstance(target_config_raw, dict):
            target_config_raw = {}
        payload: dict[str, Any] = {
            "id": int(row["id"]),
            "status": status,
            "status_label": _order_status_label(status),
            "title": str(row.get("title") or ""),
            "text": str(row.get("text") or ""),
            "promote_url": str(row.get("promote_url") or ""),
            "link_title": str(row.get("link_title") or ""),
            "link_id": row.get("link_id"),
            "target_type": target_type,
            "target_config": target_config_raw,
            "target_channels": _split_channels(str(row.get("target_channels") or "")),
            "cpm_input": money_str(row.get("cpm_input") or "0"),
            "budget_input": money_str(budget_input),
            "cpm_ordered": money_str(row.get("cpm_ordered") or "0"),
            "budget_ordered": money_str(row.get("budget_ordered") or "0"),
            "spent_budget": money_str(spent_display),
            "remaining_budget": money_str(remaining_display),
            "views": int(row.get("views") or 0),
            "clicks": int(row.get("clicks") or 0),
            "opens": int(row.get("opens") or 0),
            "decline_reason": decline,
            "photo_url": photo_url,
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "last_synced_at": row.get("last_synced_at"),
            "is_active": status in _ACTIVE_STATUSES,
            "can_delete": not shared
            and status not in {"deleted", "revoked"}
            and row.get("delete_state") != "withdrawing"
            and bool(row.get("ad_id")),
            "estimated_refund_ton": (
                money_str(min(to_money(refund_estimate), advertising_refund_limit(row)))
                if refund_estimate is not None
                else None
            ),
            "can_remove_share": shared and status != "revoked",
            "can_copy": shared and bool(row.get("title") or row.get("text")),
            "can_add_budget": not shared
            and not row.get("delete_state")
            and status
            not in {"deleted", "revoked", "failed", "completed", "reconciling", "unknown"}
            and bool(row.get("ad_id")),
            "read_only": shared,
            "locked_content": bool(row.get("copy_of_order_id")),
            "shared": shared,
            "transferred": transferred,
            "transfer_price_ton": money_str(row.get("transfer_price_ton") or "0"),
            "transfer_spent_ton": money_str(row.get("transfer_spent_ton") or "0"),
            "transfer_remaining_ton": money_str(row.get("transfer_remaining_ton") or "0"),
            "platform_subsidy_ton": money_str(row.get("platform_subsidy_ton") or "0"),
            "transferred_at": row.get("transferred_at"),
            "hold_after_review": bool(row.get("hold_after_review")),
            "impression_frequency": row.get("impression_frequency"),
            "currency": self._currency(),
        }
        if admin:
            payload.update(
                {
                    "user_id": int(row["user_id"]),
                    "source": str(row.get("source") or "portal"),
                    "ads_account_id": str(row.get("ads_account_id") or ""),
                    "ads_token_id": row.get("ads_token_id"),
                    "ads_account_title": str(
                        row.get("ads_account_title") or ""
                    ),
                    "ad_id": row.get("ad_id"),
                    "target_channels": _split_channels(
                        str(row.get("target_channels") or "")
                    ),
                    "error": str(row.get("error") or ""),
                    "delete_state": str(row.get("delete_state") or ""),
                    "upstream_status": str(row.get("upstream_status") or ""),
                    "budget_pending": bool(row.get("budget_pending")),
                    "shared_note": str(row.get("shared_note") or ""),
                    "pricing_factor": money_str(
                        row.get("pricing_factor") or "0"
                    ),
                    "owner_tg_user_id": row.get("owner_tg_user_id"),
                    "owner_username": str(row.get("owner_username") or ""),
                    "owner_first_name": str(
                        row.get("owner_first_name") or ""
                    ),
                    "owner_last_name": str(
                        row.get("owner_last_name") or ""
                    ),
                }
            )
        return payload

    async def _user(self, user_id: int) -> dict[str, Any]:
        row = await self._store.get_portal_user(user_id)
        if row is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        if row.get("is_blocked"):
            raise ToolError(
                "PORTAL_USER_BLOCKED", "该账号已被停用，请联系管理员", status=403
            )
        return row

    # ---- public configuration -------------------------------------------

    async def public_config(self) -> dict[str, Any]:
        configured = False
        if self._ai is not None:
            try:
                config = await self._ai.config()
                configured = any(
                    bool(item.get("configured"))
                    for item in (config.get("providers") or {}).values()
                )
            except Exception:  # noqa: BLE001 - portal must still render
                configured = False
        support_username = (
            self._settings.support_username or ""
        ).strip().lstrip("@")
        return {
            "enabled": self.enabled,
            "currency": self._currency(),
            "ai_price_ton": money_str(self._image_price()),
            "link_price_ton": money_str(self._link_price()),
            "ai_configured": configured,
            "min_cpm_gram": money_str(self._settings.portal_min_cpm_gram),
            "min_budget_gram": money_str(
                self._settings.portal_min_budget_gram
            ),
            "max_cpm_gram": money_str(self._settings.portal_max_cpm_gram),
            "max_budget_gram": money_str(
                self._settings.portal_max_budget_gram
            ),
            "max_ads_per_link": str(
                self._settings.portal_max_ads_per_link
            ),
            "support_username": support_username,
            "support_url": (
                f"https://t.me/{support_username}"
                if support_username
                else ""
            ),
            "recharge": await self._recharge_config(),
        }

    @staticmethod
    def _disabled_recharge_config() -> dict[str, Any]:
        return {
            "enabled": False,
            "network": "TRC20",
            "presets": ["10", "20", "50", "100", "300"],
            "min_usdt": "1",
            "max_usdt": "10000",
            "rate_ton_per_usdt": "",
            "rate_updated_at": None,
            "ttl_minutes": 15,
        }

    async def _recharge_config(self) -> dict[str, Any]:
        if self._recharge is None:
            return self._disabled_recharge_config()
        try:
            return await self._recharge.public_config()
        except Exception:  # noqa: BLE001 - portal must still render
            logger.warning("portal_recharge_config_failed")
            return self._disabled_recharge_config()

    async def dashboard(self, user_id: int) -> dict[str, Any]:
        user = await self._user(user_id)
        stats = await self._store.portal_order_statistics(
            user_id, self._factor(), _ACTIVE_STATUSES,
        )
        orders = await self._store.list_portal_orders(user_id=user_id, limit=6)
        transactions = await self._store.list_portal_transactions(
            user_id,
            limit=6,
            since=(
                datetime.now(UTC) - timedelta(days=30)
            ).isoformat(timespec="seconds"),
        )
        links = await self._store.list_portal_user_links(
            user_id, active_only=True
        )
        return {
            "user": self.public_user(user),
            "config": await self.public_config(),
            "stats": stats,
            "links_count": len(links),
            "recent_orders": [self._public_order(item) for item in orders],
            "recent_transactions": [
                self._public_transaction(item) for item in transactions
            ],
        }

    async def list_links(self, user_id: int) -> list[dict[str, Any]]:
        await self._user(user_id)
        rows = await self._store.list_portal_user_links(
            user_id, active_only=True
        )
        return [self._public_link(row) for row in rows]

    async def _find_existing_link(
        self, entity: dict[str, Any]
    ) -> dict[str, Any] | None:
        link_id = int(entity.get("existing_link_id") or 0)
        if link_id > 0:
            row = await self._store.get_portal_link(link_id)
            if row is not None:
                return row
        if int(entity.get("entity_id") or 0) > 0:
            row = await self._store.find_portal_link_by_entity(
                str(entity.get("kind") or "channel"),
                int(entity["entity_id"]),
            )
            if row is not None:
                return row
        return await self._store.find_portal_link_by_username(
            str(entity.get("username") or "")
        )

    @staticmethod
    def _ensure_link_available(link: dict[str, Any]) -> None:
        PortalService._ensure_link_kind_allowed(
            str(link.get("kind") or "")
        )
        if not bool(link.get("is_active")):
            raise ToolError(
                "PORTAL_LINK_UNAVAILABLE",
                "该链接暂不可用，请联系客服",
                status=400,
            )

    async def parse_user_link(
        self, user_id: int, url: str
    ) -> dict[str, Any]:
        """Resolve a user-supplied channel/bot link and quote its fee."""
        user = await self._user(user_id)
        price = self._link_price()
        balance = to_money(user.get("balance_ton") or "0")
        if price > 0 and balance < price:
            raise ToolError(
                "PORTAL_BALANCE_LOW",
                (
                    f"余额不足，开通推广链接需要 {money_str(price)} TON，"
                    "请先充值后再解析"
                ),
                status=400,
            )
        entity = await self._resolve_link_entity(url)
        self._ensure_link_kind_allowed(str(entity.get("kind") or ""))
        existing = await self._find_existing_link(entity)
        if existing is not None:
            self._ensure_link_available(existing)
        already_assigned = (
            await self._store.portal_user_has_link(
                user_id, int(existing["id"])
            )
            if existing is not None
            else False
        )
        return {
            "title": str(
                entity.get("title") or entity.get("username") or ""
            ),
            "url": str(entity.get("url") or ""),
            "kind": str(entity.get("kind") or "channel"),
            "entity_id": int(entity.get("entity_id") or 0),
            "username": str(entity.get("username") or ""),
            "photo_url": str(entity.get("photo_url") or ""),
            "source": str(entity.get("source") or ""),
            "link_id": int(existing["id"]) if existing else None,
            "exists": existing is not None,
            "already_assigned": already_assigned,
            "price_ton": money_str(price),
            "balance_ton": money_str(balance),
            "can_afford": price <= 0 or balance >= price,
        }

    async def purchase_user_link(
        self, user_id: int, url: str
    ) -> dict[str, Any]:
        """Charge the configured fee and activate the link for the user."""
        user = await self._user(user_id)
        price = self._link_price()
        entity = await self._resolve_link_entity(url)
        self._ensure_link_kind_allowed(str(entity.get("kind") or ""))
        existing = await self._find_existing_link(entity)
        if existing is not None:
            self._ensure_link_available(existing)
        if price > 0 and to_money(user.get("balance_ton") or "0") < price:
            raise ToolError(
                "PORTAL_BALANCE_LOW",
                f"余额不足，开通推广链接需要 {money_str(price)} TON",
                status=400,
            )
        link = await self._find_or_create_link(entity)
        self._ensure_link_available(link)
        description = f"开通推广链接：{self._link_display_name(link)}"
        try:
            _, transaction, newly_assigned = (
                await self._store.purchase_portal_link(
                    int(user_id),
                    int(link["id"]),
                    price=price,
                    description=description,
                )
            )
        except InsufficientPortalBalance:
            raise ToolError(
                "PORTAL_BALANCE_LOW",
                f"余额不足，开通推广链接需要 {money_str(price)} TON",
                status=400,
            ) from None
        except StoreError as exc:
            if "inactive" in str(exc):
                raise ToolError(
                    "PORTAL_LINK_UNAVAILABLE",
                    "该链接暂不可用，请联系客服",
                    status=400,
                ) from None
            raise ToolError(
                "PORTAL_LINK_NOT_FOUND", "推广链接不存在", status=404
            ) from None
        updated = await self._store.get_portal_user(int(user_id)) or user
        return {
            "link": self._public_link(link),
            "purchased": newly_assigned,
            "price_ton": money_str(price if newly_assigned else 0),
            "balance_ton": money_str(updated.get("balance_ton") or "0"),
            "transaction": (
                self._public_transaction(transaction)
                if transaction is not None
                else None
            ),
        }

    async def link_avatar(
        self, user_id: int, link_id: int
    ) -> tuple[bytes, str]:
        """Serve a cached channel/bot avatar for the portal preview."""
        await self._user(user_id)
        link = await self._store.get_portal_link(link_id)
        if link is None or not await self._store.portal_user_can_use_link(
            user_id, link_id
        ):
            raise ToolError(
                "PORTAL_LINK_NOT_FOUND", "推广链接不存在", status=404
            )
        kind = str(link.get("kind") or "")
        entity_id = int(link.get("entity_id") or 0)
        photo: dict[str, Any] | None = None
        if kind == "channel" and entity_id > 0:
            photo = await self._store.get_entity_photo(
                "channel", entity_id, "avatar"
            )
        elif kind == "bot" and entity_id > 0:
            bot_row_id = await self._store.get_managed_bot_row_id(entity_id)
            if bot_row_id:
                photo = await self._store.get_entity_photo(
                    "bot", bot_row_id, "avatar"
                )
        if photo and photo.get("data"):
            return bytes(photo["data"]), str(
                photo.get("media_type") or "image/jpeg"
            )
        raise ToolError(
            "PORTAL_AVATAR_NOT_FOUND", "推广对象头像不存在", status=404
        )

    async def list_transactions(
        self, user_id: int, *, limit: int = 200, days: int = 30
    ) -> list[dict[str, Any]]:
        await self._user(user_id)
        since = None
        if days > 0:
            since = (
                datetime.now(UTC) - timedelta(days=days)
            ).isoformat(timespec="seconds")
        rows = await self._store.list_portal_transactions(
            user_id, limit=limit, since=since
        )
        return [self._public_transaction(row) for row in rows]

    # ---- USDT (TRC20) recharge -------------------------------------------

    async def recharge_overview(self, user_id: int) -> dict[str, Any]:
        await self._user(user_id)
        config = await self._recharge_config()
        if self._recharge is None:
            return {"config": config, "orders": []}
        return {
            "config": config,
            "orders": await self._recharge.list_orders(user_id, limit=20),
        }

    async def create_recharge_order(
        self, user_id: int, amount: object
    ) -> dict[str, Any]:
        await self._user(user_id)
        if self._recharge is None:
            raise ToolError(
                "RECHARGE_DISABLED", "自动充值暂未开放", status=400
            )
        return await self._recharge.create_order(user_id, amount)

    async def get_recharge_order(
        self, user_id: int, order_id: int
    ) -> dict[str, Any]:
        await self._user(user_id)
        if self._recharge is None:
            raise ToolError(
                "RECHARGE_DISABLED", "自动充值暂未开放", status=400
            )
        return await self._recharge.get_order(user_id, order_id)

    # ---- AI image --------------------------------------------------------

    async def generate_ai_image(
        self,
        user_id: int,
        *,
        title: str = "",
        subtitle: str = "",
        style: str = "tech",
        theme_color: str = "auto",
        layout: str = "left",
        scene: str = "",
        variation: int = 0,
    ) -> dict[str, Any]:
        user = await self._user(user_id)
        clean_title = " ".join((title or "").split())
        clean_subtitle = " ".join((subtitle or "").split())
        if not clean_title:
            raise ToolError(
                "PORTAL_AI_TITLE_REQUIRED", "请填写大标题", status=400
            )
        if len(clean_title) > 30:
            raise ToolError(
                "PORTAL_AI_TITLE_TOO_LONG", "大标题不能超过 30 个字符", status=400
            )
        if len(clean_subtitle) > 60:
            raise ToolError(
                "PORTAL_AI_SUBTITLE_TOO_LONG",
                "小标题不能超过 60 个字符",
                status=400,
            )
        if self._ai is None:
            raise ToolError(
                "PORTAL_AI_UNAVAILABLE",
                "AI 生图服务暂不可用，请稍后再试",
                status=503,
            )
        try:
            config = await self._ai.config()
        except Exception:  # noqa: BLE001
            config = {}
        providers = config.get("providers") or {}
        provider = str(config.get("default_provider") or "")
        if not provider or not providers.get(provider, {}).get("configured"):
            raise ToolError(
                "PORTAL_AI_NOT_CONFIGURED",
                "AI 生图服务尚未配置，请使用上传图片或联系管理员",
                status=409,
            )
        from app.channel_tool.ai_image import SEEDREAM_PROVIDER

        # Seedream can render the titles directly. Other providers cannot, so
        # feed the titles as scene guidance instead of asking the user for a
        # separate "picture content" prompt.
        extra = ""
        if provider != SEEDREAM_PROVIDER:
            extra = "；".join(
                part for part in (clean_title, clean_subtitle) if part
            )
        price = self._image_price()
        transaction = None
        if price > 0:
            try:
                _, transaction = await self._store.adjust_portal_balance(
                    user_id,
                    -price,
                    kind="ai_image",
                    description="AI 生成广告图片 1 张",
                )
            except InsufficientPortalBalance as exc:
                raise ToolError(
                    "PORTAL_BALANCE_LOW", str(exc), status=400
                ) from None
        try:
            generated = await self._ai.generate(
                provider=provider,
                target="ad_photo",
                title=clean_title,
                subtitle=clean_subtitle,
                theme_color=theme_color,
                style=style,
                layout=layout,
                scene=scene,
                extra=extra,
                show_text=True,
                variation=variation,
            )
            data, media_type = _decode_data_url(
                str(generated.get("data_url") or "")
            )
            asset = await self._store.create_portal_asset(
                user_id, data, media_type, price_ton=price
            )
        except ToolError:
            if price > 0:
                await self._safe_refund(
                    user_id,
                    price,
                    description="AI 生图失败退款",
                )
            raise
        except Exception:
            if price > 0:
                await self._safe_refund(
                    user_id,
                    price,
                    description="AI 生图失败退款",
                )
            raise
        refreshed = await self._store.get_portal_user(user_id) or user
        return {
            "asset_id": int(asset["id"]),
            "data_url": str(generated.get("data_url") or ""),
            "media_type": media_type,
            "price_ton": money_str(price),
            "balance_ton": money_str(refreshed.get("balance_ton") or "0"),
            "transaction": self._public_transaction(transaction)
            if transaction
            else None,
        }

    async def _safe_refund(
        self, user_id: int, amount: Decimal, *, description: str
    ) -> None:
        try:
            await self._store.adjust_portal_balance(
                user_id, amount, kind="refund", description=description
            )
        except Exception:  # noqa: BLE001 - never mask the original error
            logger.exception("portal_refund_failed", user_id=user_id)

    # ---- review-rate limits ----------------------------------------------

    @staticmethod
    def _link_display_name(link: dict[str, Any]) -> str:
        return str(
            link.get("title") or link.get("username") or link.get("id") or ""
        ).strip()

    def _link_ad_limit_message(self, limit: int, link_name: str = "") -> str:
        clean_name = (link_name or "").strip()
        if clean_name:
            return (
                f"该链接 {clean_name} 已创建 {limit} 条广告达到上限，"
                "请删除一条该链接的广告再尝试"
            )
        return (
            f"该链接已创建 {limit} 条广告达到上限，"
            "请删除一条该链接的广告再尝试"
        )

    def _local_time(self, value: datetime) -> str:
        try:
            zone = ZoneInfo(self._settings.default_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("Asia/Shanghai")
        return value.astimezone(zone).strftime("%m-%d %H:%M")

    async def _reserve_action(
        self,
        user_id: int,
        *,
        action: str,
        cooldown_seconds: int,
        limit_24h: int,
        link_id: int | None = None,
        order_id: int | None = None,
    ) -> dict[str, Any]:
        event, deny, wait = await self._store.reserve_portal_action(
            user_id=user_id,
            link_id=link_id,
            action=action,
            order_id=order_id,
            cooldown_seconds=int(cooldown_seconds or 0),
            limit_24h=int(limit_24h or 0),
        )
        if deny == "cooldown":
            raise ToolError(
                "PORTAL_RATE_LIMITED",
                f"该推广链接操作过于频繁，请等待 {wait} 秒后再试",
                status=429,
                wait_seconds=wait,
            )
        if deny == "limit":
            retry_at = datetime.now(UTC) + timedelta(seconds=wait)
            raise ToolError(
                "PORTAL_REVIEW_LIMIT",
                "该推广链接 24 小时内创建或提交审核的次数"
                f"已达上限（{limit_24h} 次），"
                f"请于 {self._local_time(retry_at)} 后再试",
                status=429,
                wait_seconds=wait,
            )
        if event is None:
            raise ToolError(
                "PORTAL_RATE_LIMITED",
                "该推广链接操作过于频繁，请稍后再试",
                status=429,
            )
        return event

    async def _release_action(self, event: dict[str, Any] | None) -> None:
        if not event:
            return
        try:
            await self._store.release_portal_action(int(event["id"]))
        except Exception:  # noqa: BLE001 - never mask the original error
            logger.warning(
                "portal_action_release_failed", event_id=event.get("id")
            )

    # ---- target channels -------------------------------------------------

    async def target_options(self) -> dict[str, Any]:
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE",
                "投流服务暂不可用，请稍后再试",
                status=503,
            )
        getter = getattr(self._ads, "target_options", None)
        if getter is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE",
                "投流服务暂不可用，请稍后再试",
                status=503,
            )
        options = await getter()
        return options if isinstance(options, dict) else {}

    async def search_target_locations(
        self, country_code: str, query: str
    ) -> dict[str, Any]:
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE",
                "投流服务暂不可用，请稍后再试",
                status=503,
            )
        search = getattr(self._ads, "search_target_locations", None)
        if search is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE",
                "投流服务暂不可用，请稍后再试",
                status=503,
            )
        result = await search(country_code, query)
        return result if isinstance(result, dict) else {}

    async def resolve_targets(
        self,
        raw: str,
        *,
        user_id: int | None = None,
        for_excluding: bool = False,
        kind: str = "channels",
    ) -> dict[str, Any]:
        """Parse all target links in one request and resolve them server-side.

        The Ads API only exposes a single-channel lookup, so deduplicating the
        user input and letting AdsService cache lookups is the best way to
        keep request volume low.  The frontend also only sends newly typed
        links, so re-parsing after adding one more channel is cheap.
        """
        if user_id is not None:
            await self._user(user_id)
        clean_kind = (kind or "channels").strip().lower()
        if clean_kind not in {"channels", "bots"}:
            raise ToolError(
                "PORTAL_TARGET_TYPE_INVALID",
                "不支持的投放目标类型",
                status=400,
            )
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE",
                "投流服务暂不可用，请稍后再试",
                status=503,
            )
        if clean_kind == "bots":
            from app.channel_tool.ads_service import parse_target_bots

            bots = parse_target_bots(raw)
            account = await self._first_account()
            resolver = getattr(self._ads, "resolve_bots", None)
            if resolver is None:
                raise ToolError(
                    "PORTAL_ADS_UNAVAILABLE",
                    "投流服务暂不可用，请稍后再试",
                    status=503,
                )
            resolved = await resolver(
                str(account.account_id),
                bot_links="\n".join(bots),
            )
            found_bots: list[dict[str, Any]] = []
            for item in resolved.get("targets") or []:
                found_bots.append(
                    {
                        "channel": str(
                            item.get("channel") or item.get("bot") or ""
                        ),
                        "bot": str(
                            item.get("bot") or item.get("channel") or ""
                        ),
                        "bot_id": int(item.get("bot_id") or 0),
                        "title": str(item.get("title") or ""),
                        "username": str(item.get("username") or ""),
                        "photo_url": str(item.get("photo_url") or ""),
                        "kind": "bot",
                        "ok": True,
                    }
                )
            bot_errors = [
                {
                    "channel": str(
                        item.get("channel") or item.get("bot") or ""
                    ),
                    "code": str(item.get("code") or ""),
                    "message": str(item.get("message") or "机器人解析失败"),
                    "ok": False,
                }
                for item in resolved.get("target_errors") or []
            ]
            return {
                "requested": len(bots),
                "channels": found_bots,
                "errors": bot_errors,
                "kind": "bots",
            }

        from app.channel_tool.ads_service import (
            AD_RESOLVE_CHANNEL_MAX,
            parse_target_channels,
        )

        channels = parse_target_channels(
            raw, max_count=AD_RESOLVE_CHANNEL_MAX
        )
        account = await self._first_account()
        resolve_kwargs: dict[str, Any] = {
            "channel_links": "\n".join(channels),
            "max_channels": AD_RESOLVE_CHANNEL_MAX,
        }
        if for_excluding:
            resolve_kwargs["for_excluding"] = True
        resolved = await self._ads.resolve_channels(
            str(account.account_id),
            **resolve_kwargs,
        )
        found: list[dict[str, Any]] = []
        for item in resolved.get("targets") or []:
            found.append(
                {
                    "channel": str(item.get("channel") or ""),
                    "channel_id": int(item.get("channel_id") or 0),
                    "title": str(item.get("title") or ""),
                    "username": str(item.get("username") or ""),
                    "photo_url": str(item.get("photo_url") or ""),
                    "ok": True,
                }
            )
        errors = [
            {
                "channel": str(item.get("channel") or ""),
                "code": str(item.get("code") or ""),
                "message": str(item.get("message") or "频道解析失败"),
                "ok": False,
            }
            for item in resolved.get("target_errors") or []
        ]
        return {
            "requested": len(channels),
            "channels": found,
            "errors": errors,
        }

    async def _first_account(self) -> Any:
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE",
                "投流服务暂不可用，请稍后再试",
                status=503,
            )
        accounts, _ = await self._ads.list_accounts()
        for account in accounts:
            if str(getattr(account, "account_id", "") or ""):
                return account
        raise ToolError(
            "PORTAL_NO_ADS_ACCOUNT",
            "暂无可用的投流账号，请联系管理员",
            status=409,
        )

    # ---- order creation --------------------------------------------------

    async def _choose_account(
        self, ordered_budget: Decimal, channels: list[str]
    ) -> Any:
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE",
                "投流服务暂不可用，请稍后再试",
                status=503,
            )
        accounts, _ = await self._ads.list_accounts()
        accounts = [
            account
            for account in accounts
            if str(getattr(account, "account_id", "") or "")
        ]
        if not accounts:
            raise ToolError(
                "PORTAL_NO_ADS_ACCOUNT",
                "暂无可用的投流账号，请联系管理员",
                status=409,
            )
        loads = await self._store.portal_account_loads()
        # Channels that already have an ad under an account stay with that
        # account; only then does the least-loaded rule decide.
        affinity = await self._store.portal_account_affinity(channels)
        affordable = [
            account
            for account in accounts
            if to_money(getattr(account, "remaining_budget", 0))
            >= ordered_budget
        ]
        pool = affordable or accounts
        pool.sort(
            key=lambda account: (
                -affinity.get(str(account.account_id), 0),
                loads.get(str(account.account_id), 0),
                -float(getattr(account, "remaining_budget", 0) or 0),
                str(getattr(account, "title", "")).lower(),
            )
        )
        return pool[0]

    async def create_order(
        self,
        user_id: int,
        *,
        link_id: int,
        title: str,
        text: str,
        cpm: object,
        budget: object,
        target_type: str = "channels",
        target_config: str = "{}",
        target_channels: str = "",
        impression_frequency: int | None = None,
        photo_asset_id: int | None = None,
        photo_data: bytes | None = None,
        show_userpic: bool = False,
        copy_of_order_id: int | None = None,
        is_paused: bool = False,
        request_key: str | None = None,
    ) -> dict[str, Any]:
        user = await self._user(user_id)
        if request_key:
            existing = await self._store.portal_order_by_request(user_id, request_key)
            if existing is not None:
                return {
                    "order": self._public_order(existing),
                    "balance_ton": money_str(user["balance_ton"]),
                }
        link = await self._store.get_portal_link(link_id)
        if link is None:
            raise ToolError("PORTAL_LINK_NOT_FOUND", "推广链接不存在", status=404)
        if not await self._store.portal_user_can_use_link(user_id, link_id):
            raise ToolError(
                "PORTAL_LINK_FORBIDDEN",
                "该推广链接未分配给当前用户",
                status=403,
            )
        clean_target_type = (target_type or "channels").strip().lower()
        if clean_target_type not in {"channels", "users", "bots"}:
            raise ToolError(
                "PORTAL_TARGET_TYPE_INVALID",
                "不支持的投放目标类型",
                status=400,
            )
        from app.channel_tool.ads_service import (
            parse_target_channels,
            validate_ad_url,
            validate_single_line,
        )

        targets: list[str] = []
        prepared_target_config: dict[str, Any] = {}
        if clean_target_type == "users":
            if self._ads is None or not hasattr(
                self._ads, "prepare_user_target"
            ):
                raise ToolError(
                    "PORTAL_ADS_UNAVAILABLE",
                    "投流服务暂不可用，请稍后再试",
                    status=503,
                )
            prepared_target_config = await self._ads.prepare_user_target(
                target_config
            )
        elif clean_target_type == "bots":
            if self._ads is None or not hasattr(
                self._ads, "prepare_bot_target"
            ):
                raise ToolError(
                    "PORTAL_ADS_UNAVAILABLE",
                    "投流服务暂不可用，请稍后再试",
                    status=503,
                )
            prepared_target_config = await self._ads.prepare_bot_target(
                target_config
            )
        else:
            raw_targets = (target_channels or "").strip()
            if not raw_targets:
                raise ToolError(
                    "PORTAL_TARGETS_REQUIRED",
                    "请填写并解析至少一个目标频道",
                    status=400,
                )
            targets = parse_target_channels(raw_targets)

        link_url = validate_ad_url(str(link.get("url") or ""))
        clean_title = validate_single_line(
            (title or "").strip(), "订单名称/广告标题"
        )
        clean_text = validate_single_line((text or "").strip(), "广告文案")
        if not clean_title:
            raise ToolError("PORTAL_TITLE_REQUIRED", "请填写订单名称", status=400)
        if len(clean_title.encode("utf-8")) > _PORTAL_AD_TITLE_MAX_BYTES:
            raise ToolError(
                "PORTAL_TITLE_TOO_LONG",
                "订单名称不能超过 128 字节（约 42 个汉字）",
                status=400,
            )
        if not clean_text:
            raise ToolError("PORTAL_TEXT_REQUIRED", "请填写广告文案", status=400)
        if len(clean_text) > _PORTAL_AD_TEXT_MAX:
            raise ToolError(
                "PORTAL_TEXT_TOO_LONG",
                "广告文案不能超过 160 个字符",
                status=400,
            )
        clean_cpm = to_money(cpm)
        clean_budget = to_money(budget)
        if clean_cpm < to_money(self._settings.portal_min_cpm_gram):
            raise ToolError(
                "PORTAL_CPM_TOO_LOW",
                f"CPM 不能低于 {money_str(self._settings.portal_min_cpm_gram)} "
                f"{self._currency()}",
                status=400,
            )
        if clean_cpm > to_money(self._settings.portal_max_cpm_gram):
            raise ToolError(
                "PORTAL_CPM_TOO_HIGH", "CPM 超出允许范围", status=400
            )
        if clean_budget < to_money(self._settings.portal_min_budget_gram):
            raise ToolError(
                "PORTAL_BUDGET_TOO_LOW",
                f"初始预算不能低于 "
                f"{money_str(self._settings.portal_min_budget_gram)} TON",
                status=400,
            )
        if clean_budget > to_money(self._settings.portal_max_budget_gram):
            raise ToolError(
                "PORTAL_BUDGET_TOO_HIGH", "初始预算超出允许范围", status=400
            )
        ordered_cpm = max(
            self._ordered(clean_cpm),
            to_money(self._settings.portal_min_ordered_cpm_gram),
        )
        ordered_budget = self._ordered(clean_budget)
        if to_money(user.get("balance_ton") or "0") < clean_budget:
            raise ToolError(
                "PORTAL_BALANCE_LOW",
                f"余额不足：当前 "
                f"{money_str(user.get('balance_ton') or '0')} TON，"
                f"本次预算需要 {money_str(clean_budget)} TON",
                status=400,
            )
        if impression_frequency is not None and not (
            1 <= int(impression_frequency) <= 4
        ):
            raise ToolError(
                "PORTAL_FREQUENCY_INVALID",
                "每日展示次数必须在 1–4 之间",
                status=400,
            )
        ad_limit = int(self._settings.portal_max_ads_per_link or 0)
        link_name = self._link_display_name(link)
        if ad_limit > 0:
            ad_count = await self._store.count_portal_link_ads(
                user_id, int(link["id"])
            )
            if ad_count >= ad_limit:
                raise ToolError(
                    "PORTAL_LINK_AD_LIMIT",
                    self._link_ad_limit_message(ad_limit, link_name),
                    status=400,
                )

        event = await self._reserve_action(
            user_id,
            link_id=int(link["id"]),
            action="create",
            cooldown_seconds=self._settings.portal_create_cooldown_seconds,
            limit_24h=self._settings.portal_review_limit_24h,
        )

        asset_id: int | None = None
        try:
            if photo_asset_id is not None:
                asset = await self._store.get_portal_asset(
                    int(photo_asset_id), user_id=user_id
                )
                if asset is None:
                    raise ToolError(
                        "PORTAL_IMAGE_NOT_FOUND", "广告图片不存在", status=404
                    )
                photo_data = bytes(asset["data"])
                asset_id = int(asset["id"])
            elif photo_data:
                if len(photo_data) > _IMAGE_MAX_BYTES:
                    raise ToolError(
                        "PORTAL_IMAGE_TOO_LARGE",
                        "广告图片不能超过 12 MB",
                        status=400,
                    )
                asset = await self._store.create_portal_asset(
                    user_id,
                    photo_data,
                    _image_media_type(photo_data),
                    price_ton="0",
                )
                asset_id = int(asset["id"])

            account = await self._choose_account(ordered_budget, targets)
            account_id = str(account.account_id)
            order, _ = await self._store.create_portal_order(
                user_id=user_id,
                source="portal",
                copy_of_order_id=copy_of_order_id,
                link_id=int(link["id"]),
                link_title=str(link.get("title") or ""),
                link_url=link_url,
                ads_account_id=account_id,
                ads_token_id=int(getattr(account, "token_row_id", 0) or 0)
                or None,
                ads_account_title=str(getattr(account, "title", "") or ""),
                the_title=clean_title,
                text=clean_text,
                promote_url=link_url,
                target_type=clean_target_type,
                target_config=json.dumps(
                    prepared_target_config, ensure_ascii=False
                )
                if clean_target_type in {"users", "bots"}
                else "{}",
                target_channels="\n".join(targets),
                photo_asset_id=asset_id,
                photo_url="",
                cpm_input=clean_cpm,
                budget_input=clean_budget,
                cpm_ordered=ordered_cpm,
                budget_ordered=ordered_budget,
                status="creating",
                pricing_factor=self._factor(),
                hold_after_review=is_paused,
                impression_frequency=impression_frequency,
                debit_amount=clean_budget,
                debit_description=f"投流下单：{link.get('title') or '推广链接'}",
                link_ad_limit=ad_limit,
                request_key=request_key,
                create_event_id=int(event["id"]),
            )
        except sqlite3.IntegrityError:
            await self._release_action(event)
            existing = (
                await self._store.portal_order_by_request(user_id, request_key)
                if request_key
                else None
            )
            if existing is None:
                raise
            current = await self._user(user_id)
            return {
                "order": self._public_order(existing),
                "balance_ton": money_str(current["balance_ton"]),
            }
        except InsufficientPortalBalance as exc:
            await self._release_action(event)
            raise ToolError("PORTAL_BALANCE_LOW", str(exc), status=400) from None
        except PortalLinkAdLimitExceeded as exc:
            await self._release_action(event)
            raise ToolError(
                "PORTAL_LINK_AD_LIMIT",
                self._link_ad_limit_message(exc.limit, link_name),
                status=400,
            ) from None
        except Exception:
            await self._release_action(event)
            raise
        order_id = int(order["id"])
        try:
            created = await self._ads.create_ad(
                account_id,
                title=clean_title,
                text=clean_text,
                promote_url=link_url,
                cpm=float(ordered_cpm),
                initial_budget=float(ordered_budget),
                channel_links="\n".join(targets),
                target_type=clean_target_type,
                target_config=prepared_target_config
                if clean_target_type in {"users", "bots"}
                else None,
                photo_data=photo_data,
                show_userpic=bool(show_userpic and not photo_data),
                impression_frequency=impression_frequency,
                is_paused=is_paused,
                submit_for_review=False,
            )
        except Exception as exc:
            message = str(exc)[:500] or "Telegram Ads 创建失败"
            if self._definitive_ads_rejection(exc) or (
                isinstance(exc, ToolError) and exc.code == "ADS_PHOTO_UPLOAD_FAILED"
            ):
                await self._store.close_portal_order(
                    order_id, refund=clean_budget, upstream_status="rejected",
                    final_status="failed", reason=f"投流订单 #{order_id} 创建失败退款",
                )
                raise
            updated = await self._store.update_portal_order(
                order_id, status="reconciling", error=message
            )
            logger.warning("portal_creation_needs_reconciliation", order_id=order_id)
        else:
            fields = self._ad_fields(created)
            ad_id = int(created.get("ad_id") or 0)
            fields["ad_id"] = ad_id or None
            if not ad_id:
                fields.update(status="reconciling", error="Telegram Ads 未返回广告 ID")
            updated = await self._store.update_portal_order(order_id, **fields)
            if ad_id and fields["status"] == "ready_for_review":
                try:
                    submitted = await self._ads.ad_action(account_id, ad_id, "submit_review")
                except Exception:
                    logger.warning("portal_submit_needs_refresh", order_id=order_id)
                else:
                    submitted_fields = self._ad_fields(submitted)
                    if submitted_fields["status"] != "unknown":
                        updated = await self._store.update_portal_order(
                            order_id, expected_version=int((updated or order)["version"]),
                            **submitted_fields,
                        )
        refreshed = await self._store.get_portal_user(user_id) or user
        return {
            "order": self._public_order(updated or order),
            "balance_ton": money_str(refreshed.get("balance_ton") or "0"),
        }

    async def create_order_from_shared(
        self,
        user_id: int,
        shared_order_id: int,
        *,
        link_id: int,
        title: str,
        cpm: object,
        budget: object,
        target_type: str = "channels",
        target_config: str = "{}",
        target_channels: str = "",
        impression_frequency: int | None = None,
        is_paused: bool = False,
        request_key: str | None = None,
    ) -> dict[str, Any]:
        """Copy a shared official ad into a user-owned order.

        The shared ad's text and image stay read-only; the user supplies their
        own promotion link, budget, CPM, target channels and frequency.
        """
        user = await self._user(user_id)
        if request_key:
            existing = await self._store.portal_order_by_request(user_id, request_key)
            if existing is not None:
                return {
                    "order": self._public_order(existing),
                    "balance_ton": money_str(user["balance_ton"]),
                }
        shared = await self._store.get_portal_order(shared_order_id)
        if (
            shared is None
            or int(shared["user_id"]) != int(user_id)
            or str(shared.get("source") or "") != "admin_share"
        ):
            raise ToolError(
                "PORTAL_ORDER_NOT_FOUND", "共享投流不存在", status=404
            )
        if shared.get("revoked_at"):
            raise ToolError(
                "PORTAL_ORDER_NOT_FOUND", "共享投流不存在", status=404
            )
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
            )
        shared = await self._sync_one(shared)
        text = str(shared.get("text") or "").strip()
        if not text:
            raise ToolError(
                "PORTAL_COPY_TEXT_EMPTY",
                "共享投流没有可复制的广告文案",
                status=409,
            )
        photo_data: bytes | None = None
        photo_url = str(shared.get("photo_url") or "")
        if photo_url:
            try:
                photo_data, _media_type = await self._ads.fetch_ad_photo(
                    photo_url
                )
            except Exception:  # noqa: BLE001 - keep the copy consistent
                raise ToolError(
                    "PORTAL_COPY_PHOTO_FAILED",
                    "共享广告图片获取失败，请稍后重试",
                    status=502,
                ) from None
        return await self.create_order(
            user_id,
            link_id=link_id,
            title=title,
            text=text,
            cpm=cpm,
            budget=budget,
            target_type=target_type,
            target_config=target_config,
            target_channels=target_channels,
            impression_frequency=impression_frequency,
            photo_data=photo_data,
            show_userpic=not photo_data,
            copy_of_order_id=shared_order_id,
            is_paused=is_paused,
            request_key=request_key,
        )

    async def add_order_budget(
        self,
        user_id: int,
        order_id: int,
        budget: object,
    ) -> dict[str, Any]:
        lock = self._order_locks.setdefault(order_id, asyncio.Lock())
        async with lock:
            return await self._add_order_budget(user_id, order_id, budget)

    async def _add_order_budget(
        self, user_id: int, order_id: int, budget: object,
    ) -> dict[str, Any]:
        """Increase a portal order's total budget without re-reviewing it."""
        user = await self._user(user_id)
        order = await self._store.get_portal_order(order_id)
        if order is None or int(order["user_id"]) != int(user_id):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if order.get("revoked_at"):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if str(order.get("source") or "") == "admin_share":
            raise ToolError(
                "PORTAL_ORDER_READ_ONLY",
                "共享投流只能查看和复制，广告的编辑、暂停和删除由创建者操作",
                status=403,
            )
        status = str(order.get("status") or "")
        if status in {
            "deleted",
            "failed",
            "revoked",
            "completed",
            "reconciling",
            "unknown",
        }:
            raise ToolError(
                "PORTAL_ORDER_NOT_READY",
                f"当前状态为「{_order_status_label(status)}」，不能追加预算",
                status=409,
            )
        ad_id = int(order.get("ad_id") or 0)
        account_id = str(order.get("ads_account_id") or "")
        if ad_id <= 0 or not account_id:
            raise ToolError(
                "PORTAL_ORDER_NOT_READY", "订单还没有生成广告", status=409
            )
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
            )
        new_budget = to_money(budget)
        old_budget = to_money(order.get("budget_input") or "0")
        delta = new_budget - old_budget
        if delta == 0 and order.get("last_budget_operation_key"):
            return {
                "order": self._public_order(order),
                "balance_ton": money_str(user["balance_ton"]),
                "added_ton": money_str(order["last_budget_debit"]),
            }
        if delta <= 0:
            raise ToolError(
                "PORTAL_BUDGET_NOT_INCREASE",
                "新的总预算必须大于当前预算",
                status=400,
            )
        if delta < to_money("0.01"):
            raise ToolError(
                "PORTAL_BUDGET_TOO_SMALL",
                "每次至少追加 0.01 TON",
                status=400,
            )
        if new_budget > to_money(self._settings.portal_max_budget_gram):
            raise ToolError(
                "PORTAL_BUDGET_TOO_HIGH",
                "追加后的总预算超出允许范围",
                status=400,
            )
        factor = self._factor_for(order) or Decimal("1")
        try:
            change = await self._store.begin_portal_budget_change(
                order_id, operation_key=f"portal-budget-{order_id}-{uuid.uuid4().hex}",
                target=new_budget, factor=factor,
            )
        except InsufficientPortalBalance as exc:
            raise ToolError("PORTAL_BALANCE_LOW", str(exc), status=400) from None
        if change is None or to_money(change["target_budget"]) != new_budget:
            raise ToolError(
                "PORTAL_BUDGET_CONFLICT", "预算已变更或有待核对的追加，请刷新订单", status=409
            )
        operation_key = str(change["operation_key"])
        delta = to_money(change["debit"])
        if not change["fresh"] and (
            not change["created_at"]
            or datetime.now(UTC) - datetime.fromisoformat(change["created_at"])
            > timedelta(minutes=5)
        ):
            raise ToolError(
                "PORTAL_BUDGET_PENDING", "预算追加需要人工核对，请联系管理员", status=409,
            )
        try:
            ad = await self._ads.increase_ad_budget(
                account_id, ad_id, float(to_money(change["upstream_delta"])),
                idempotency_key=operation_key,
            )
        except Exception as exc:
            if change["fresh"] and self._definitive_ads_rejection(exc):
                await self._store.finish_portal_budget_change(
                    order_id, operation_key, applied=False
                )
                raise
            logger.warning("portal_budget_needs_reconciliation", order_id=order_id)
            raise ToolError(
                "PORTAL_BUDGET_PENDING", "预算追加待确认，请使用相同目标预算重试",
                status=503,
            ) from None
        updated = await self._store.finish_portal_budget_change(
            order_id, operation_key, applied=True
        )
        fields = self._ad_fields(ad)
        if updated is not None and fields["status"] != "unknown" and not updated["deleted_at"]:
            updated = await self._store.update_portal_order(
                order_id, expected_version=int(updated["version"]), **fields
            )
        refreshed = await self._store.get_portal_user(user_id) or user
        return {
            "order": self._public_order(updated or order),
            "balance_ton": money_str(refreshed.get("balance_ton") or "0"),
            "added_ton": money_str(delta),
        }

    # ---- order sync ------------------------------------------------------

    @staticmethod
    def _definitive_ads_rejection(exc: Exception) -> bool:
        if not isinstance(exc, ToolError):
            return False
        if exc.code == "ADS_API_ERROR":
            return bool((exc.details or {}).get("api_code"))
        return exc.code == "ADS_RATE_LIMITED" or exc.status in {400, 401, 403, 404, 422}

    @staticmethod
    def _local_status(ad: dict[str, Any]) -> str:
        status = str(ad.get("status") or "")
        if status not in _PORTAL_STATUS_LABELS:
            return "unknown"
        if status in {"active", "on_hold"} and ad.get("is_paused"):
            return "paused"
        return status

    def _ad_fields(self, ad: dict[str, Any]) -> dict[str, Any]:
        decline = ad.get("decline_reason")
        decline_text = (
            json.dumps(decline, ensure_ascii=False)
            if isinstance(decline, dict)
            else ""
        )
        photo = ad.get("photo") if isinstance(ad, dict) else None
        photo_url = (
            str(photo.get("photo_url") or "") if isinstance(photo, dict) else ""
        )
        fields = {
            "status": self._local_status(ad),
            "upstream_status": str(ad.get("status") or ""),
            "impression_frequency": ad.get("impression_frequency"),
            "spent_budget": money_str(ad.get("spent_budget") or "0"),
            "remaining_budget": money_str(ad.get("remaining_budget") or "0"),
            "views": int(ad.get("views") or 0),
            "clicks": int(ad.get("clicks") or 0),
            "opens": int(ad.get("opens") or 0),
            "decline_reason": decline_text,
            "photo_url": photo_url,
            "last_synced_at": _now(),
        }
        if ad.get("budget_known") is False:
            fields.pop("spent_budget")
            fields.pop("remaining_budget")
        return fields

    async def _sync_one(
        self, order: dict[str, Any], upstream_ad: Any = _FETCH_AD,
    ) -> dict[str, Any]:
        if self._ads is None or order.get("deleted_at") or order.get("revoked_at"):
            return order
        if str(order.get("status") or "") in _TERMINAL_STATUSES:
            return order
        ad_id = int(order.get("ad_id") or 0)
        account_id = str(order.get("ads_account_id") or "")
        if ad_id <= 0 or not account_id:
            return order
        await self._store.mark_portal_sync_attempt(int(order["id"]))
        try:
            ad = (
                await self._ads.get_ad(account_id, ad_id)
                if upstream_ad is _FETCH_AD
                else upstream_ad
            )
        except ToolError as exc:
            logger.warning("portal_ads_sync_failed", order_id=order["id"], code=exc.code)
            return order
        if ad is None or str(ad.get("status") or "") == "deleted":
            return await self._close_missing_order(order)
        if self._local_status(ad) == "unknown" or order.get("delete_state"):
            return order
        fields = self._ad_fields(ad)
        if str(order.get("source") or "") == "admin_share":
            fields.update(
                {
                    "title": str(ad.get("title") or ""),
                    "text": str(ad.get("text") or ""),
                    "promote_url": str(ad.get("promote_url") or ""),
                    "cpm_input": money_str(ad.get("cpm") or "0"),
                    "cpm_ordered": money_str(ad.get("cpm") or "0"),
                }
            )
        if order.get("hold_after_review") and self._local_status(ad) == "active":
            try:
                ad = await self._ads.ad_action(account_id, ad_id, "pause")
            except Exception:  # noqa: BLE001 - retry on the next sync
                logger.warning(
                    "portal_hold_pause_failed", order_id=order.get("id")
                )
            else:
                logger.info(
                    "portal_hold_pause_applied", order_id=order.get("id")
                )
                if self._local_status(ad) != "unknown":
                    fields.update(self._ad_fields(ad))
        source = str(order.get("source") or "")
        if (
            source in {"admin_share", "admin_transfer"}
            and not str(order.get("target_channels") or "").strip()
        ):
            targets = await self._ad_target_channels(account_id, ad_id)
            if targets:
                fields["target_channels"] = targets
        if source in {"admin_share", "admin_transfer"} and str(
            order.get("link_title") or ""
        ) in {"", "官方投流", "官方转让"}:
            promote_title = await self._promote_title(
                str(
                    order.get("promote_url")
                    or ad.get("promote_url")
                    or ""
                )
            )
            if promote_title:
                fields["link_title"] = promote_title
        updated = await self._store.update_portal_order(
            int(order["id"]), expected_version=int(order["version"]), **fields
        )
        return updated or order

    async def _close_missing_order(self, order: dict[str, Any]) -> dict[str, Any]:
        if str(order.get("source") or "") == "admin_share":
            updated, _, _, _ = await self._store.close_portal_order(
                int(order["id"]), upstream_status="missing",
                expected_version=int(order["version"]),
            )
        else:
            updated = await self._store.update_portal_order(
                int(order["id"]), expected_version=int(order["version"]),
                status="reconciling", upstream_status="missing",
                error="广告无法确认，剩余预算待核对",
            )
        return updated or order

    async def list_orders(
        self, user_id: int, *, limit: int = 30, before_id: int | None = None,
    ) -> list[dict[str, Any]]:
        await self._user(user_id)
        rows = await self._store.list_portal_orders(
            user_id=user_id, limit=limit, before_id=before_id,
        )
        return [self._public_order(row) for row in rows]

    async def get_order(
        self, user_id: int, order_id: int, *, sync: bool = True
    ) -> dict[str, Any]:
        await self._user(user_id)
        order = await self._store.get_portal_order(order_id)
        if order is None or int(order["user_id"]) != int(user_id):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if order.get("revoked_at"):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if sync:
            order = await self._sync_one(order)
        return self._public_order(order)

    async def order_action(
        self, user_id: int, order_id: int, action: str
    ) -> dict[str, Any]:
        lock = self._order_locks.setdefault(order_id, asyncio.Lock())
        async with lock:
            return await self._order_action(user_id, order_id, action)

    async def _order_action(
        self, user_id: int, order_id: int, action: str, *, actor: str = "",
    ) -> dict[str, Any]:
        if not actor:
            await self._user(user_id)
        order = await self._store.get_portal_order(order_id)
        if order is None or int(order["user_id"]) != int(user_id):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if order.get("revoked_at"):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if action == "refresh":
            synced = await self._sync_one(order)
            return {"order": self._public_order(synced)}
        if str(order.get("source") or "") == "admin_share":
            if action in {"delete", "remove_share"}:
                updated = await self._store.update_portal_order(
                    order_id,
                    status="revoked",
                    revoked_at=_now(),
                )
                return {
                    "order": self._public_order(updated or order),
                    "removed": True,
                }
            raise ToolError(
                "PORTAL_ORDER_READ_ONLY",
                "共享投流只能查看和复制，广告的编辑、暂停和删除由创建者操作",
                status=403,
            )
        if action == "remove_share":
            raise ToolError(
                "PORTAL_ACTION_UNKNOWN", "不支持的投流操作", status=400
            )
        if action != "delete" and (
            order.get("deleted_at") or order.get("delete_state")
            or order.get("status") in _TERMINAL_STATUSES | {"reconciling", "unknown"}
        ):
            raise ToolError("PORTAL_ORDER_NOT_READY", "订单状态暂不支持此操作", status=409)
        ad_id = int(order.get("ad_id") or 0)
        account_id = str(order.get("ads_account_id") or "")
        if ad_id <= 0 or not account_id:
            raise ToolError(
                "PORTAL_ORDER_NOT_READY", "订单还没有生成广告", status=409
            )
        if action in {"pause", "resume", "submit_review"}:
            if self._ads is None:
                raise ToolError(
                    "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
                )
            event: dict[str, Any] | None = None
            if action == "submit_review":
                event = await self._reserve_action(
                    user_id,
                    link_id=int(order.get("link_id") or 0) or None,
                    action="submit",
                    order_id=order_id,
                    cooldown_seconds=(
                        self._settings.portal_submit_cooldown_seconds
                    ),
                    limit_24h=self._settings.portal_review_limit_24h,
                )
            try:
                ad = await self._ads.ad_action(account_id, ad_id, action)
            except Exception:
                await self._release_action(event)
                raise
            fields = self._ad_fields(ad)
            if fields["status"] == "unknown":
                fields = {}
            if action in {"pause", "resume"}:
                fields["hold_after_review"] = int(action == "pause")
            updated = await self._store.update_portal_order(
                order_id, **fields
            )
            return {"order": self._public_order(updated or order)}
        if action == "delete":
            if self._ads is None:
                raise ToolError(
                    "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
                )
            claim = await self._store.begin_portal_order_delete(order_id)
            if claim is None:
                raise ToolError(
                    "PORTAL_DELETE_PENDING", "订单有待确认的操作，请刷新或联系客服", status=409
                )

            async def withdrawing(amount: float) -> None:
                await self._store.update_portal_order(
                    order_id, delete_state="withdrawing", delete_attempt_budget=money_str(amount),
                )

            async def withdrawn(amount: float) -> None:
                await self._store.update_portal_order(
                    order_id, delete_state="withdrawn", delete_returned_budget=money_str(amount),
                )

            try:
                result = await self._ads.delete_ad(
                    account_id, ad_id,
                    returned_budget=float(claim["delete_returned_budget"])
                    if claim["delete_state"] == "withdrawn" else None,
                    before_withdrawal=withdrawing, after_withdrawal=withdrawn,
                )
            except Exception as exc:
                latest = await self._store.get_portal_order(order_id)
                if latest and latest["delete_state"] == "checking":
                    await self._store.update_portal_order(
                        order_id, expected_version=int(latest["version"]), delete_state="",
                    )
                elif (
                    latest and latest["delete_state"] == "withdrawing"
                    and self._definitive_ads_rejection(exc)
                ):
                    await self._store.update_portal_order(
                        order_id, expected_version=int(latest["version"]),
                        delete_state="", delete_attempt_budget=None,
                    )
                raise
            updated, refreshed, _transaction, actual = (
                await self._store.close_portal_order(
                    order_id,
                    refund=result.get("returned_budget") or "0",
                    upstream_status="deleted",
                    reason=f"投流订单 #{order_id} 删除退款",
                    actor=actor,
                )
            )
            if updated is None:
                raise ToolError(
                    "PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404
                )
            return {
                "order": self._public_order(updated),
                "refund_ton": money_str(actual),
                "balance_ton": money_str(
                    (refreshed or {}).get("balance_ton") or "0"
                ),
            }
        raise ToolError(
            "PORTAL_ACTION_UNKNOWN", "不支持的投流操作", status=400
        )

    async def update_order(
        self,
        user_id: int,
        order_id: int,
        *,
        title: str | None = None,
        text: str | None = None,
        cpm: object | None = None,
        impression_frequency: int | None = None,
        link_id: int | None = None,
    ) -> dict[str, Any]:
        await self._user(user_id)
        order = await self._store.get_portal_order(order_id)
        if order is None or int(order["user_id"]) != int(user_id):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if order.get("revoked_at") or order.get("deleted_at"):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if str(order.get("source") or "") == "admin_share":
            raise ToolError(
                "PORTAL_ORDER_READ_ONLY",
                "共享投流只能查看和复制，广告的编辑、暂停和删除由创建者操作",
                status=403,
            )
        status = str(order.get("status") or "")
        if status == "in_review" or order.get("delete_state"):
            raise ToolError(
                "PORTAL_ORDER_IN_REVIEW",
                "广告审核中，暂不能修改",
                status=409,
            )
        approved = {"active", "paused", "on_hold", "stopped"}
        if status not in approved | {"declined", "ready_for_review"}:
            raise ToolError(
                "PORTAL_ORDER_NOT_EDITABLE",
                "当前状态的投流不能修改",
                status=409,
            )
        if (
            status in approved
            and text is not None
            and text.strip() != str(order.get("text") or "")
        ):
            raise ToolError(
                "PORTAL_ORDER_TEXT_LOCKED",
                "审核通过后不能修改广告文案；如需大改，请复制一条新广告",
                status=403,
            )
        if order.get("copy_of_order_id") and text is not None:
            if text.strip() != str(order.get("text") or ""):
                raise ToolError(
                    "PORTAL_ORDER_TEXT_LOCKED",
                    "复制订单的广告文案和图片由官方样板决定，不能修改",
                    status=403,
                )
        ad_id = int(order.get("ad_id") or 0)
        account_id = str(order.get("ads_account_id") or "")
        if ad_id <= 0 or not account_id:
            raise ToolError(
                "PORTAL_ORDER_NOT_READY", "订单还没有生成广告", status=409
            )
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
            )
        from app.channel_tool.ads_service import (
            validate_ad_url,
            validate_single_line,
        )

        clean_title = title.strip() if title is not None else None
        clean_text = text.strip() if text is not None else None
        if clean_title is not None:
            clean_title = validate_single_line(
                clean_title, "订单名称/广告标题"
            )
        if clean_text is not None:
            clean_text = validate_single_line(clean_text, "广告文案")
        clean_cpm: Decimal | None = None
        ordered_cpm: Decimal | None = None
        if cpm is not None:
            clean_cpm = to_money(cpm)
            if clean_cpm < to_money(self._settings.portal_min_cpm_gram):
                raise ToolError(
                    "PORTAL_CPM_TOO_LOW",
                    f"CPM 不能低于 "
                    f"{money_str(self._settings.portal_min_cpm_gram)} "
                    f"{self._currency()}",
                    status=400,
                )
            if clean_cpm > to_money(self._settings.portal_max_cpm_gram):
                raise ToolError(
                    "PORTAL_CPM_TOO_HIGH", "CPM 超出允许范围", status=400
                )
            if str(order.get("source") or "") == "admin_share":
                ordered_cpm = clean_cpm
            else:
                ordered_cpm = max(
                    to_money(clean_cpm * self._factor_for(order)),
                    to_money(self._settings.portal_min_ordered_cpm_gram),
                )
        link_patch: dict[str, Any] = {}
        promote_url_patch: str | None = None
        if link_id is not None:
            if status in approved:
                raise ToolError(
                    "PORTAL_ORDER_LINK_LOCKED",
                    "审核通过后不能修改推广链接",
                    status=403,
                )
            if int(link_id) != int(order.get("link_id") or 0):
                if not await self._store.portal_user_can_use_link(
                    user_id, int(link_id)
                ):
                    raise ToolError(
                        "PORTAL_LINK_FORBIDDEN",
                        "该推广链接未分配给当前用户",
                        status=403,
                    )
                link = await self._store.get_portal_link(int(link_id))
                if link is None:
                    raise ToolError(
                        "PORTAL_LINK_NOT_FOUND",
                        "推广链接不存在",
                        status=404,
                    )
                promote_url_patch = validate_ad_url(
                    str(link.get("url") or "")
                )
                link_patch = {
                    "link_id": int(link["id"]),
                    "link_title": str(link.get("title") or ""),
                    "link_url": promote_url_patch,
                    "promote_url": promote_url_patch,
                }
                ad_limit = int(self._settings.portal_max_ads_per_link or 0)
                if ad_limit > 0:
                    ad_count = await self._store.count_portal_link_ads(
                        user_id,
                        int(link["id"]),
                        exclude_order_id=order_id,
                    )
                    if ad_count >= ad_limit:
                        raise ToolError(
                            "PORTAL_LINK_AD_LIMIT",
                            self._link_ad_limit_message(
                                ad_limit, self._link_display_name(link)
                            ),
                            status=400,
                        )
        if all(
            value is None
            for value in (clean_title, clean_text, clean_cpm, impression_frequency)
        ) and not link_patch:
            raise ToolError(
                "PORTAL_EDIT_EMPTY", "没有需要修改的内容", status=400
            )
        event = await self._reserve_action(
            user_id,
            link_id=int(order.get("link_id") or 0) or None,
            action="edit",
            order_id=order_id,
            cooldown_seconds=self._settings.portal_edit_cooldown_seconds,
            limit_24h=0,
        )
        try:
            ad = await self._ads.edit_ad(
                account_id,
                ad_id,
                title=clean_title,
                text=clean_text,
                promote_url=promote_url_patch,
                cpm=float(ordered_cpm) if ordered_cpm is not None else None,
                impression_frequency=impression_frequency,
            )
        except Exception:
            await self._release_action(event)
            raise
        fields: dict[str, Any] = {}
        if self._local_status(ad) != "unknown":
            fields.update(self._ad_fields(ad))
        if clean_title is not None:
            fields["title"] = clean_title
        if clean_text is not None:
            fields["text"] = clean_text
        if clean_cpm is not None:
            fields["cpm_input"] = money_str(clean_cpm)
            fields["cpm_ordered"] = money_str(ordered_cpm or clean_cpm)
        if impression_frequency is not None:
            fields["impression_frequency"] = int(impression_frequency)
        fields.update(link_patch)
        updated = await self._store.update_portal_order(order_id, **fields)
        return {"order": self._public_order(updated or order)}

    async def order_photo(
        self, user_id: int, order_id: int
    ) -> tuple[bytes, str]:
        await self._user(user_id)
        order = await self._store.get_portal_order(order_id)
        if order is None or int(order["user_id"]) != int(user_id):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        return await self._photo_for_order(order)

    async def _photo_for_order(
        self, order: dict[str, Any]
    ) -> tuple[bytes, str]:
        asset_id = order.get("photo_asset_id")
        if asset_id:
            asset = await self._store.get_portal_asset(int(asset_id))
            if asset is not None:
                return bytes(asset["data"]), str(asset["media_type"])
        photo_url = str(order.get("photo_url") or "")
        if photo_url and self._ads is not None:
            return await self._ads.fetch_ad_photo(photo_url)
        raise ToolError("PORTAL_PHOTO_NOT_FOUND", "广告图片不存在", status=404)

    # ---- admin -----------------------------------------------------------

    async def admin_overview(self) -> dict[str, Any]:
        users = await self._store.list_portal_users()
        links = await self._store.list_portal_links()
        stats = await self._store.portal_admin_stats()
        orders = await self._store.list_portal_orders(limit=60)
        pending = await self._store.list_portal_orders(limit=30, reconciliation_only=True)
        return {
            "users": [
                self.public_user(row)
                | {"order_count": int(row.get("order_count") or 0)}
                for row in users
            ],
            "links": [self._public_link(row) for row in links],
            "stats": stats,
            "recent_orders": [self._public_order(row, admin=True) for row in orders],
            "reconciliation_orders": [self._public_order(row, admin=True) for row in pending],
            "config": await self.public_config(),
            "order_factor": money_str(self._factor()),
        }

    async def admin_list_orders(
        self, *, user_id: int | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        rows = await self._store.list_portal_orders(
            user_id=user_id, limit=limit
        )
        return [self._public_order(row, admin=True) for row in rows]

    async def admin_reconcile_order(
        self, order_id: int, *, action: str, actor: str, note: str,
        ad_id: int | None = None, returned_budget: str | None = None,
    ) -> dict[str, Any]:
        lock = self._order_locks.setdefault(order_id, asyncio.Lock())
        async with lock:
            return await self._admin_reconcile_order(
                order_id, action=action, actor=actor, note=note,
                ad_id=ad_id, returned_budget=returned_budget,
            )

    async def _admin_reconcile_order(
        self, order_id: int, *, action: str, actor: str, note: str,
        ad_id: int | None, returned_budget: str | None,
    ) -> dict[str, Any]:
        order = await self._store.get_portal_order(order_id)
        if order is None or order.get("source") == "admin_share":
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if action in {"attach_ad", "refund_creation"} and not (
            order["status"] == "reconciling"
            or (
                order["status"] == "creating"
                and datetime.now(UTC) - datetime.fromisoformat(order["created_at"])
                >= timedelta(minutes=5)
            )
        ):
            raise ToolError(
                "PORTAL_RECONCILIATION_CONFLICT", "订单当前未进入创建核对状态", status=409
            )
        change = await self._store.get_portal_budget_change(order_id)
        if action in {"budget_applied", "budget_rejected"} and change:
            updated = await self._store.finish_portal_budget_change(
                order_id, str(change["operation_key"]), applied=action == "budget_applied",
                actor=actor, note=note,
            )
        elif not change and action == "attach_ad" and ad_id and not order["ad_id"]:
            if self._ads is None:
                raise ToolError("PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503)
            account_id = str(order["ads_account_id"])
            ad = await self._ads.get_ad(account_id, ad_id)
            if (
                ad is None or ad.get("title") != order["title"]
                or ad.get("promote_url") != order["promote_url"]
                or self._local_status(ad) in {"unknown", "deleted"}
            ):
                raise ToolError("PORTAL_AD_MISMATCH", "广告标题、链接或状态与订单不符", status=409)
            if not await self._store.attach_reconciled_ad(
                order_id,
                account_id=account_id,
                ad_id=ad_id,
                expected_version=int(order["version"]),
            ):
                raise ToolError("PORTAL_AD_LINK_CONFLICT", "订单或广告已被关联，请刷新", status=409)
            updated = await self._store.update_portal_order(
                order_id, expected_version=int(order["version"]) + 1,
                error=f"{actor}: {note}", **self._ad_fields(ad),
            )
        elif not change and action == "refund_creation" and not order["ad_id"]:
            updated, _, _, _ = await self._store.close_portal_order(
                order_id, refund=order["budget_input"], final_status="failed",
                upstream_status="rejected", actor=actor, reason=note,
                expected_version=int(order["version"]),
            )
        elif (
            not change and action in {"close_deleted", "retry_withdrawal", "resume_deletion"}
            and (order.get("delete_state") or order.get("upstream_status") == "missing")
        ):
            updated = await self._reconcile_delete(
                order, action=action, actor=actor, note=note, returned_budget=returned_budget,
            )
        else:
            raise ToolError(
                "PORTAL_RECONCILIATION_CONFLICT", "订单当前不支持此核对操作", status=409
            )
        logger.info("portal_order_reconciled", order_id=order_id, actor=actor, action=action)
        return self._public_order(updated or order, admin=True)

    async def _reconcile_delete(
        self, order: dict[str, Any], *, action: str, actor: str, note: str,
        returned_budget: str | None,
    ) -> dict[str, Any]:
        if self._ads is None or not order["ad_id"] or order["deleted_at"] or order["revoked_at"]:
            raise ToolError("PORTAL_RECONCILIATION_CONFLICT", "订单当前无法核对删除", status=409)
        ad = await self._ads.get_ad(str(order["ads_account_id"]), int(order["ad_id"]))
        absent = ad is None or ad.get("status") == "deleted"
        order_id = int(order["id"])
        version = int(order["version"])
        attempted = order.get("delete_attempt_budget")
        if action == "close_deleted":
            if not absent:
                raise ToolError(
                    "PORTAL_AD_STILL_EXISTS", "请完成 Telegram Ads 删除后再结算", status=409
                )
            expected = (
                order["delete_returned_budget"]
                if order["delete_state"] == "withdrawn"
                else attempted
            )
            refund = self._reconciled_refund(returned_budget, expected=expected)
            updated, _, _, _ = await self._store.close_portal_order(
                order_id, refund=refund, actor=actor, reason=note, expected_version=version,
            )
            if updated and updated["deleted_at"]:
                return updated
        elif order["delete_state"] in {"checking", "withdrawing"} and not absent:
            assert ad is not None
            remaining = to_money(ad.get("remaining_budget"), default=Decimal("-1"))
            if ad.get("budget_known") is False or remaining < 0:
                raise ToolError(
                    "PORTAL_REFUND_INVALID", "Telegram Ads 剩余预算无法核实", status=409
                )
            if action == "retry_withdrawal":
                if (
                    order["delete_state"] == "withdrawing" and remaining == 0
                    or attempted is not None and remaining != to_money(attempted)
                ):
                    raise ToolError(
                        "PORTAL_REFUND_INVALID", "上游预算已变化，请核对退款流水", status=409
                    )
                delete_state, refund = "", Decimal("0")
            else:
                refund = self._reconciled_refund(returned_budget, expected=attempted)
                if (
                    remaining != 0 or (order["delete_state"] == "withdrawing" and refund == 0)
                ):
                    raise ToolError("PORTAL_REFUND_INVALID", "退款金额与上游预算不符", status=409)
                delete_state = "withdrawn"
            updated = await self._store.update_portal_order(
                order_id, expected_version=version, delete_state=delete_state,
                delete_attempt_budget=None, delete_returned_budget=money_str(refund),
                error=f"{actor}: {note}",
            )
            if (
                updated
                and updated["version"] == version + 1
                and updated["delete_state"] == delete_state
            ):
                await self._order_action(int(order["user_id"]), order_id, "delete", actor=actor)
                return await self._store.get_portal_order(order_id) or updated
        raise ToolError(
            "PORTAL_RECONCILIATION_CONFLICT", "订单状态已变化，请刷新后再核对", status=409
        )

    @staticmethod
    def _reconciled_refund(returned_budget: str | None, *, expected: object = None) -> Decimal:
        refund = to_money(returned_budget, default=Decimal("-1"))
        if refund < 0:
            raise ToolError("PORTAL_REFUND_INVALID", "请输入上游实际退回的非负金额", status=400)
        if expected is not None and refund != to_money(expected, default=Decimal("-1")):
            raise ToolError(
                "PORTAL_REFUND_INVALID", "退款金额与订单中记录的上游退回金额不一致", status=409
            )
        return refund

    async def admin_rescan_recharge(self, order_id: int, *, actor: str) -> dict[str, Any]:
        if self._recharge is None:
            raise ToolError("RECHARGE_DISABLED", "自动充值暂未开放", status=400)
        result = await self._recharge.rescan_order(order_id)
        logger.info(
            "portal_recharge_rescanned", order_id=order_id, actor=actor, status=result["status"]
        )
        return result

    async def admin_user_detail(self, user_id: int) -> dict[str, Any]:
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        links = await self._store.list_portal_links()
        assigned = await self._store.list_portal_user_links(
            user_id, active_only=False
        )
        assigned_ids = {int(row["id"]) for row in assigned}
        orders = await self._store.list_portal_orders(user_id=user_id, limit=100)
        transactions = await self._store.list_portal_transactions(
            user_id, limit=100
        )
        return {
            "user": self.public_user(user),
            "links": [
                self._public_link(row) | {"assigned": int(row["id"]) in assigned_ids}
                for row in links
            ],
            "assigned_links": [
                self._public_link(row) for row in assigned
            ],
            "assigned_link_ids": sorted(assigned_ids),
            "orders": [self._public_order(row, admin=True) for row in orders],
            "recharge_orders": await self._recharge.list_orders(user_id, limit=20)
            if self._recharge is not None else [],
            "transactions": [
                {**self._public_transaction(row), "actor": row.get("actor") or ""}
                for row in transactions
            ],
        }

    async def admin_adjust_balance(
        self, user_id: int, amount: object, note: str = "", *, actor: str = "",
    ) -> dict[str, Any]:
        parsed = to_money(amount)
        if parsed == 0:
            raise ToolError(
                "PORTAL_AMOUNT_INVALID", "调整金额不能为 0", status=400
            )
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        try:
            updated, transaction = await self._store.adjust_portal_balance(
                user_id,
                parsed,
                kind="adjust",
                description=(note or "管理员调整余额")[:500],
                actor=actor,
            )
        except InsufficientPortalBalance as exc:
            raise ToolError(
                "PORTAL_BALANCE_LOW", str(exc), status=400
            ) from None
        return {
            "user": self.public_user(updated),
            "transaction": {**self._public_transaction(transaction), "actor": actor},
        }

    async def admin_set_user_blocked(
        self, user_id: int, blocked: bool
    ) -> dict[str, Any]:
        updated = await self._store.set_portal_user_blocked(user_id, blocked)
        if updated is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        return self.public_user(updated)

    async def admin_set_user_links(
        self, user_id: int, link_ids: list[int]
    ) -> dict[str, Any]:
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        await self._store.set_portal_user_links(user_id, link_ids)
        return await self.admin_user_detail(user_id)

    async def _resolve_link_entity(self, url: str) -> dict[str, Any]:
        """Resolve an admin-entered link to a stable Telegram entity ID.

        Order of preference:
        1. an existing portal link (same @username),
        2. the local channels table,
        3. the local managed-bots table,
        4. the official Ads API (channels only),
        5. a connected Telegram account (channels, bots and users).
        """
        username = _parse_link_username(url)
        existing = await self._store.find_portal_link_by_username(username)
        if existing is not None:
            return {
                "kind": str(existing.get("kind") or "channel"),
                "entity_id": int(existing.get("entity_id") or 0),
                "username": str(existing.get("username") or username),
                "title": str(existing.get("title") or username),
                "url": str(existing.get("url") or _entity_url(username, "channel")),
                "photo_url": str(existing.get("photo_url") or ""),
                "source": str(existing.get("source") or "existing"),
                "existing_link_id": int(existing["id"]),
            }

        channel = await self._store.find_channel_by_username(username)
        if channel is not None:
            return {
                "kind": "channel",
                "entity_id": int(channel.get("channel_id") or 0),
                "username": str(channel.get("username") or username),
                "title": str(channel.get("title") or username),
                "url": _entity_url(str(channel.get("username") or username), "channel"),
                "photo_url": "",
                "source": "local_channel",
                "existing_link_id": None,
            }

        bot = await self._store.find_managed_bot_by_username(username)
        if bot is not None and int(bot.get("bot_id") or 0) > 0:
            bot_username = str(bot.get("username") or username)
            return {
                "kind": "bot",
                "entity_id": int(bot["bot_id"]),
                "username": bot_username,
                "title": str(bot.get("name") or bot_username),
                "url": _entity_url(bot_username, "bot"),
                "photo_url": "",
                "source": "local_bot",
                "existing_link_id": None,
            }

        ads_error: ToolError | None = None
        if self._ads is not None:
            resolve_channels = getattr(self._ads, "resolve_channels", None)
            if callable(resolve_channels):
                try:
                    account = await self._first_account()
                    resolved = await resolve_channels(
                        str(account.account_id),
                        channel_links=f"@{username}",
                    )
                except ToolError as exc:
                    ads_error = exc
                else:
                    for item in resolved.get("targets") or []:
                        channel_id = int(item.get("channel_id") or 0)
                        if channel_id <= 0:
                            continue
                        resolved_username = str(
                            item.get("username") or username
                        ).lstrip("@")
                        title = str(item.get("title") or resolved_username)
                        await self._store.cache_channel(
                            channel_id=channel_id,
                            title=title,
                            username=resolved_username,
                            kind="channel",
                            source="ads_api",
                        )
                        return {
                            "kind": "channel",
                            "entity_id": channel_id,
                            "username": resolved_username,
                            "title": title,
                            "url": _entity_url(resolved_username, "channel"),
                            "photo_url": str(item.get("photo_url") or ""),
                            "source": "ads_api",
                            "existing_link_id": None,
                        }

        profile_error: ToolError | None = None
        if self._ads is not None:
            resolver = getattr(self._ads, "resolve_profile", None)
            if callable(resolver):
                try:
                    profile = await resolver(f"@{username}")
                except ToolError as exc:
                    profile_error = exc
                except Exception as exc:  # noqa: BLE001
                    profile_error = ToolError(
                        "PORTAL_PROFILE_FAILED",
                        f"Telegram 资料解析失败：{type(exc).__name__}",
                    )
                else:
                    if isinstance(profile, dict) and profile:
                        kind = str(profile.get("kind") or "").strip()
                        self._ensure_link_kind_allowed(kind)
                        entity_id = int(profile.get("id") or 0)
                        resolved_username = str(
                            profile.get("username") or username
                        ).lstrip("@")
                        title = str(
                            profile.get("title") or resolved_username
                        )
                        photo_url = str(profile.get("photo_url") or "")
                        if not photo_url.startswith("https://"):
                            photo_url = ""
                        if entity_id > 0:
                            if kind == "channel":
                                await self._store.cache_channel(
                                    channel_id=entity_id,
                                    title=title,
                                    username=resolved_username,
                                    kind="channel",
                                    source="telegram",
                                )
                            return {
                                "kind": kind,
                                "entity_id": entity_id,
                                "username": resolved_username,
                                "title": title,
                                "url": _entity_url(
                                    resolved_username, kind
                                ),
                                "photo_url": photo_url,
                                "source": "telegram",
                                "existing_link_id": None,
                            }

        errors = [
            error
            for error in (ads_error, profile_error)
            if error is not None and error.message
        ]
        unsupported = next(
            (
                error
                for error in errors
                if error.code
                in {"PROMOTE_NOT_CHANNEL_OR_BOT", "PORTAL_LINK_UNSUPPORTED"}
            ),
            None,
        )
        if unsupported is not None:
            raise ToolError(
                "PORTAL_LINK_UNSUPPORTED", unsupported.message, status=400
            )
        hint = (
            errors[0].message
            if errors
            else "请确认链接是公开的频道或机器人"
        )
        raise ToolError(
            "PORTAL_LINK_RESOLVE_FAILED",
            f"无法解析该链接：{hint}",
            status=404,
        )

    async def admin_parse_link(self, url: str) -> dict[str, Any]:
        entity = await self._resolve_link_entity(url)
        return {
            **entity,
            "exists": bool(entity.get("existing_link_id")),
        }

    async def _find_or_create_link(
        self, entity: dict[str, Any], *, description: str = ""
    ) -> dict[str, Any]:
        link_id = entity.get("existing_link_id")
        by_entity = None
        if int(entity.get("entity_id") or 0) > 0:
            by_entity = await self._store.find_portal_link_by_entity(
                str(entity["kind"]), int(entity["entity_id"])
            )
        if link_id:
            row = await self._store.get_portal_link(int(link_id))
        elif by_entity is not None:
            row = by_entity
        else:
            row = await self._store.find_portal_link_by_username(
                str(entity.get("username") or "")
            )
        if row is None:
            try:
                return await self._store.create_portal_link(
                    title=str(
                        entity.get("title") or entity.get("username") or ""
                    ),
                    url=str(entity.get("url") or ""),
                    kind=str(entity.get("kind") or "channel"),
                    entity_id=int(entity.get("entity_id") or 0),
                    username=str(entity.get("username") or ""),
                    photo_url=str(entity.get("photo_url") or ""),
                    description=description[:500],
                    source=str(entity.get("source") or ""),
                )
            except Exception:  # noqa: BLE001 - concurrent insert race
                row = None
                if int(entity.get("entity_id") or 0) > 0:
                    row = await self._store.find_portal_link_by_entity(
                        str(entity.get("kind") or "channel"),
                        int(entity["entity_id"]),
                    )
                if row is None:
                    row = await self._store.find_portal_link_by_username(
                        str(entity.get("username") or "")
                    )
                if row is None:
                    raise
                return row
        updates: dict[str, Any] = {}
        for key in ("title", "url", "username", "photo_url"):
            value = str(entity.get(key) or "").strip()
            if value and value != str(row.get(key) or ""):
                updates[key] = value
        if description:
            updates["description"] = description[:500]
        if updates:
            updated = await self._store.update_portal_link(
                int(row["id"]), **updates
            )
            return updated or row
        return row

    async def _ensure_transfer_link(
        self, user_id: int, promote_url: str, fallback_title: str = ""
    ) -> dict[str, Any]:
        """Make sure a transferred ad's promote link is usable by the user."""
        try:
            username = _parse_link_username(promote_url)
        except ToolError:
            username = ""
        row: dict[str, Any] | None = None
        try:
            entity = await self._resolve_link_entity(promote_url)
        except ToolError as exc:
            logger.info(
                "portal_transfer_link_resolve_failed",
                user_id=user_id,
                url=promote_url,
                error=str(exc.message),
            )
        else:
            row = await self._find_or_create_link(entity)
        if row is None:
            row = await self._store.find_portal_link_by_url(promote_url)
        if row is None and username:
            row = await self._store.find_portal_link_by_username(username)
        if row is None:
            row = await self._store.create_portal_link(
                title=fallback_title or username or promote_url,
                url=promote_url,
                kind="channel",
                username=username,
                source="admin_transfer",
            )
        elif not row.get("is_active"):
            row = (
                await self._store.update_portal_link(
                    int(row["id"]), is_active=True
                )
                or row
            )
        await self._store.assign_portal_link(user_id, int(row["id"]))
        return row

    async def admin_create_link(self, payload: dict[str, Any]) -> dict[str, Any]:
        entity = await self._resolve_link_entity(
            str(payload.get("url") or "")
        )
        row = await self._find_or_create_link(
            entity,
            description=str(payload.get("description") or ""),
        )
        if "is_active" in payload and bool(payload.get("is_active")) != bool(
            row.get("is_active")
        ):
            updated = await self._store.update_portal_link(
                int(row["id"]), is_active=bool(payload.get("is_active"))
            )
            row = updated or row
        return self._public_link(row)

    async def admin_assign_link(
        self, user_id: int, url: str, *, description: str = ""
    ) -> dict[str, Any]:
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        entity = await self._resolve_link_entity(url)
        row = await self._find_or_create_link(entity, description=description)
        await self._store.assign_portal_link(user_id, int(row["id"]))
        return await self.admin_user_detail(user_id)

    async def admin_unassign_link(
        self, user_id: int, link_id: int
    ) -> dict[str, Any]:
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        removed = await self._store.unassign_portal_link(user_id, link_id)
        if not removed:
            raise ToolError(
                "PORTAL_LINK_NOT_ASSIGNED", "该链接未分配给此用户", status=404
            )
        return await self.admin_user_detail(user_id)

    async def admin_update_link(
        self, link_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        clean = self._validate_link(payload, partial=True)
        row = await self._store.update_portal_link(link_id, **clean)
        if row is None:
            raise ToolError("PORTAL_LINK_NOT_FOUND", "推广链接不存在", status=404)
        return self._public_link(row)

    def _validate_link(
        self, payload: dict[str, Any], *, partial: bool = False
    ) -> dict[str, Any]:
        del partial
        clean: dict[str, Any] = {}
        if "title" in payload:
            title = str(payload.get("title") or "").strip()
            if not title:
                raise ToolError(
                    "PORTAL_LINK_TITLE_REQUIRED", "请填写链接名称", status=400
                )
            clean["title"] = title[:120]
        if "description" in payload:
            clean["description"] = str(payload.get("description") or "")[:500]
        if "is_active" in payload:
            clean["is_active"] = bool(payload.get("is_active"))
        return clean

    async def admin_delete_link(self, link_id: int) -> bool:
        return await self._store.delete_portal_link(link_id)

    async def admin_sync_all(self) -> int:
        if self._ads is None:
            return 0
        orders = await self._store.orders_due_for_sync()
        groups: dict[str, list[dict[str, Any]]] = {}
        for order in orders:
            groups.setdefault(str(order["ads_account_id"]), []).append(order)
        batches = [
            (account, group[start:start + 20])
            for account, group in groups.items()
            for start in range(0, len(group), 20)
        ]
        semaphore = asyncio.Semaphore(4)

        async def run(account: str, batch: list[dict[str, Any]]) -> int:
            async with semaphore:
                for order in batch:
                    await self._store.mark_portal_sync_attempt(int(order["id"]))
                try:
                    snapshot = await self._ads.get_ads_by_ids(
                        account, list({int(order["ad_id"]) for order in batch}),
                    )
                except Exception:
                    logger.warning("portal_ad_batch_sync_failed", account_id=account)
                    return 0
                synced = 0
                for order in batch:
                    try:
                        order_id = int(order["id"])
                        lock = self._order_locks.setdefault(order_id, asyncio.Lock())
                        async with lock:
                            current = await self._store.get_portal_order(order_id)
                            if current is None or current["version"] != order["version"]:
                                continue
                            row = await self._sync_one(current, snapshot.get(int(order["ad_id"])))
                        synced += int(
                            row["version"] != order["version"] and row["status"] != "reconciling"
                        )
                    except Exception:
                        logger.warning("portal_ad_sync_failed", order_id=order["id"])
                return synced

        return sum(await asyncio.gather(*(run(account, batch) for account, batch in batches)))

    async def _ad_target_channels(
        self, account_id: str, ad_id: int
    ) -> str:
        try:
            local = await self._store.get_admin_ad_targets(
                account_id, int(ad_id)
            )
        except Exception:  # noqa: BLE001 - fall back to the Ads API
            local = ""
        if local:
            return local
        if self._ads is None:
            return ""
        getter = getattr(self._ads, "get_ad_target_channels", None)
        if getter is None:
            return ""
        try:
            targets = await getter(account_id, int(ad_id))
        except Exception:  # noqa: BLE001 - targets are best effort
            return ""
        return "\n".join(
            str(target).strip()
            for target in targets
            if str(target).strip()
        )

    async def _promote_title(self, promote_url: str) -> str:
        raw = (promote_url or "").strip()
        if not raw:
            return ""
        username = ""
        if raw.startswith("@"):
            username = raw[1:]
        else:
            match = re.match(
                r"^(?:https?://)?(?:www\.)?"
                r"(?:t\.me|telegram\.me|telegram\.dog)/"
                r"([A-Za-z][A-Za-z0-9_]{3,31})",
                raw,
                re.IGNORECASE,
            )
            if match:
                username = match.group(1)
        if username:
            if self._ads is not None:
                try:
                    profile = await self._ads.resolve_profile(username)
                except Exception:  # noqa: BLE001 - title is best effort
                    profile = None
                if isinstance(profile, dict):
                    title = str(profile.get("title") or "").strip()
                    if title:
                        return title
            return f"@{username}"
        if raw.startswith(("http://", "https://")):
            try:
                host = urlsplit(raw).hostname or ""
            except ValueError:
                host = ""
            if host:
                return host
        return raw

    async def admin_share_ad(
        self,
        *,
        account_id: str,
        ad_id: int,
        user_id: int,
        note: str = "",
    ) -> dict[str, Any]:
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
            )
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        if int(ad_id) <= 0 or not account_id:
            raise ToolError("PORTAL_AD_INVALID", "广告参数不正确", status=400)
        existing = await self._store.find_shared_portal_order(
            account_id, int(ad_id)
        )
        if existing is not None:
            owner = (
                f"@{existing.get('owner_username')}"
                if existing.get("owner_username")
                else str(existing.get("owner_tg_user_id") or "")
            )
            raise ToolError(
                "PORTAL_AD_ALREADY_SHARED",
                f"该投流已共享给用户 {owner}",
                status=409,
            )
        ad = await self._ads.get_ad(account_id, int(ad_id))
        if ad is None:
            raise ToolError(
                "PORTAL_AD_NOT_FOUND", "广告不存在或不属于该账号", status=404
            )
        photo = ad.get("photo")
        photo_url = (
            str(photo.get("photo_url") or "") if isinstance(photo, dict) else ""
        )
        decline = ad.get("decline_reason")
        order, _ = await self._store.create_portal_order(
            user_id=user_id,
            source="admin_share",
            link_id=None,
            link_title=await self._promote_title(
                str(ad.get("promote_url") or "")
            )
            or "官方共享",
            link_url=str(ad.get("promote_url") or ""),
            ads_account_id=str(ad.get("account_id") or account_id),
            ads_token_id=int(ad.get("token_id") or 0) or None,
            ads_account_title=str(ad.get("account_title") or ""),
            the_title=str(ad.get("title") or ""),
            text=str(ad.get("text") or ""),
            promote_url=str(ad.get("promote_url") or ""),
            target_channels=await self._ad_target_channels(
                account_id, int(ad_id)
            ),
            photo_asset_id=None,
            photo_url=photo_url,
            cpm_input=money_str(ad.get("cpm") or "0"),
            budget_input=money_str(
                float(ad.get("spent_budget") or 0)
                + float(ad.get("remaining_budget") or 0)
            ),
            cpm_ordered=money_str(ad.get("cpm") or "0"),
            budget_ordered=money_str(
                float(ad.get("spent_budget") or 0)
                + float(ad.get("remaining_budget") or 0)
            ),
            status=self._local_status(ad),
            upstream_status=str(ad.get("status") or ""),
            shared_note=note[:500],
            impression_frequency=ad.get("impression_frequency"),
            debit_amount="0",
        )
        decline_text = (
            json.dumps(decline, ensure_ascii=False)
            if isinstance(decline, dict)
            else ""
        )
        updated = await self._store.update_portal_order(
            int(order["id"]),
            ad_id=int(ad.get("ad_id") or ad_id),
            spent_budget=money_str(ad.get("spent_budget") or "0"),
            remaining_budget=money_str(ad.get("remaining_budget") or "0"),
            views=int(ad.get("views") or 0),
            clicks=int(ad.get("clicks") or 0),
            opens=int(ad.get("opens") or 0),
            decline_reason=decline_text,
            last_synced_at=_now(),
        )
        return self._public_order(updated or order, admin=True)

    async def _transfer_plan(
        self, account_id: str, ad_id: int, user_id: int
    ) -> dict[str, Any]:
        """Validate a transfer and calculate the user-facing amounts."""
        if self._ads is None:
            raise ToolError(
                "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
            )
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        if int(ad_id) <= 0 or not account_id:
            raise ToolError("PORTAL_AD_INVALID", "广告参数不正确", status=400)
        existing = await self._store.get_active_transfer_order(
            account_id, int(ad_id)
        )
        if existing is not None:
            owner = (
                f"@{existing.get('owner_username')}"
                if existing.get("owner_username")
                else str(existing.get("owner_tg_user_id") or "")
            )
            raise ToolError(
                "PORTAL_AD_ALREADY_TRANSFERRED",
                f"该广告已转让给用户 {owner}",
                status=409,
            )
        shared = await self._store.find_shared_portal_order(
            account_id, int(ad_id)
        )
        if shared is not None:
            owner = (
                f"@{shared.get('owner_username')}"
                if shared.get("owner_username")
                else str(shared.get("owner_tg_user_id") or "")
            )
            raise ToolError(
                "PORTAL_AD_ALREADY_SHARED",
                f"该广告已共享或转让给用户 {owner}",
                status=409,
            )
        ad = await self._ads.get_ad(account_id, int(ad_id))
        if ad is None:
            raise ToolError(
                "PORTAL_AD_NOT_FOUND", "广告不存在或不属于该账号", status=404
            )
        status = self._local_status(ad)
        if status == "active":
            raise ToolError(
                "PORTAL_AD_ACTIVE",
                "广告正在投放，请先暂停后再转让",
                status=409,
            )
        if status == "declined":
            raise ToolError(
                "PORTAL_AD_DECLINED",
                "审核未通过的广告不能转让，请先修改或删除",
                status=409,
            )
        if status not in {
            "paused",
            "in_review",
            "ready_for_review",
            "on_hold",
            "stopped",
        }:
            raise ToolError(
                "PORTAL_AD_STATUS_INVALID",
                "当前状态的广告不能转让",
                status=409,
            )
        factor = self._factor()
        if factor <= 0:
            factor = Decimal("1")
        spent_up = to_money(ad.get("spent_budget") or "0")
        remaining_up = to_money(ad.get("remaining_budget") or "0")
        cpm_up = to_money(ad.get("cpm") or "0")
        if remaining_up <= 0:
            raise ToolError(
                "PORTAL_AD_NO_REMAINING",
                "广告没有可转让的剩余预算",
                status=409,
            )
        spent_user = to_money(spent_up / factor)
        remaining_user = to_money(remaining_up / factor)
        total_user = to_money((spent_up + remaining_up) / factor)
        cpm_user = to_money(cpm_up / factor)
        price = remaining_user
        balance = to_money(user.get("balance_ton") or "0")
        return {
            "account_id": account_id,
            "ad_id": int(ad.get("ad_id") or ad_id),
            "title": str(ad.get("title") or ""),
            "status": status,
            "status_label": _order_status_label(status),
            "factor": money_str(factor),
            "cpm_upstream": money_str(cpm_up),
            "cpm_user": money_str(cpm_user),
            "spent_upstream": money_str(spent_up),
            "spent_user": money_str(spent_user),
            "remaining_upstream": money_str(remaining_up),
            "remaining_user": money_str(remaining_user),
            "budget_user": money_str(total_user),
            "budget_upstream": money_str(spent_up + remaining_up),
            "transfer_price": money_str(price),
            "platform_subsidy": money_str(spent_user),
            "user_id": int(user_id),
            "user_balance": money_str(balance),
            "balance_after": money_str(balance - price),
            "can_transfer": True,
            "_ad": ad,
            "_user": user,
            "_factor": factor,
            "_price": price,
            "_spent_up": spent_up,
            "_remaining_up": remaining_up,
            "_spent_user": spent_user,
            "_remaining_user": remaining_user,
            "_total_user": total_user,
            "_cpm_user": cpm_user,
        }

    async def admin_transfer_quote(
        self, account_id: str, ad_id: int, user_id: int
    ) -> dict[str, Any]:
        plan = await self._transfer_plan(account_id, ad_id, user_id)
        return {
            key: value
            for key, value in plan.items()
            if not key.startswith("_")
        }

    async def admin_transfer_ad(
        self,
        *,
        account_id: str,
        ad_id: int,
        user_id: int,
        note: str = "",
        actor: str = "",
    ) -> dict[str, Any]:
        plan = await self._transfer_plan(account_id, ad_id, user_id)
        ad = plan["_ad"]
        photo = ad.get("photo")
        photo_url = (
            str(photo.get("photo_url") or "") if isinstance(photo, dict) else ""
        )
        decline = ad.get("decline_reason")
        decline_text = (
            json.dumps(decline, ensure_ascii=False)
            if isinstance(decline, dict)
            else ""
        )
        price = plan["_price"]
        target_channels = await self._ad_target_channels(
            str(ad.get("account_id") or account_id),
            int(ad.get("ad_id") or ad_id),
        )
        promote_title = await self._promote_title(
            str(ad.get("promote_url") or "")
        )
        try:
            order, _ = await self._store.create_portal_order(
                user_id=user_id,
                source="admin_transfer",
                link_id=None,
                link_title=promote_title or "官方转让",
                link_url=str(ad.get("promote_url") or ""),
                ads_account_id=str(ad.get("account_id") or account_id),
                ads_token_id=int(ad.get("token_id") or 0) or None,
                ads_account_title=str(ad.get("account_title") or ""),
                ad_id=int(ad.get("ad_id") or ad_id),
                the_title=str(ad.get("title") or ""),
                text=str(ad.get("text") or ""),
                promote_url=str(ad.get("promote_url") or ""),
                target_channels=target_channels,
                photo_asset_id=None,
                photo_url=photo_url,
                cpm_input=plan["_cpm_user"],
                budget_input=plan["_total_user"],
                cpm_ordered=plan["cpm_upstream"],
                budget_ordered=plan["budget_upstream"],
                status=plan["status"],
                upstream_status=str(ad.get("status") or ""),
                shared_note=note[:500],
                pricing_factor=plan["factor"],
                transfer_price_ton=plan["transfer_price"],
                transfer_spent_ton=plan["spent_user"],
                transfer_remaining_ton=plan["remaining_user"],
                platform_subsidy_ton=plan["platform_subsidy"],
                transferred_at=_now(),
                impression_frequency=ad.get("impression_frequency"),
                debit_amount=price,
                debit_description=(
                    f"管理员转让广告 #{plan['ad_id']}："
                    f"已消耗 {plan['spent_user']} 由平台承担，"
                    f"仅支付剩余 {plan['transfer_price']}"
                ),
                allow_negative=True,
                actor=actor,
            )
        except Exception as exc:  # noqa: BLE001 - map the unique-index race
            if "UNIQUE" in str(exc).upper():
                raise ToolError(
                    "PORTAL_AD_ALREADY_TRANSFERRED",
                    "该广告已被转让",
                    status=409,
                ) from None
            raise
        updated = await self._store.update_portal_order(
            int(order["id"]),
            spent_budget=plan["spent_upstream"],
            remaining_budget=plan["remaining_upstream"],
            views=int(ad.get("views") or 0),
            clicks=int(ad.get("clicks") or 0),
            opens=int(ad.get("opens") or 0),
            decline_reason=decline_text,
            last_synced_at=_now(),
        )
        promote_url = str(ad.get("promote_url") or "").strip()
        if promote_url:
            try:
                link = await self._ensure_transfer_link(
                    user_id, promote_url, promote_title
                )
            except Exception as exc:  # noqa: BLE001 - keep the transfer intact
                logger.warning(
                    "portal_transfer_link_assign_failed",
                    order_id=order.get("id"),
                    user_id=user_id,
                    url=promote_url,
                    error=str(exc),
                )
            else:
                updated = (
                    await self._store.update_portal_order(
                        int(order["id"]),
                        link_id=int(link["id"]),
                        link_title=str(link.get("title") or promote_title),
                        link_url=str(link.get("url") or promote_url),
                    )
                    or updated
                )
        return self._public_order(updated or order, admin=True)

    async def admin_transfer_index(self) -> dict[tuple[str, int], dict[str, Any]]:
        rows = await self._store.list_active_transfer_orders()
        index: dict[tuple[str, int], dict[str, Any]] = {}
        for row in rows:
            account_id = str(row.get("ads_account_id") or "")
            ad_id = int(row.get("ad_id") or 0)
            if account_id and ad_id:
                index[(account_id, ad_id)] = self._public_order(row, admin=True)
        return index

    async def admin_transferred_order(
        self, account_id: str, ad_id: int
    ) -> dict[str, Any] | None:
        row = await self._store.get_active_transfer_order(account_id, ad_id)
        return self._public_order(row, admin=True) if row else None

    async def admin_paid_order_id(self, account_id: str, ad_id: int) -> int | None:
        return await self._store.portal_paid_order_for_ad(account_id, ad_id)

    async def admin_delete_order(self, order_id: int, *, actor: str) -> dict[str, Any]:
        order = await self._store.get_portal_order(order_id)
        if order is None or order["source"] == "admin_share":
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "付费投流订单不存在", status=404)
        lock = self._order_locks.setdefault(order_id, asyncio.Lock())
        async with lock:
            result = await self._order_action(
                int(order["user_id"]), order_id, "delete", actor=actor
            )
        updated = await self._store.get_portal_order(order_id)
        return {**result, "order": self._public_order(updated or order, admin=True)}

    async def admin_revoke_share(self, order_id: int, *, actor: str = "") -> dict[str, Any]:
        order = await self._store.get_portal_order(order_id)
        if order is None:
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        source = str(order.get("source") or "")
        if source not in {"admin_share", "admin_transfer"}:
            raise ToolError(
                "PORTAL_ORDER_NOT_SHARED", "该订单不是共享或转让投流", status=400
            )
        if source == "admin_share":
            updated = await self._store.update_portal_order(
                order_id,
                status="revoked",
                revoked_at=_now(),
            )
            return self._public_order(updated or order, admin=True)
        if self._ads is None or order.get("delete_state"):
            raise ToolError("PORTAL_ORDER_NOT_READY", "订单状态待确认，暂不能收回", status=409)
        ad = await self._ads.get_ad(str(order["ads_account_id"]), int(order["ad_id"] or 0))
        if (
            ad is None or self._local_status(ad) not in {"paused", "on_hold", "stopped", "declined"}
            or ad.get("budget_known") is False or ad.get("remaining_budget") is None
        ):
            raise ToolError(
                "PORTAL_ORDER_NOT_READY", "请确认投放已停止且剩余预算可核实", status=409
            )
        updated, _user, _transaction, _actual = (
            await self._store.close_portal_order(
                order_id,
                refund=ad["remaining_budget"],
                upstream_status="revoked",
                reason=f"管理员收回转让 #{order_id}，退还剩余预算",
                final_status="revoked",
                revoked=True,
                actor=actor,
                expected_version=int(order["version"]),
            )
        )
        if updated is None or not updated.get("revoked_at"):
            raise ToolError(
                "PORTAL_ORDER_CONFLICT", "订单已变更或存在待确认预算，请刷新", status=409
            )
        return self._public_order(updated, admin=True)

    async def admin_order_photo(
        self, order_id: int
    ) -> tuple[bytes, str]:
        order = await self._store.get_portal_order(order_id)
        if order is None:
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        return await self._photo_for_order(order)

    async def admin_add_note(self, user_id: int, note: str) -> dict[str, Any]:
        # Reserved for future notes editing; kept out of the UI for now.
        user = await self._store.get_portal_user(user_id)
        if user is None:
            raise ToolError("PORTAL_USER_NOT_FOUND", "用户不存在", status=404)
        del note
        return self.public_user(user)
