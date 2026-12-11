"""Bot API client for managing an existing bot with its token."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import BufferedInputFile, InputProfilePhotoStatic

from app.channel_tool.service import ToolError
from app.config import Settings


class BotApiService:
    """Small wrapper around the Bot API methods that manage the bot itself."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @asynccontextmanager
    async def _bot(self, token: str) -> AsyncIterator[Bot]:
        proxy = self._settings.telegram_proxy.strip() or None
        session = AiohttpSession(proxy=proxy)
        bot = Bot(token=token, session=session)
        try:
            yield bot
        finally:
            try:
                await bot.session.close()
            except Exception:
                pass

    @staticmethod
    def _translate(exc: Exception) -> ToolError:
        if isinstance(exc, TelegramRetryAfter):
            return ToolError(
                "FLOOD_WAIT",
                f"操作过于频繁，请等待 {int(exc.retry_after)} 秒后重试",
                status=429,
                wait_seconds=int(exc.retry_after),
            )
        if isinstance(exc, TelegramUnauthorizedError):
            return ToolError(
                "BOT_TOKEN_INVALID",
                "机器人 token 无效或已失效",
                status=400,
            )
        if isinstance(exc, TelegramBadRequest):
            return ToolError(
                "BOT_API_REJECTED",
                "Telegram 拒绝了这次机器人资料修改，请检查内容/图片格式",
                status=400,
            )
        if isinstance(exc, (TelegramNetworkError, TelegramServerError)):
            return ToolError(
                "NETWORK_ERROR",
                "无法连接 Telegram Bot API，请检查网络或 TELEGRAM_PROXY",
                status=502,
            )
        if isinstance(exc, TelegramAPIError):
            return ToolError(
                "BOT_API_ERROR",
                "Telegram Bot API 返回错误，请稍后重试",
                status=502,
            )
        return ToolError("BOT_API_ERROR", "Telegram Bot API 调用失败", status=502)

    async def get_me(self, token: str) -> dict[str, Any]:
        try:
            async with self._bot(token) as bot:
                user = await bot.get_me()
                return {
                    "id": int(user.id),
                    "username": user.username,
                    "name": user.first_name,
                }
        except ToolError:
            raise
        except Exception as exc:
            raise self._translate(exc) from None

    async def get_profile(self, token: str) -> dict[str, Any]:
        """Read the bot identity plus its descriptions in one session."""
        result: dict[str, Any] = {
            "id": 0,
            "username": None,
            "name": "",
            "description": None,
            "description_fetched": False,
            "short_description": None,
            "short_description_fetched": False,
            "warnings": [],
        }
        try:
            async with self._bot(token) as bot:
                user = await bot.get_me()
                result.update(
                    {
                        "id": int(user.id),
                        "username": user.username,
                        "name": user.first_name,
                    }
                )
                try:
                    description = await bot.get_my_description()
                except TelegramAPIError:
                    result["warnings"].append("无法读取机器人简介")
                else:
                    result["description"] = description.description
                    result["description_fetched"] = True
                try:
                    short = await bot.get_my_short_description()
                except TelegramAPIError:
                    result["warnings"].append("无法读取机器人关于信息")
                else:
                    result["short_description"] = short.short_description
                    result["short_description_fetched"] = True
                return result
        except ToolError:
            raise
        except Exception as exc:
            raise self._translate(exc) from None

    async def set_name(self, token: str, name: str) -> None:
        try:
            async with self._bot(token) as bot:
                await bot.set_my_name(name=name)
        except ToolError:
            raise
        except Exception as exc:
            raise self._translate(exc) from None

    async def set_description(self, token: str, description: str) -> None:
        try:
            async with self._bot(token) as bot:
                await bot.set_my_description(description=description)
        except ToolError:
            raise
        except Exception as exc:
            raise self._translate(exc) from None

    async def set_short_description(
        self,
        token: str,
        short_description: str,
    ) -> None:
        try:
            async with self._bot(token) as bot:
                await bot.set_my_short_description(
                    short_description=short_description
                )
        except ToolError:
            raise
        except Exception as exc:
            raise self._translate(exc) from None

    async def set_photo(self, token: str, data: bytes) -> None:
        if not data.startswith(b"\xff\xd8\xff"):
            raise ToolError(
                "BOT_PHOTO_INVALID",
                "机器人头像必须是 JPG 格式",
                status=400,
            )
        if len(data) > 10 * 1024 * 1024:
            raise ToolError(
                "BOT_PHOTO_TOO_LARGE",
                "机器人头像不能超过 10 MB",
                status=400,
            )
        try:
            async with self._bot(token) as bot:
                photo = InputProfilePhotoStatic(
                    photo=BufferedInputFile(data, filename="bot-photo.jpg")
                )
                await bot.set_my_profile_photo(photo=photo)
        except ToolError:
            raise
        except Exception as exc:
            raise self._translate(exc) from None
