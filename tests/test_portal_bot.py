from __future__ import annotations

from app.channel_tool.portal_bot import welcome_keyboard, welcome_text


def test_portal_bot_welcome_text() -> None:
    assert welcome_text("小明", "12.5") == "你好：小明\n账户余额：12.5 TON"
    assert welcome_text("小明", "0") == "你好：小明\n账户余额：0 TON"


def test_portal_bot_welcome_keyboard_has_miniapp_and_support() -> None:
    keyboard = welcome_keyboard(
        "https://t.me/adstgorgbot/miniapp",
        "https://t.me/adstgkf",
    )
    assert keyboard is not None
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    assert [button.text for button in buttons] == ["启动小程序", "联系客服"]
    assert [button.url for button in buttons] == [
        "https://t.me/adstgorgbot/miniapp",
        "https://t.me/adstgkf",
    ]


def test_portal_bot_welcome_keyboard_can_be_empty() -> None:
    assert welcome_keyboard("", "") is None
