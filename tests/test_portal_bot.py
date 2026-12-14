from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from aiogram.enums import ChatType
from aiogram.types import Chat, Message, Update, User

from app.channel_tool.portal_bot import (
    PortalBotRuntime,
    welcome_keyboard,
    welcome_text,
)


def test_portal_bot_welcome_text() -> None:
    assert (
        welcome_text("小明", "12.5", "https://www.adstg.org")
        == "你好：小明\n账户余额：12.5 TON"
        "\n\n电脑端浏览器打开 https://www.adstg.org，操作更流畅"
    )
    assert welcome_text("小明", "0") == "你好：小明\n账户余额：0 TON"


def test_portal_bot_welcome_keyboard_has_miniapp_and_support() -> None:
    keyboard = welcome_keyboard(
        "https://t.me/adstgorgbot/miniapp",
        "https://t.me/adstgkf",
        "https://www.adstg.org",
    )
    assert keyboard is not None
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    assert [button.text for button in buttons] == [
        "启动小程序",
        "电脑访问",
        "联系客服",
    ]
    assert [button.url for button in buttons] == [
        "https://t.me/adstgorgbot/miniapp",
        "https://www.adstg.org",
        "https://t.me/adstgkf",
    ]


def test_portal_bot_welcome_keyboard_can_be_empty() -> None:
    assert welcome_keyboard("", "") is None


def test_portal_bot_answers_start_with_name_and_balance() -> None:
    class _Store:
        async def get_portal_user_by_tg_id(self, tg_id: int) -> dict[str, Any]:
            assert tg_id == 7
            return {
                "first_name": "小明",
                "last_name": "",
                "username": "ming",
                "balance_ton": "12.5",
            }

    class _Bot:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        async def send_message(self, **kwargs: Any) -> None:
            self.sent.append(kwargs)

    settings = SimpleNamespace(
        portal_miniapp_url="https://t.me/adstgorgbot/miniapp",
        portal_website_url="https://www.adstg.org",
        support_username="adstgkf",
    )
    runtime = PortalBotRuntime(
        telegram_login=SimpleNamespace(),
        store=_Store(),
        settings=settings,
    )
    bot = _Bot()
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=7, type=ChatType.PRIVATE),
        from_user=User(id=7, is_bot=False, first_name="小明"),
        text="/start",
    )
    asyncio.run(
        runtime._handle_update(bot, Update(update_id=1, message=message))
    )
    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert sent["chat_id"] == 7
    assert (
        sent["text"]
        == "你好：小明\n账户余额：12.5 TON"
        "\n\n电脑端浏览器打开 https://www.adstg.org，操作更流畅"
    )
    buttons = [
        button
        for row in sent["reply_markup"].inline_keyboard
        for button in row
    ]
    assert [button.text for button in buttons] == [
        "启动小程序",
        "电脑访问",
        "联系客服",
    ]
    assert [button.url for button in buttons] == [
        "https://t.me/adstgorgbot/miniapp",
        "https://www.adstg.org",
        "https://t.me/adstgkf",
    ]
