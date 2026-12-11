"""User-facing TON portal business logic.

The portal is a reseller front for Telegram Ads: users top up a TON balance,
pick one of the promotion links an administrator assigned to them, and place
an ad order.  The order is created with our own Telegram Ads account and the
upstream values are adjusted by ``PORTAL_ORDER_FACTOR`` while the portal keeps
showing the values the user entered.
"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import structlog

from app.channel_tool.money import money_str, to_money
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore, InsufficientPortalBalance
from app.config import Settings

logger = structlog.get_logger(__name__)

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
    "revoked": "已收回",
}

_TERMINAL_STATUSES = {"deleted", "failed", "completed", "stopped", "revoked"}
_ACTIVE_STATUSES = {"active", "paused", "in_review", "on_hold", "creating"}
_ALLOWED_LINK_KINDS = {"channel", "bot", "website"}
_IMAGE_MAX_BYTES = 12 * 1024 * 1024
_PORTAL_AD_TITLE_MAX_BYTES = 128
_PORTAL_AD_TEXT_MAX = 160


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
    ) -> None:
        self._settings = settings
        self._store = store
        self._ads = ads_service
        self._ai = ai_service

    # ---- helpers ---------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._settings.portal_enabled)

    def _factor(self) -> Decimal:
        return to_money(self._settings.portal_order_factor)

    def _image_price(self) -> Decimal:
        return to_money(self._settings.portal_ai_image_price_ton)

    def _currency(self) -> str:
        return (self._settings.portal_currency_label or "Gram").strip()

    def _ordered(self, value: Decimal) -> Decimal:
        product = value * self._factor()
        # Keep at least nine decimals for tiny CPM bids.
        return to_money(product)

    def _display_amount(
        self, order: dict[str, Any], value: object
    ) -> Decimal:
        """Convert an upstream amount back to the user-facing scale."""
        raw = to_money(value)
        if str(order.get("source") or "") == "admin_share":
            return raw
        factor = self._factor()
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
            "created_at": row.get("created_at"),
            "last_login_at": row.get("last_login_at"),
        }

    def _public_link(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "title": str(row.get("title") or ""),
            "url": str(row.get("url") or ""),
            "kind": str(row.get("kind") or "channel"),
            "description": str(row.get("description") or ""),
            "target_channels": _split_channels(
                str(row.get("target_channels") or "")
            ),
            "is_active": bool(row.get("is_active")),
            "user_count": int(row.get("user_count") or 0),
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
        payload: dict[str, Any] = {
            "id": int(row["id"]),
            "status": status,
            "status_label": _order_status_label(status),
            "title": str(row.get("title") or ""),
            "text": str(row.get("text") or ""),
            "promote_url": str(row.get("promote_url") or ""),
            "link_title": str(row.get("link_title") or ""),
            "link_id": row.get("link_id"),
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
            "can_delete": status not in {"deleted", "revoked"}
            and bool(row.get("ad_id")),
            "shared": str(row.get("source") or "") == "admin_share",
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
                    "shared_note": str(row.get("shared_note") or ""),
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
        return {
            "enabled": self.enabled,
            "currency": self._currency(),
            "ai_price_ton": money_str(self._image_price()),
            "ai_configured": configured,
            "min_cpm_gram": money_str(self._settings.portal_min_cpm_gram),
            "min_budget_gram": money_str(
                self._settings.portal_min_budget_gram
            ),
            "max_cpm_gram": money_str(self._settings.portal_max_cpm_gram),
            "max_budget_gram": money_str(
                self._settings.portal_max_budget_gram
            ),
        }

    async def dashboard(self, user_id: int) -> dict[str, Any]:
        user = await self._user(user_id)
        all_orders = await self._store.list_portal_orders(
            user_id=user_id, limit=100
        )
        stats = self._user_stats(all_orders)
        orders = all_orders[:6]
        transactions = await self._store.list_portal_transactions(
            user_id, limit=6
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

    def _user_stats(self, orders: list[dict[str, Any]]) -> dict[str, Any]:
        budget_total = Decimal("0")
        spent_total = Decimal("0")
        views = clicks = opens = 0
        active = 0
        for order in orders:
            budget_total += to_money(order.get("budget_input") or "0")
            spent_total += min(
                to_money(order.get("budget_input") or "0"),
                self._display_amount(order, order.get("spent_budget")),
            )
            views += int(order.get("views") or 0)
            clicks += int(order.get("clicks") or 0)
            opens += int(order.get("opens") or 0)
            if str(order.get("status") or "") in _ACTIVE_STATUSES:
                active += 1
        return {
            "order_count": len(orders),
            "active_count": active,
            "budget_total_ton": money_str(budget_total),
            "spent_total_ton": money_str(spent_total),
            "views": views,
            "clicks": clicks,
            "opens": opens,
        }

    async def list_links(self, user_id: int) -> list[dict[str, Any]]:
        await self._user(user_id)
        rows = await self._store.list_portal_user_links(
            user_id, active_only=True
        )
        return [self._public_link(row) for row in rows]

    async def list_transactions(
        self, user_id: int, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        await self._user(user_id)
        rows = await self._store.list_portal_transactions(
            user_id, limit=limit
        )
        return [self._public_transaction(row) for row in rows]

    # ---- AI image --------------------------------------------------------

    async def generate_ai_image(
        self,
        user_id: int,
        *,
        style: str = "tech",
        extra: str = "",
        theme_color: str = "auto",
        variation: int = 0,
    ) -> dict[str, Any]:
        user = await self._user(user_id)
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
                title="",
                subtitle="",
                theme_color=theme_color,
                style=style,
                layout="left",
                extra=extra,
                show_text=False,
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
            "provider": provider,
            "provider_label": str(generated.get("provider_label") or ""),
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

    # ---- order creation --------------------------------------------------

    async def _choose_account(
        self, ordered_budget: Decimal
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
        affordable = [
            account
            for account in accounts
            if to_money(getattr(account, "remaining_budget", 0))
            >= ordered_budget
        ]
        pool = affordable or accounts
        pool.sort(
            key=lambda account: (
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
        impression_frequency: int | None = None,
        photo_asset_id: int | None = None,
        photo_data: bytes | None = None,
        show_userpic: bool = False,
    ) -> dict[str, Any]:
        user = await self._user(user_id)
        link = await self._store.get_portal_link(link_id)
        if link is None:
            raise ToolError("PORTAL_LINK_NOT_FOUND", "推广链接不存在", status=404)
        if not await self._store.portal_user_can_use_link(user_id, link_id):
            raise ToolError(
                "PORTAL_LINK_FORBIDDEN",
                "该推广链接未分配给当前用户",
                status=403,
            )
        clean_title = (title or "").strip()
        clean_text = (text or "").strip()
        if not clean_title:
            raise ToolError("PORTAL_TITLE_REQUIRED", "请填写广告标题", status=400)
        if len(clean_title.encode("utf-8")) > _PORTAL_AD_TITLE_MAX_BYTES:
            raise ToolError(
                "PORTAL_TITLE_TOO_LONG",
                "广告标题不能超过 128 字节（约 42 个汉字）",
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

        asset_id: int | None = None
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
                    "PORTAL_IMAGE_TOO_LARGE", "广告图片不能超过 12 MB", status=400
                )
            asset = await self._store.create_portal_asset(
                user_id,
                photo_data,
                _image_media_type(photo_data),
                price_ton="0",
            )
            asset_id = int(asset["id"])

        account = await self._choose_account(ordered_budget)
        account_id = str(account.account_id)
        try:
            order, _ = await self._store.create_portal_order(
                user_id=user_id,
                source="portal",
                link_id=int(link["id"]),
                link_title=str(link.get("title") or ""),
                link_url=str(link.get("url") or ""),
                ads_account_id=account_id,
                ads_token_id=int(getattr(account, "token_row_id", 0) or 0)
                or None,
                ads_account_title=str(getattr(account, "title", "") or ""),
                the_title=clean_title,
                text=clean_text,
                promote_url=str(link.get("url") or ""),
                target_channels=str(link.get("target_channels") or ""),
                photo_asset_id=asset_id,
                photo_url="",
                cpm_input=clean_cpm,
                budget_input=clean_budget,
                cpm_ordered=ordered_cpm,
                budget_ordered=ordered_budget,
                status="creating",
                debit_amount=clean_budget,
                debit_description=f"投流下单：{link.get('title') or '推广链接'}",
            )
        except InsufficientPortalBalance as exc:
            raise ToolError(
                "PORTAL_BALANCE_LOW", str(exc), status=400
            ) from None
        order_id = int(order["id"])
        try:
            created = await self._ads.create_ad(
                account_id,
                title=clean_title,
                text=clean_text,
                promote_url=str(link.get("url") or ""),
                cpm=float(ordered_cpm),
                initial_budget=float(ordered_budget),
                channel_links=str(link.get("target_channels") or ""),
                photo_data=photo_data,
                show_userpic=bool(show_userpic and not photo_data),
                impression_frequency=impression_frequency,
                is_paused=False,
                submit_for_review=True,
            )
        except Exception as exc:  # noqa: BLE001 - refund before re-raising
            message = str(exc)[:500] or "Telegram Ads 创建失败"
            await self._store.update_portal_order(
                order_id,
                status="failed",
                error=message,
            )
            await self._safe_refund(
                user_id,
                clean_budget,
                description=f"投流订单 #{order_id} 创建失败退款",
            )
            if isinstance(exc, ToolError):
                raise
            raise ToolError(
                "PORTAL_ORDER_FAILED",
                f"创建投流失败：{message}",
                status=502,
            ) from None
        photo_url = ""
        photo = created.get("photo") if isinstance(created, dict) else None
        if isinstance(photo, dict):
            photo_url = str(photo.get("photo_url") or "")
        status = self._local_status(created)
        updated = await self._store.update_portal_order(
            order_id,
            ad_id=int(created.get("ad_id") or 0) or None,
            status=status,
            upstream_status=str(created.get("status") or ""),
            spent_budget=money_str(created.get("spent_budget") or "0"),
            remaining_budget=money_str(
                created.get("remaining_budget") or "0"
            ),
            views=int(created.get("views") or 0),
            clicks=int(created.get("clicks") or 0),
            opens=int(created.get("opens") or 0),
            photo_url=photo_url,
            last_synced_at=_now(),
        )
        refreshed = await self._store.get_portal_user(user_id) or user
        return {
            "order": self._public_order(updated or order),
            "balance_ton": money_str(refreshed.get("balance_ton") or "0"),
        }

    # ---- order sync ------------------------------------------------------

    @staticmethod
    def _local_status(ad: dict[str, Any]) -> str:
        status = str(ad.get("status") or "")
        if ad.get("is_paused") and status not in {"declined", "deleted"}:
            return "paused"
        return status or "active"

    async def _sync_one(self, order: dict[str, Any]) -> dict[str, Any]:
        if self._ads is None:
            return order
        ad_id = int(order.get("ad_id") or 0)
        account_id = str(order.get("ads_account_id") or "")
        if ad_id <= 0 or not account_id:
            return order
        try:
            ad = await self._ads.get_ad(account_id, ad_id)
        except Exception:  # noqa: BLE001 - keep the cached row on API errors
            return order
        if ad is None:
            return order
        decline = ad.get("decline_reason")
        decline_text = (
            json.dumps(decline, ensure_ascii=False) if isinstance(decline, dict) else ""
        )
        photo = ad.get("photo") if isinstance(ad, dict) else None
        photo_url = (
            str(photo.get("photo_url") or "") if isinstance(photo, dict) else ""
        )
        updated = await self._store.update_portal_order(
            int(order["id"]),
            status=self._local_status(ad),
            upstream_status=str(ad.get("status") or ""),
            spent_budget=money_str(ad.get("spent_budget") or "0"),
            remaining_budget=money_str(ad.get("remaining_budget") or "0"),
            views=int(ad.get("views") or 0),
            clicks=int(ad.get("clicks") or 0),
            opens=int(ad.get("opens") or 0),
            decline_reason=decline_text,
            photo_url=photo_url,
            last_synced_at=_now(),
        )
        return updated or order

    async def sync_user_orders(
        self, user_id: int, *, force: bool = False, max_age: float = 45.0
    ) -> None:
        orders = await self._store.list_portal_orders(
            user_id=user_id, limit=100
        )
        now = datetime.now(UTC)
        targets: list[dict[str, Any]] = []
        for order in orders:
            if str(order.get("status") or "") in _TERMINAL_STATUSES:
                continue
            if not order.get("ad_id"):
                continue
            last = str(order.get("last_synced_at") or "")
            if not force and last:
                try:
                    synced_at = datetime.fromisoformat(last)
                    if synced_at.tzinfo is None:
                        synced_at = synced_at.replace(tzinfo=UTC)
                    if now - synced_at < timedelta(seconds=max_age):
                        continue
                except ValueError:
                    pass
            targets.append(order)
        if not targets:
            return
        semaphore = asyncio.Semaphore(3)

        async def run(order: dict[str, Any]) -> None:
            async with semaphore:
                try:
                    await self._sync_one(order)
                except Exception:  # noqa: BLE001
                    logger.debug(
                        "portal_order_sync_failed", order_id=order.get("id")
                    )

        try:
            await asyncio.wait_for(
                asyncio.gather(*(run(order) for order in targets[:25])),
                timeout=10,
            )
        except TimeoutError:
            logger.debug("portal_order_sync_timed_out", user_id=user_id)

    async def list_orders(
        self, user_id: int, *, sync: bool = True
    ) -> list[dict[str, Any]]:
        await self._user(user_id)
        if sync:
            await self.sync_user_orders(user_id)
        rows = await self._store.list_portal_orders(user_id=user_id, limit=100)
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
        await self._user(user_id)
        order = await self._store.get_portal_order(order_id)
        if order is None or int(order["user_id"]) != int(user_id):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if order.get("revoked_at"):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if action == "refresh":
            synced = await self._sync_one(order)
            return {"order": self._public_order(synced)}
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
            ad = await self._ads.ad_action(account_id, ad_id, action)
            updated = await self._store.update_portal_order(
                order_id,
                status=self._local_status(ad),
                upstream_status=str(ad.get("status") or ""),
                spent_budget=money_str(ad.get("spent_budget") or "0"),
                remaining_budget=money_str(
                    ad.get("remaining_budget") or "0"
                ),
                views=int(ad.get("views") or 0),
                clicks=int(ad.get("clicks") or 0),
                opens=int(ad.get("opens") or 0),
                last_synced_at=_now(),
            )
            return {"order": self._public_order(updated or order)}
        if action == "delete":
            if self._ads is None:
                raise ToolError(
                    "PORTAL_ADS_UNAVAILABLE", "投流服务暂不可用", status=503
                )
            result = await self._ads.delete_ad(account_id, ad_id)
            refund = Decimal("0")
            if str(order.get("source") or "") == "portal":
                factor = self._factor() or Decimal("1")
                returned = to_money(result.get("returned_budget") or "0")
                refund = min(
                    to_money(order.get("budget_input") or "0"),
                    to_money(returned / factor),
                )
            if refund > 0:
                await self._store.adjust_portal_balance(
                    user_id,
                    refund,
                    kind="refund",
                    description=f"投流订单 #{order_id} 删除退款",
                )
            updated = await self._store.update_portal_order(
                order_id,
                status="deleted",
                deleted_at=_now(),
                remaining_budget="0",
                last_synced_at=_now(),
            )
            refreshed = await self._store.get_portal_user(user_id) or {}
            return {
                "order": self._public_order(updated or order),
                "refund_ton": money_str(refund),
                "balance_ton": money_str(
                    refreshed.get("balance_ton") or "0"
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
    ) -> dict[str, Any]:
        await self._user(user_id)
        order = await self._store.get_portal_order(order_id)
        if order is None or int(order["user_id"]) != int(user_id):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if order.get("revoked_at"):
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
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
        clean_title = title.strip() if title is not None else None
        clean_text = text.strip() if text is not None else None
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
            ordered_cpm = (
                clean_cpm
                if str(order.get("source") or "") == "admin_share"
                else max(
                    self._ordered(clean_cpm),
                    to_money(self._settings.portal_min_ordered_cpm_gram),
                )
            )
        if all(
            value is None
            for value in (clean_title, clean_text, clean_cpm, impression_frequency)
        ):
            raise ToolError(
                "PORTAL_EDIT_EMPTY", "没有需要修改的内容", status=400
            )
        ad = await self._ads.edit_ad(
            account_id,
            ad_id,
            title=clean_title,
            text=clean_text,
            cpm=float(ordered_cpm) if ordered_cpm is not None else None,
            impression_frequency=impression_frequency,
        )
        fields: dict[str, Any] = {
            "status": self._local_status(ad),
            "upstream_status": str(ad.get("status") or ""),
            "last_synced_at": _now(),
        }
        if clean_title is not None:
            fields["title"] = clean_title
        if clean_text is not None:
            fields["text"] = clean_text
        if clean_cpm is not None:
            fields["cpm_input"] = money_str(clean_cpm)
            fields["cpm_ordered"] = money_str(ordered_cpm or clean_cpm)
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
        return {
            "users": [
                self.public_user(row)
                | {"order_count": int(row.get("order_count") or 0)}
                for row in users
            ],
            "links": [self._public_link(row) for row in links],
            "stats": stats,
            "recent_orders": [self._public_order(row, admin=True) for row in orders],
            "config": await self.public_config(),
        }

    async def admin_list_orders(
        self, *, user_id: int | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        rows = await self._store.list_portal_orders(
            user_id=user_id, limit=limit
        )
        return [self._public_order(row, admin=True) for row in rows]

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
            "assigned_link_ids": sorted(assigned_ids),
            "orders": [self._public_order(row, admin=True) for row in orders],
            "transactions": [
                self._public_transaction(row) for row in transactions
            ],
        }

    async def admin_adjust_balance(
        self, user_id: int, amount: object, note: str = ""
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
                kind="recharge" if parsed > 0 else "adjust",
                description=(note or "管理员调整余额")[:500],
            )
        except InsufficientPortalBalance as exc:
            raise ToolError(
                "PORTAL_BALANCE_LOW", str(exc), status=400
            ) from None
        return {
            "user": self.public_user(updated),
            "transaction": self._public_transaction(transaction),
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

    async def admin_create_link(self, payload: dict[str, Any]) -> dict[str, Any]:
        clean = self._validate_link(payload)
        row = await self._store.create_portal_link(**clean)
        return self._public_link(row)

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
        clean: dict[str, Any] = {}
        required = (
            (
                ("title", "请填写链接名称"),
                ("url", "请填写推广链接"),
                ("kind", "请选择链接类型"),
                ("target_channels", "请填写至少一个投放目标频道"),
            )
            if not partial
            else ()
        )
        for field, message in required:
            if not str(payload.get(field) or "").strip():
                raise ToolError(
                    "PORTAL_LINK_FIELD_REQUIRED", message, status=400
                )
        if "title" in payload:
            title = str(payload.get("title") or "").strip()
            if not title:
                raise ToolError(
                    "PORTAL_LINK_TITLE_REQUIRED", "请填写链接名称", status=400
                )
            clean["title"] = title[:120]
        if "url" in payload:
            url = str(payload.get("url") or "").strip()
            if not url.lower().startswith(("https://", "http://", "tg://")):
                raise ToolError(
                    "PORTAL_LINK_URL_INVALID",
                    "推广链接必须以 https://、http:// 或 tg:// 开头",
                    status=400,
                )
            if len(url) > 256:
                raise ToolError(
                    "PORTAL_LINK_URL_TOO_LONG",
                    "推广链接不能超过 256 个字符",
                    status=400,
                )
            clean["url"] = url
        if "kind" in payload:
            kind = str(payload.get("kind") or "").strip()
            if kind not in _ALLOWED_LINK_KINDS:
                raise ToolError(
                    "PORTAL_LINK_KIND_INVALID", "链接类型不正确", status=400
                )
            clean["kind"] = kind
        if "target_channels" in payload:
            targets = str(payload.get("target_channels") or "").strip()
            if not targets:
                raise ToolError(
                    "PORTAL_LINK_TARGETS_REQUIRED",
                    "请填写至少一个投放目标频道",
                    status=400,
                )
            from app.channel_tool.ads_service import parse_target_channels

            channels = parse_target_channels(targets)
            clean["target_channels"] = "\n".join(channels)
        if "description" in payload:
            clean["description"] = str(payload.get("description") or "")[:500]
        if "is_active" in payload:
            clean["is_active"] = bool(payload.get("is_active"))
        return clean

    async def admin_delete_link(self, link_id: int) -> bool:
        return await self._store.delete_portal_link(link_id)

    async def admin_sync_all(self) -> int:
        orders = await self._store.list_portal_orders(limit=500)
        targets = [
            order
            for order in orders
            if order.get("ad_id")
            and str(order.get("status") or "") not in _TERMINAL_STATUSES
        ]
        semaphore = asyncio.Semaphore(4)
        synced = 0

        async def run(order: dict[str, Any]) -> None:
            nonlocal synced
            async with semaphore:
                try:
                    await self._sync_one(order)
                    synced += 1
                except Exception:  # noqa: BLE001
                    logger.debug(
                        "portal_admin_sync_failed", order_id=order.get("id")
                    )

        await asyncio.gather(*(run(order) for order in targets[:200]))
        return synced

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
            link_title="官方投流",
            link_url=str(ad.get("promote_url") or ""),
            ads_account_id=str(ad.get("account_id") or account_id),
            ads_token_id=int(ad.get("token_id") or 0) or None,
            ads_account_title=str(ad.get("account_title") or ""),
            the_title=str(ad.get("title") or ""),
            text=str(ad.get("text") or ""),
            promote_url=str(ad.get("promote_url") or ""),
            target_channels="",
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

    async def admin_revoke_share(self, order_id: int) -> dict[str, Any]:
        order = await self._store.get_portal_order(order_id)
        if order is None:
            raise ToolError("PORTAL_ORDER_NOT_FOUND", "投流订单不存在", status=404)
        if str(order.get("source") or "") != "admin_share":
            raise ToolError(
                "PORTAL_ORDER_NOT_SHARED", "该订单不是共享投流", status=400
            )
        updated = await self._store.update_portal_order(
            order_id,
            status="revoked",
            revoked_at=_now(),
        )
        return self._public_order(updated or order, admin=True)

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
