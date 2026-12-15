from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app.channel_tool.portal_bot import (
    PortalBotRuntime,
    welcome_keyboard,
    welcome_text,
)


def test_portal_bot_welcome_text() -> None:
    assert welcome_text("小明", "12.5") == "你好：小明\n账户余额：12.5 TON"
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
        "💬 联系客服",
        "💻 电脑访问",
        "🚀 启动小程序",
    ]
    assert buttons[0].url == "https://t.me/adstgkf"
    assert buttons[1].callback_data == "desktop"
    assert buttons[1].url is None
    assert buttons[2].url == "https://t.me/adstgorgbot/miniapp"


def test_portal_bot_welcome_keyboard_can_be_empty() -> None:
    assert welcome_keyboard("", "") is None


def test_portal_bot_answers_start_with_name_and_balance() -> None:
    class _Store:
        def __init__(self) -> None:
            self.marked: list[int] = []

        async def get_portal_user_by_tg_id(self, tg_id: int) -> dict[str, Any]:
            assert tg_id == 7
            return {
                "first_name": "小明",
                "last_name": "",
                "username": "ming",
                "balance_ton": "12.5",
            }

        async def mark_portal_user_bot_started(
            self, tg_id: int
        ) -> dict[str, Any]:
            self.marked.append(tg_id)
            return {
                "first_name": "小明",
                "last_name": "",
                "username": "ming",
                "balance_ton": "12.5",
                "bot_started_at": "2026-12-15T00:00:00+00:00",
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
    store = _Store()
    runtime = PortalBotRuntime(
        telegram_login=SimpleNamespace(),
        store=store,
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
    assert store.marked == [7]
    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert sent["chat_id"] == 7
    assert sent["text"] == "你好：小明\n账户余额：12.5 TON"
    buttons = [
        button
        for row in sent["reply_markup"].inline_keyboard
        for button in row
    ]
    assert [button.text for button in buttons] == [
        "💬 联系客服",
        "💻 电脑访问",
        "🚀 启动小程序",
    ]
    assert buttons[0].url == "https://t.me/adstgkf"
    assert buttons[1].callback_data == "desktop"
    assert buttons[1].url is None
    assert buttons[2].url == "https://t.me/adstgorgbot/miniapp"


def test_portal_bot_desktop_button_sends_browser_hint() -> None:
    class _Bot:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []
            self.answered: list[str] = []

        async def answer_callback_query(self, callback_id: str) -> None:
            self.answered.append(callback_id)

        async def send_message(self, **kwargs: Any) -> None:
            self.sent.append(kwargs)

    settings = SimpleNamespace(portal_website_url="https://www.adstg.org")
    runtime = PortalBotRuntime(
        telegram_login=SimpleNamespace(),
        store=SimpleNamespace(),
        settings=settings,
    )
    user = User(id=7, is_bot=False, first_name="小明")
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=7, type=ChatType.PRIVATE),
        from_user=user,
        text="/start",
    )
    callback = CallbackQuery(
        id="cb1",
        from_user=user,
        chat_instance="test",
        message=message,
        data="desktop",
    )
    bot = _Bot()
    asyncio.run(
        runtime._handle_update(bot, Update(update_id=2, callback_query=callback))
    )
    assert bot.answered == ["cb1"]
    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert sent["chat_id"] == 7
    assert "请在电脑端浏览器打开" in sent["text"]
    assert "https://www.adstg.org" in sent["text"]
