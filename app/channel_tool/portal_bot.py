"""Long-polling runtime for the user-facing portal bot.

The bot shares the Telegram login bot token: it answers /start with the
user's display name, portal balance and buttons for the Mini App and support.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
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

logger = structlog.get_logger(__name__)

POLL_TIMEOUT = 10
POLL_REQUEST_TIMEOUT = 15
MAX_POLL_BACKOFF = 15


def welcome_text(name: str, balance: str) -> str:
    return f"你好：{name}\n账户余额：{balance} TON"


def welcome_keyboard(
    miniapp_url: str,
    support_url: str,
    website_url: str = "",
) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    if miniapp_url:
        rows.append(
            [InlineKeyboardButton(text="启动小程序", url=miniapp_url)]
        )
    if website_url:
        rows.append(
            [InlineKeyboardButton(text="电脑访问", callback_data="desktop")]
        )
    if support_url:
        rows.append([InlineKeyboardButton(text="联系客服", url=support_url)])
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)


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
    ) -> None:
        self._telegram_login = telegram_login
        self._store = store
        self._settings = settings
        self._task: asyncio.Task[None] | None = None
        self._bot: Bot | None = None
        self._offset = 0
        self._stopping = False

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
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
        if command != "/start":
            return
        await self._send_welcome(bot, message)

    async def _answer_callback(self, bot: Bot, callback_id: str) -> None:
        try:
            await bot.answer_callback_query(callback_id)
        except TelegramBadRequest:
            pass

    async def _handle_callback(
        self, bot: Bot, callback: CallbackQuery
    ) -> None:
        await self._answer_callback(bot, callback.id)
        if callback.data != "desktop":
            return
        chat_id = 0
        if callback.message is not None:
            chat_id = callback.message.chat.id
        elif callback.from_user is not None:
            chat_id = callback.from_user.id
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

    async def _send_welcome(self, bot: Bot, message: Message) -> None:
        user = message.from_user
        assert user is not None
        row = await self._store.get_portal_user_by_tg_id(int(user.id))
        if row is None:
            row = await self._store.upsert_portal_user(
                tg_user_id=int(user.id),
                username=user.username or "",
                first_name=user.first_name or "",
                last_name=user.last_name or "",
            )
        balance = money_str(row.get("balance_ton") or "0")
        website_url = self._website_url()
        keyboard = welcome_keyboard(
            self._miniapp_url(), self._support_url(), website_url
        )
        try:
            await bot.send_message(
                chat_id=message.chat.id,
                text=welcome_text(_display_name(message, row), balance),
                reply_markup=keyboard,
                parse_mode=None,
            )
        except TelegramBadRequest as exc:
            logger.warning("portal_bot_send_failed", error=str(exc))

    def _miniapp_url(self) -> str:
        return str(
            getattr(self._settings, "portal_miniapp_url", "") or ""
        ).strip()

    def _website_url(self) -> str:
        return (
            str(getattr(self._settings, "portal_website_url", "") or "").strip()
            or "https://www.adstg.org"
        )

    def _support_url(self) -> str:
        username = str(
            getattr(self._settings, "support_username", "") or ""
        ).strip().lstrip("@")
        return f"https://t.me/{username}" if username else ""
