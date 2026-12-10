from __future__ import annotations

import pytest

from app.config import Settings


def test_runtime_requires_bot_token() -> None:
    settings = Settings(bot_token="", disable_bot_runtime=False, use_polling=True)
    with pytest.raises(RuntimeError, match="BOT_TOKEN"):
        settings.validate_runtime()


def test_webhook_requires_base_url_and_secret() -> None:
    settings = Settings(
        bot_token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        disable_bot_runtime=False,
        use_polling=False,
        webhook_base_url="",
        webhook_secret="",
    )
    with pytest.raises(RuntimeError, match="WEBHOOK_BASE_URL"):
        settings.validate_runtime()
