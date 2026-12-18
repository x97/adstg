from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.channel_tool.telegram_login import (
    LOGIN_LEGACY_BOT_SETTING,
    LOGIN_TOKEN_SETTING,
    TelegramLoginService,
)
from app.config import Settings

BOT_TOKEN = "123456789:AAH-test-token-abcdefghijklmnopqrstuv"
BOT_ID = 123456789
BOT_USERNAME = "adstg_login_bot"


def _settings(tmp_path: Any) -> Settings:
    return Settings(
        _env_file=None,
        channel_tool_password="test-password",
        channel_tool_session_dir=str(tmp_path / "sessions"),
        channel_tool_db_path=str(tmp_path / "channel_tool.db"),
        channel_tool_public_url="https://adstg.example.com",
        channel_tool_auto_connect=False,
        admin_enable_scheduler=False,
    )


def _request(settings: Settings) -> Any:
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=settings)),
        base_url="http://127.0.0.1:8090/",
    )


def _signed_query(
    *,
    token: str = BOT_TOKEN,
    auth_date: int | None = None,
    **overrides: str,
) -> dict[str, str]:
    data = {
        "id": "42",
        "first_name": "Ada",
        "last_name": "Lovelace",
        "username": "ada",
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
    }
    data.update(overrides)
    check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret = hashlib.sha256(token.encode("utf-8")).digest()
    data["hash"] = hmac.new(
        secret, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return data


def _signed_init_data(
    *,
    token: str = BOT_TOKEN,
    auth_date: int | None = None,
    user_id: int = 42,
) -> str:
    data = {
        "query_id": "AAH-test-query",
        "user": json.dumps(
            {
                "id": user_id,
                "first_name": "Ada",
                "last_name": "Lovelace",
                "username": "ada",
            },
            separators=(",", ":"),
        ),
        "auth_date": str(
            auth_date if auth_date is not None else int(time.time())
        ),
    }
    check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret = hmac.new(
        b"WebAppData", token.encode("utf-8"), hashlib.sha256
    ).digest()
    data["hash"] = hmac.new(
        secret, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return urlencode(data)


class _FakeBotApi:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get_me(self, token: str) -> dict[str, Any]:
        self.calls.append(token)
        if token != BOT_TOKEN:
            raise ToolError("BOT_TOKEN_INVALID", "机器人 token 无效或已失效", status=400)
        return {"id": BOT_ID, "username": BOT_USERNAME, "name": "adstg Login"}


def _service(
    store: ChannelStore,
    settings: Settings,
    api: Any = None,
) -> TelegramLoginService:
    return TelegramLoginService(
        SimpleNamespace(store=store),
        settings,
        bot_api=api or _FakeBotApi(),
    )


async def test_telegram_login_config_and_start_url(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    await store.init()
    try:
        api = _FakeBotApi()
        service = _service(store, settings, api)
        assert await store.ping() is True

        assert (await service.config())["configured"] is False
        with pytest.raises(ToolError) as exc_info:
            await service.start_url(_request(settings))
        assert exc_info.value.code == "TELEGRAM_LOGIN_NOT_CONFIGURED"

        data = await service.set_config(
            bot_token=BOT_TOKEN, allowed_ids="42, 99"
        )
        assert data["configured"] is True
        assert data["active"] is True
        assert data["bot_id"] == BOT_ID
        assert data["bot_username"] == BOT_USERNAME
        assert data["allowed_ids"] == [42, 99]
        assert api.calls == [BOT_TOKEN]
        assert await store.get_web_secret(LOGIN_TOKEN_SETTING) == BOT_TOKEN

        url = await service.start_url(_request(settings))
        assert url.startswith("https://oauth.telegram.org/auth?")
        assert f"bot_id={BOT_ID}" in url
        assert "origin=https%3A%2F%2Fadstg.example.com" in url
        assert (
            "return_to=https%3A%2F%2Fadstg.example.com%2Fapi%2Fauth"
            "%2Ftelegram%2Fcallback"
        ) in url

        with pytest.raises(ToolError) as exc_info:
            await service.set_config(bot_token="not-a-token")
        assert exc_info.value.code == "TELEGRAM_LOGIN_TOKEN_INVALID"

        with pytest.raises(ToolError) as exc_info:
            await service.set_config(allowed_ids="42, abc")
        assert exc_info.value.code == "TELEGRAM_LOGIN_IDS_INVALID"

        cleared = await service.set_config(clear_token=True)
        assert cleared["configured"] is False
        assert cleared["active"] is False
        assert await store.get_web_secret(LOGIN_TOKEN_SETTING) is None
    finally:
        await store.close()


async def test_telegram_login_verifies_hash_and_rejects_bad_input(
    tmp_path: Any,
) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    await store.init()
    try:
        service = _service(store, settings)
        await service.set_config(bot_token=BOT_TOKEN, allowed_ids="42")

        user = await service.verify(_signed_query())
        assert user["id"] == 42
        assert user["username"] == "ada"
        assert user["first_name"] == "Ada"
        assert user["last_name"] == "Lovelace"

        with pytest.raises(ToolError) as exc_info:
            await service.verify(_signed_query(token="999999:other-token"))
        assert exc_info.value.code == "TELEGRAM_LOGIN_INVALID"

        with pytest.raises(ToolError) as exc_info:
            await service.verify(
                _signed_query(auth_date=int(time.time()) - 86400 - 60)
            )
        assert exc_info.value.code == "TELEGRAM_LOGIN_EXPIRED"

        with pytest.raises(ToolError) as exc_info:
            await service.verify(_signed_query(id="0"))
        assert exc_info.value.code == "TELEGRAM_LOGIN_INVALID"

        with pytest.raises(ToolError) as exc_info:
            await service.verify({})
        assert exc_info.value.code == "TELEGRAM_LOGIN_INVALID"

        with pytest.raises(ToolError) as exc_info:
            await service.verify(_signed_query(id="43"))
        assert exc_info.value.code == "TELEGRAM_LOGIN_FORBIDDEN"
    finally:
        await store.close()


async def test_telegram_webapp_verifies_init_data(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    await store.init()
    try:
        service = _service(store, settings)
        await service.set_config(bot_token=BOT_TOKEN, allowed_ids="42")

        user = await service.verify_webapp(_signed_init_data())
        assert user["id"] == 42
        assert user["username"] == "ada"
        assert user["first_name"] == "Ada"
        assert user["last_name"] == "Lovelace"

        with pytest.raises(ToolError) as exc_info:
            await service.verify_webapp(
                _signed_init_data(token="999999:other-token")
            )
        assert exc_info.value.code == "TELEGRAM_LOGIN_INVALID"

        with pytest.raises(ToolError) as exc_info:
            await service.verify_webapp(
                _signed_init_data(auth_date=int(time.time()) - 86400 - 60)
            )
        assert exc_info.value.code == "TELEGRAM_LOGIN_EXPIRED"

        with pytest.raises(ToolError) as exc_info:
            await service.verify_webapp(_signed_init_data(user_id=43))
        assert exc_info.value.code == "TELEGRAM_LOGIN_FORBIDDEN"

        with pytest.raises(ToolError) as exc_info:
            await service.verify_webapp("")
        assert exc_info.value.code == "TELEGRAM_LOGIN_INVALID"

        open_user = await service.verify_webapp(
            _signed_init_data(user_id=99), require_allowed=False
        )
        assert open_user["id"] == 99
    finally:
        await store.close()


async def test_telegram_login_legacy_bot_selection_migrates(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    await store.init()
    try:
        service = _service(store, settings)
        bot = await store.save_managed_bot(
            bot_id=BOT_ID,
            username=BOT_USERNAME,
            name="adstg Login",
            token=BOT_TOKEN,
            owner_session="acc1",
        )
        await store.set_web_setting(LOGIN_LEGACY_BOT_SETTING, str(bot["id"]))
        await service.set_config(allowed_ids="42")
        config = await service.config()
        assert config["configured"] is True
        assert config["legacy"] is True
        assert config["active"] is True
        assert await service.verify(_signed_query()) is not None

        await store.mark_managed_bot_transferred(
            int(bot["id"]), username="someone_else", user_id=99
        )
        assert (await service.config())["configured"] is False

        await service.set_config(bot_token=BOT_TOKEN)
        assert await store.get_web_setting(LOGIN_LEGACY_BOT_SETTING) is None
    finally:
        await store.close()


def test_telegram_login_origin_prefers_public_url(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    assert TelegramLoginService.origin(_request(settings)) == (
        "https://adstg.example.com"
    )
    settings.channel_tool_public_url = "not-a-url"
    assert TelegramLoginService.origin(_request(settings)) == (
        "http://127.0.0.1:8090"
    )


class _LoginManager:
    def __init__(self, store: ChannelStore) -> None:
        self.store = store

    async def initialize(self) -> None:
        return None

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None


def _configured_web_app(
    settings: Settings,
    store: ChannelStore,
    *,
    password_login_always: bool = False,
) -> Any:
    from app.channel_tool.web import create_app

    settings.channel_tool_password_login_always = password_login_always
    service = _service(store, settings)
    asyncio.run(service.set_config(bot_token=BOT_TOKEN, allowed_ids="42"))
    app = create_app(
        settings,
        manager=_LoginManager(store),
        access_password="test-password",
        enable_automation=False,
    )
    app.state.telegram_login = service
    return app


def test_telegram_login_web_callback_and_password_switch(tmp_path: Any) -> None:
    from fastapi.testclient import TestClient

    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    asyncio.run(store.init())
    try:
        app = _configured_web_app(settings, store)
        with TestClient(app, base_url="https://testserver") as client:
            status = client.get("/api/auth/status").json()["data"]
            login_config = status["telegram_login"]
            assert login_config["active"] is True
            assert "allowed_ids" not in login_config
            assert status["password_login"] is False

            disabled = client.post(
                "/api/auth/login", json={"password": "test-password"}
            )
            assert disabled.status_code == 403
            assert disabled.json()["error"]["code"] == "PASSWORD_LOGIN_DISABLED"

            root = client.get("/", follow_redirects=False)
            assert root.status_code == 200
            assert "TG流量引擎" in root.text
            admin = client.get("/tgadmin", follow_redirects=False)
            assert admin.status_code == 303
            assert admin.headers["location"] == "/tgadmin/login"
            login_page = client.get("/tgadmin/login")
            assert login_page.status_code == 200
            assert "使用 Telegram 登录" in login_page.text
            passwd_page = client.get(
                "/tgadmin/passwd_login", follow_redirects=False
            )
            assert passwd_page.status_code == 303
            assert passwd_page.headers["location"] == "/tgadmin/login"

            page = client.get("/api/auth/telegram/callback")
            assert page.status_code == 200
            assert "telegram-callback.js" in page.text

            bad = client.post(
                "/api/auth/telegram/complete",
                json={"data": _signed_query(token="111111:wrong")},
            )
            assert bad.status_code == 400
            assert bad.json()["error"]["code"] == "TELEGRAM_LOGIN_INVALID"
            assert client.get("/api/auth/status").json()["data"][
                "authenticated"
            ] is False

            # Telegram currently sends id/auth_date as JSON numbers.
            payload = _signed_query()
            numeric = {
                key: int(value) if key in {"id", "auth_date"} else value
                for key, value in payload.items()
            }
            start = client.get("/api/auth/telegram/start", follow_redirects=False)
            callback = parse_qs(urlsplit(start.headers["location"]).query)["return_to"][0]
            state = parse_qs(urlsplit(callback).query)["state"][0]
            good = client.post(
                "/api/auth/telegram/complete",
                params={"state": state},
                json={"data": numeric},
            )
            assert good.status_code == 200
            assert good.json()["data"]["id"] == 42
            replay = client.post(
                "/api/auth/telegram/complete", params={"state": state}, json={"data": numeric},
            )
            assert replay.status_code == 400
            assert client.get("/api/auth/status").json()["data"][
                "authenticated"
            ] is True
            assert client.get("/").status_code == 200
    finally:
        asyncio.run(store.close())


def test_password_login_can_be_kept_as_escape_hatch(tmp_path: Any) -> None:
    from fastapi.testclient import TestClient

    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    asyncio.run(store.init())
    try:
        app = _configured_web_app(settings, store, password_login_always=True)
        with TestClient(app, base_url="https://testserver") as client:
            status = client.get("/api/auth/status").json()["data"]
            assert status["telegram_login"]["active"] is True
            assert status["password_login"] is True
            page = client.get("/passwd_login")
            assert page.status_code == 200
            assert "访问密码" in page.text
            response = client.post(
                "/api/auth/login", json={"password": "test-password"}
            )
            assert response.status_code == 200
    finally:
        asyncio.run(store.close())
