"""Long-polling runtime for the user-facing portal bot.

The bot shares the Telegram login bot token: it answers /start with the
user's display name, portal balance and buttons for the Mini App and support.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import structlog
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatType
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramConflictError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)

from app.channel_tool.money import money_str
from app.channel_tool.service import ToolError

logger = structlog.get_logger(__name__)

POLL_TIMEOUT = 10
POLL_REQUEST_TIMEOUT = 15
MAX_POLL_BACKOFF = 15

_RECHARGE_STATUS_LABELS = {
    "pending": "等待支付",
    "paid": "已到账",
    "expired": "已过期",
}


def welcome_text(name: str, balance: str) -> str:
    return f"你好：{name}\n账户余额：{balance} TON"


def welcome_keyboard(
    miniapp_url: str,
    support_url: str,
    website_url: str = "",
    *,
    recharge_enabled: bool = False,
) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    top_row: list[InlineKeyboardButton] = []
    if recharge_enabled:
        top_row.append(
            InlineKeyboardButton(
                text="💰 充值", callback_data="recharge:menu"
            )
        )
    if support_url:
        top_row.append(
            InlineKeyboardButton(text="💬 联系客服", url=support_url)
        )
    if top_row:
        rows.append(top_row)
    if website_url:
        rows.append(
            [InlineKeyboardButton(text="💻 电脑访问", callback_data="desktop")]
        )
    if miniapp_url:
        rows.append(
            [InlineKeyboardButton(text="🚀 启动小程序", url=miniapp_url)]
        )
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recharge_menu_text(
    config: dict[str, Any], support_username: str = ""
) -> str:
    rate = str(config.get("rate_ton_per_usdt") or "").strip()
    lines = ["USDT 充值", "请选择充值金额（USDT）"]
    if rate:
        lines.append(f"当前汇率：1 USDT = {rate} TON")
    lines.append("仅支持 TRC20 网络")
    lines.append("")
    lines.append("也可以联系客服充值")
    lines.append("客服支持虚拟货币、微信、支付宝充值")
    username = support_username.strip().lstrip("@")
    if username:
        lines.append(f"客服：@{username}")
    return "\n".join(lines)


def recharge_amount_keyboard(config: dict[str, Any]) -> InlineKeyboardMarkup:
    presets = [
        str(item)
        for item in (config.get("presets") or ["10", "20", "50", "100", "300"])
    ]
    buttons = [
        InlineKeyboardButton(
            text=f"{amount} USDT",
            callback_data=f"recharge:amount:{amount}",
        )
        for amount in presets
    ]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(
        [InlineKeyboardButton(text="自定义金额", callback_data="recharge:custom")]
    )
    rows.append(
        [InlineKeyboardButton(text="取消", callback_data="recharge:cancel")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_expiry(value: object) -> str:
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(value or "")


def recharge_confirm_text(quote: dict[str, Any]) -> str:
    return "\n".join(
        [
            "确认充值",
            "",
            f"充值金额：{quote.get('base_amount_usdt')} USDT",
            f"到账金额：{quote.get('ton_amount')} TON",
            f"汇率：1 USDT = {quote.get('rate_ton_per_usdt')} TON",
            f"有效期：{quote.get('ttl_minutes')} 分钟",
            "",
            "确认后将生成专属支付金额和收款地址，请在有效期内完成转账。",
            "仅支持 TRC20 网络。",
        ]
    )


def recharge_confirm_keyboard(amount: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="确认充值",
                    callback_data=f"recharge:confirm:{amount}",
                ),
                InlineKeyboardButton(text="取消", callback_data="recharge:cancel"),
            ]
        ]
    )


def recharge_order_text(order: dict[str, Any]) -> str:
    status = str(order.get("status") or "pending")
    status_label = _RECHARGE_STATUS_LABELS.get(status, status)
    lines = [
        f"充值订单 #{order.get('id')}",
        f"状态：{status_label}",
        "",
        f"充值金额：{order.get('base_amount_usdt')} USDT",
        f"支付金额：{order.get('pay_amount_usdt')} USDT",
        f"到账金额：{order.get('ton_amount')} TON",
        f"汇率：1 USDT = {order.get('rate_ton_per_usdt')} TON",
        f"收款地址（TRC20）：\n{order.get('wallet_address')}",
        "",
        f"过期时间：{_format_expiry(order.get('expires_at'))}",
    ]
    if status == "paid":
        lines.append("已到账，TON 余额已更新。")
    elif status == "expired":
        lines.append("订单已过期，请重新创建。")
    else:
        lines.append("请使用 TRC20 网络并精确转账支付金额，否则无法自动到账。")
    lines.append("")
    lines.append("其他充值方式可联系客服（支持虚拟货币、微信、支付宝充值）。")
    return "\n".join(lines)


def _display_name(message: Message, row: dict[str, Any]) -> str:
    user = message.from_user
    first = str(row.get("first_name") or getattr(user, "first_name", "") or "").strip()
    last = str(row.get("last_name") or getattr(user, "last_name", "") or "").strip()
    name = " ".join(part for part in (first, last) if part).strip()
    if name:
        return name
    username = str(row.get("username") or getattr(user, "username", "") or "").strip()
    return f"@{username}" if username else "朋友"


class PortalBotRuntime:
    """Answer /start from the login bot with balance and Mini App links."""

    def __init__(
        self,
        *,
        telegram_login: Any,
        store: Any,
        settings: Any,
        recharge: Any = None,
    ) -> None:
        self._telegram_login = telegram_login
        self._store = store
        self._settings = settings
        self._recharge = recharge
        self._task: asyncio.Task[None] | None = None
        self._bot: Bot | None = None
        self._offset = 0
        self._stopping = False
        self._awaiting_amount: set[int] = set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        credentials = await self._telegram_login.bot_credentials()
        token = str((credentials or {}).get("token") or "").strip()
        if not token:
            logger.info("portal_bot_token_missing")
            return
        self._stopping = False
        self._task = asyncio.create_task(
            self._run(token), name="portal-bot"
        )
        logger.info(
            "portal_bot_started",
            bot_username=(credentials or {}).get("username"),
        )

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("portal_bot_stop_failed")
        if self._bot is not None:
            with suppress(Exception):
                await self._bot.session.close()
            self._bot = None

    async def reload(self) -> None:
        """Restart polling after the login bot token changes."""
        await self.stop()
        self._offset = 0
        await self.start()

    async def _run(self, token: str) -> None:
        proxy = str(
            getattr(self._settings, "telegram_proxy", "") or ""
        ).strip()
        session = AiohttpSession(proxy=proxy) if proxy else AiohttpSession()
        bot = Bot(token=token, session=session)
        self._bot = bot
        backoff = 2
        try:
            while not self._stopping:
                try:
                    updates = await bot.get_updates(
                        offset=self._offset,
                        timeout=POLL_TIMEOUT,
                        allowed_updates=["message", "callback_query"],
                        request_timeout=POLL_REQUEST_TIMEOUT,
                    )
                except TelegramConflictError as exc:
                    logger.warning("portal_bot_conflict", error=str(exc))
                    return
                except TelegramUnauthorizedError as exc:
                    logger.warning("portal_bot_unauthorized", error=str(exc))
                    return
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after)
                    continue
                except (TelegramNetworkError, TelegramServerError) as exc:
                    logger.warning(
                        "portal_bot_network_error",
                        error=str(exc),
                        backoff=backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, MAX_POLL_BACKOFF)
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("portal_bot_poll_failed")
                    await asyncio.sleep(5)
                    continue

                backoff = 2
                for update in updates:
                    self._offset = update.update_id + 1
                    try:
                        await self._handle_update(bot, update)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "portal_bot_update_failed",
                            update_id=update.update_id,
                        )
        finally:
            with suppress(Exception):
                await bot.session.close()
            if self._bot is bot:
                self._bot = None

    async def _handle_update(self, bot: Bot, update: Update) -> None:
        if update.callback_query is not None:
            await self._handle_callback(bot, update.callback_query)
            return
        message = update.message
        if message is None or message.from_user is None:
            return
        if message.chat.type != ChatType.PRIVATE:
            return
        text = (message.text or "").strip()
        if not text:
            return
        user_id = int(message.from_user.id)
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
        if command == "/start":
            self._awaiting_amount.discard(user_id)
            await self._send_welcome(bot, message)
            return
        if user_id in self._awaiting_amount:
            await self._handle_custom_amount(bot, message, text)

    async def _answer_callback(self, bot: Bot, callback_id: str) -> None:
        try:
            await bot.answer_callback_query(callback_id)
        except TelegramBadRequest:
            pass

    async def _handle_callback(
        self, bot: Bot, callback: CallbackQuery
    ) -> None:
        await self._answer_callback(bot, callback.id)
        data = str(callback.data or "")
        if data == "desktop":
            await self._handle_desktop(bot, callback)
            return
        if data.startswith("recharge:"):
            await self._handle_recharge_callback(bot, callback, data)

    @staticmethod
    def _callback_chat_id(callback: CallbackQuery) -> int:
        if callback.message is not None:
            return int(callback.message.chat.id)
        if callback.from_user is not None:
            return int(callback.from_user.id)
        return 0

    async def _handle_desktop(
        self, bot: Bot, callback: CallbackQuery
    ) -> None:
        chat_id = self._callback_chat_id(callback)
        website_url = self._website_url()
        if not chat_id or not website_url:
            return
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    "请在电脑端浏览器打开：\n"
                    f"{website_url}\n"
                    "电脑操作更流畅"
                ),
                parse_mode=None,
            )
        except TelegramBadRequest as exc:
            logger.warning(
                "portal_bot_desktop_send_failed", error=str(exc)
            )

    def _recharge_enabled(self) -> bool:
        return self._recharge is not None and bool(
            getattr(self._recharge, "enabled", False)
        )

    async def _send_text(
        self,
        bot: Bot,
        chat_id: int,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        try:
            await bot.send_message(
                chat_id=int(chat_id),
                text=text,
                reply_markup=reply_markup,
                parse_mode=None,
            )
        except TelegramBadRequest as exc:
            logger.warning("portal_bot_send_failed", error=str(exc))

    async def send_notice(self, tg_user_id: int, text: str) -> None:
        """Push a recharge result notice to a user who started the bot."""
        bot = self._bot
        if bot is None:
            return
        try:
            await bot.send_message(
                chat_id=int(tg_user_id), text=text, parse_mode=None
            )
        except TelegramBadRequest as exc:
            logger.warning("portal_bot_notice_failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - notice is best effort
            logger.warning(
                "portal_bot_notice_failed", error_type=type(exc).__name__
            )

    async def _ensure_portal_user(self, user: Any) -> dict[str, Any]:
        row = await self._store.get_portal_user_by_tg_id(int(user.id))
        if row is None:
            row = await self._store.upsert_portal_user(
                tg_user_id=int(user.id),
                username=user.username or "",
                first_name=user.first_name or "",
                last_name=user.last_name or "",
            )
        return row

    async def _handle_recharge_callback(
        self, bot: Bot, callback: CallbackQuery, data: str
    ) -> None:
        user = callback.from_user
        if user is None:
            return
        chat_id = self._callback_chat_id(callback)
        if not chat_id:
            return
        user_id = int(user.id)
        if data == "recharge:cancel":
            self._awaiting_amount.discard(user_id)
            await self._send_text(
                bot, chat_id, "已取消充值。发送 /start 返回主菜单。"
            )
            return
        if not self._recharge_enabled():
            await self._send_text(
                bot,
                chat_id,
                "自动充值暂未开放，请联系客服（支持虚拟货币、微信、支付宝充值）。",
            )
            return
        row = await self._ensure_portal_user(user)
        if data == "recharge:menu":
            self._awaiting_amount.discard(user_id)
            config = await self._recharge.public_config()
            await self._send_text(
                bot,
                chat_id,
                recharge_menu_text(config, self._support_username()),
                reply_markup=recharge_amount_keyboard(config),
            )
            return
        if data == "recharge:custom":
            self._awaiting_amount.add(user_id)
            config = await self._recharge.public_config()
            await self._send_text(
                bot,
                chat_id,
                "请输入自定义充值金额（整数 USDT）\n"
                f"范围：{config.get('min_usdt')} - {config.get('max_usdt')} "
                "USDT\n发送 /start 可取消",
            )
            return
        if data.startswith("recharge:amount:"):
            self._awaiting_amount.discard(user_id)
            amount = data.split(":", 2)[2]
            await self._send_recharge_confirm(bot, chat_id, amount)
            return
        if data.startswith("recharge:confirm:"):
            self._awaiting_amount.discard(user_id)
            amount = data.split(":", 2)[2]
            await self._create_and_send_order(
                bot, chat_id, int(row["id"]), amount
            )
            return
        if data.startswith("recharge:order:"):
            try:
                order_id = int(data.split(":", 2)[2])
                order = await self._recharge.get_order(
                    int(row["id"]), order_id
                )
            except ToolError as exc:
                await self._send_text(bot, chat_id, exc.message)
                return
            except (TypeError, ValueError):
                return
            await self._send_recharge_order(bot, chat_id, order)

    async def _send_recharge_confirm(
        self, bot: Bot, chat_id: int, amount: str, *, retry_hint: bool = False
    ) -> bool:
        try:
            quote = await self._recharge.quote_order(amount)
        except ToolError as exc:
            message = exc.message
            if retry_hint:
                message += "\n请重新输入金额，或发送 /start 返回。"
            await self._send_text(bot, chat_id, message)
            return False
        except Exception:  # noqa: BLE001 - bot must answer
            logger.exception("portal_bot_recharge_quote_failed")
            await self._send_text(bot, chat_id, "获取充值信息失败，请稍后重试。")
            return False
        await self._send_text(
            bot,
            chat_id,
            recharge_confirm_text(quote),
            reply_markup=recharge_confirm_keyboard(
                str(quote.get("base_amount_usdt") or amount)
            ),
        )
        return True

    async def _create_and_send_order(
        self, bot: Bot, chat_id: int, user_id: int, amount: str
    ) -> None:
        try:
            order = await self._recharge.create_order(user_id, amount)
        except ToolError as exc:
            await self._send_text(bot, chat_id, exc.message)
            return
        except Exception:  # noqa: BLE001 - bot must answer
            logger.exception("portal_bot_recharge_failed")
            await self._send_text(bot, chat_id, "创建充值订单失败，请稍后重试。")
            return
        await self._send_recharge_order(bot, chat_id, order)

    async def _send_recharge_order(
        self, bot: Bot, chat_id: int, order: dict[str, Any]
    ) -> None:
        status = str(order.get("status") or "pending")
        rows: list[list[InlineKeyboardButton]] = []
        if status == "pending":
            rows.append(
                [
                    InlineKeyboardButton(
                        text="刷新状态",
                        callback_data=f"recharge:order:{order.get('id')}",
                    )
                ]
            )
        rows.append(
            [InlineKeyboardButton(text="返回", callback_data="recharge:menu")]
        )
        await self._send_text(
            bot,
            chat_id,
            recharge_order_text(order),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )

    async def _handle_custom_amount(
        self, bot: Bot, message: Message, text: str
    ) -> None:
        user = message.from_user
        assert user is not None
        user_id = int(user.id)
        chat_id = int(message.chat.id)
        if not self._recharge_enabled():
            self._awaiting_amount.discard(user_id)
            await self._send_text(
                bot,
                chat_id,
                "自动充值暂未开放，请联系客服（支持虚拟货币、微信、支付宝充值）。",
            )
            return
        confirmed = await self._send_recharge_confirm(
            bot, chat_id, text, retry_hint=True
        )
        if confirmed:
            self._awaiting_amount.discard(user_id)

    async def _send_welcome(self, bot: Bot, message: Message) -> None:
        user = message.from_user
        assert user is not None
        row = await self._ensure_portal_user(user)
        marked = await self._store.mark_portal_user_bot_started(int(user.id))
        if marked is not None:
            row = marked
        balance = money_str(row.get("balance_ton") or "0")
        website_url = self._website_url()
        keyboard = welcome_keyboard(
            self._miniapp_url(),
            self._support_url(),
            website_url,
            recharge_enabled=self._recharge_enabled(),
        )
        await self._send_text(
            bot,
            message.chat.id,
            welcome_text(_display_name(message, row), balance),
            reply_markup=keyboard,
        )

    def _miniapp_url(self) -> str:
        return str(
            getattr(self._settings, "portal_miniapp_url", "") or ""
        ).strip()

    def _website_url(self) -> str:
        return (
            str(getattr(self._settings, "portal_website_url", "") or "").strip()
            or "https://www.adstg.org"
        )

    def _support_username(self) -> str:
        return (
            str(getattr(self._settings, "support_username", "") or "")
            .strip()
            .lstrip("@")
        )

    def _support_url(self) -> str:
        username = self._support_username()
        return f"https://t.me/{username}" if username else ""
