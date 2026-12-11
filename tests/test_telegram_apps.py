from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from app.channel_tool.secrets import SecretBox
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.channel_tool.telegram_app_browser import (
    BrowserTelegramAppService,
    _has_app_card,
    _map_page_error,
)
from app.channel_tool.telegram_apps import (
    TelegramAppService,
    parse_api_credentials,
    parse_form_hash,
)
from app.channel_tool.web import create_app
from app.config import Settings

APPS_EMPTY = """
<html><body>
<form id="app_create_form">
  <input type="hidden" name="hash" value="csrf-token">
</form>
</body></html>
"""
APPS_OLD_LAYOUT = """
<html><body>
<span class="form-control input-xlarge uneditable-input">987654</span>
<span class="form-control input-xlarge uneditable-input">
  fedcba9876543210fedcba9876543210
</span>
</body></html>
"""
APPS_NEW_LAYOUT = """
<html><body>
<div><label for="app_id">api_id</label>
  <div><span><strong>987654</strong></span></div></div>
<div><label for="app_hash">api_hash</label>
  <div><span>fedcba9876543210fedcba9876543210</span></div></div>
</body></html>
"""


def _settings(tmp_path: Any) -> Settings:
    return Settings(
        _env_file=None,
        channel_tool_password="test-password",
        channel_tool_session_dir=str(tmp_path / "sessions"),
        channel_tool_db_path=str(tmp_path / "channel_tool.db"),
        channel_tool_auth_ttl_hours=1,
        channel_tool_auto_connect=False,
        admin_enable_scheduler=False,
    )


class MockMyTelegram:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.has_app = False
        self.create_requests = 0
        self.invalid_codes: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/auth":
            return httpx.Response(200, text='<form id="my_send_form"></form>')
        if path == "/auth/send_password":
            body = parse_qs(request.content.decode())
            assert body["phone"] == ["+8613800138000"]
            return httpx.Response(200, json={"random_hash": "random-hash"})
        if path == "/auth/login":
            body = parse_qs(request.content.decode())
            assert body["random_hash"] == ["random-hash"]
            if body["password"][0] in self.invalid_codes:
                return httpx.Response(200, text="Invalid confirmation code!")
            return httpx.Response(
                200,
                json=True,
                headers={"set-cookie": "stel_token=token; Path=/; Secure; HttpOnly"},
            )
        if path == "/apps":
            return httpx.Response(
                200, text=APPS_NEW_LAYOUT if self.has_app else APPS_EMPTY
            )
        if path == "/apps/new":
            return httpx.Response(200, text=APPS_EMPTY)
        if path == "/apps/create":
            self.create_requests += 1
            self.has_app = True
            return httpx.Response(200, text="true")
        return httpx.Response(404)


def _service(
    tmp_path: Any, store: ChannelStore, mock: MockMyTelegram
) -> TelegramAppService:
    return TelegramAppService(
        _settings(tmp_path),
        store,
        transport=httpx.MockTransport(mock),
        settle_delay=0,
    )


def test_browser_error_mapping_and_page_detection() -> None:
    limited = _map_page_error(
        "Too many attempts. Please try again later.", context="create"
    )
    assert limited.code == "TELEGRAM_APP_CREATE_LIMITED"
    assert limited.status == 429
    assert "8–24" in limited.message

    flood = _map_page_error("Too many attempts.", context="login")
    assert flood.code == "TELEGRAM_APP_FLOOD"

    invalid = _map_page_error("Invalid confirmation code!", context="login")
    assert invalid.code == "TELEGRAM_APP_CODE_INVALID"

    assert _has_app_card('<label for="app_id">api_id</label>')
    assert _has_app_card('<div data-value="x" id="app_hash">')
    assert not _has_app_card('<form id="app_create_form"></form>')


def test_browser_proxy_settings() -> None:
    class _ProxySettings:
        telegram_app_proxy = ""
        telegram_proxy = "http://user:pass@127.0.0.1:7897"

    service = BrowserTelegramAppService(_ProxySettings(), None)
    assert service._proxy_settings() == {
        "server": "http://127.0.0.1:7897",
        "username": "user",
        "password": "pass",
    }


async def test_store_saves_and_encrypts_api_app(tmp_path: Any) -> None:
    path = tmp_path / "apps.db"
    store = ChannelStore(str(path), cipher=SecretBox("k" * 32))
    await store.init()
    try:
        await store.upsert_telegram_api_app(
            phone_number="+8613800138000",
            api_id=123456,
            api_hash="a" * 32,
            app_title="adstg 1234",
            app_shortname="adstg 1234",
            app_platform="desktop",
        )
        saved = await store.get_telegram_api_app("+8613800138000")
        assert saved is not None
        assert saved["api_id"] == 123456
        assert saved["api_hash"] == "a" * 32
        assert saved["app_title"] == "adstg 1234"
        assert await store.get_telegram_api_app("+8613900139000") is None

        conn = sqlite3.connect(path)
        try:
            raw = conn.execute(
                "SELECT phone_number, api_hash FROM telegram_api_apps"
            ).fetchone()
        finally:
            conn.close()
        assert raw is not None
        assert raw[0].startswith("enc:v1:")
        assert raw[1].startswith("enc:v1:")
    finally:
        await store.close()


def test_parse_api_credentials_layouts() -> None:
    assert parse_api_credentials(APPS_OLD_LAYOUT) == (
        987654,
        "fedcba9876543210fedcba9876543210",
    )
    assert parse_api_credentials(APPS_NEW_LAYOUT) == (
        987654,
        "fedcba9876543210fedcba9876543210",
    )
    assert parse_api_credentials(APPS_EMPTY) is None
    jsonish = '{"api_id": 123456, "api_hash": "0123456789abcdef0123456789abcdef"}'
    assert parse_api_credentials(jsonish) == (
        123456,
        "0123456789abcdef0123456789abcdef",
    )
    masked_hash_page = """
    <input type="hidden" name="hash" value="deadbeefdeadbeefdeadbeefdeadbeef">
    <label for="app_id">api_id</label><strong>123456</strong>
    <label for="app_hash">api_hash</label><span>••••••••</span>
    """
    assert parse_api_credentials(masked_hash_page) is None
    spoiler_hash_page = """
    <label for="app_id">api_id</label><strong>123456</strong>
    <label for="app_hash">api_hash</label>
    <div class="spoiler" data-value="0123456789abcdef0123456789abcdef">
      <span class="vv">••••</span>
    </div>
    """
    assert parse_api_credentials(spoiler_hash_page) == (
        123456,
        "0123456789abcdef0123456789abcdef",
    )
    assert parse_form_hash(APPS_EMPTY) == "csrf-token"
    assert parse_form_hash(
        '<input value="reversed" name="hash" type="hidden">'
    ) == "reversed"


async def test_service_registers_and_reuses_credentials(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "apps.db"))
    await store.init()
    mock = MockMyTelegram()
    service = _service(tmp_path, store, mock)
    try:
        started = await service.start("+86 138 0013 8000")
        assert started["status"] == "code_sent"
        assert started["phone_masked"] == "+86****8000"

        result = await service.verify(started["attempt_id"], "12345")
        assert result["status"] == "registered"
        assert result["api_id"] == 987654
        assert result["api_hash"] == "fedcba9876543210fedcba9876543210"
        assert result["saved"] is True
        assert result["reused"] is False
        assert "app_title" not in result
        assert mock.create_requests == 1

        saved = await store.get_telegram_api_app("+8613800138000")
        assert saved is not None
        assert saved["api_id"] == 987654
        assert saved["app_title"].startswith("adstg ")
        assert saved["app_shortname"].startswith("adstg")
        assert saved["app_platform"] == "desktop"

        calls_before = len(mock.calls)
        again = await service.start("+8613800138000")
        assert again["status"] == "existing"
        assert again["api_id"] == 987654
        assert again["api_hash"] == "fedcba9876543210fedcba9876543210"
        assert len(mock.calls) == calls_before
    finally:
        await service.close()
        await store.close()


async def test_service_reuses_account_credentials(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "apps.db"))
    await store.init()
    await store.upsert_login_account(
        "acc1",
        phone_number="+8613800138000",
        api_id=555555,
        api_hash="b" * 32,
    )
    mock = MockMyTelegram()
    service = _service(tmp_path, store, mock)
    try:
        result = await service.start("+8613800138000")
        assert result["status"] == "existing"
        assert result["api_id"] == 555555
        assert result["api_hash"] == "b" * 32
        assert mock.calls == []
    finally:
        await service.close()
        await store.close()


async def test_service_keeps_attempt_after_invalid_code(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "apps.db"))
    await store.init()
    mock = MockMyTelegram()
    service = _service(tmp_path, store, mock)
    try:
        started = await service.start("+8613800138000")
        mock.invalid_codes.add("00000")
        with pytest.raises(ToolError) as error:
            await service.verify(started["attempt_id"], "00000")
        assert error.value.code == "TELEGRAM_APP_CODE_INVALID"

        result = await service.verify(started["attempt_id"], "12345")
        assert result["api_id"] == 987654
    finally:
        await service.close()
        await store.close()


async def test_service_reuses_existing_telegram_app(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "apps.db"))
    await store.init()
    mock = MockMyTelegram()
    mock.has_app = True
    service = _service(tmp_path, store, mock)
    try:
        started = await service.start("+8613800138000")
        result = await service.verify(started["attempt_id"], "12345")
        assert result["reused"] is True
        assert result["api_id"] == 987654
        assert mock.create_requests == 0
    finally:
        await service.close()
        await store.close()


class _Manager:
    def __init__(self, store: ChannelStore) -> None:
        self.store = store

    async def initialize(self) -> None:
        await self.store.init()

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        await self.store.close()


def test_web_telegram_app_endpoints(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "channel_tool.db"))
    mock = MockMyTelegram()
    service = TelegramAppService(
        _settings(tmp_path),
        store,
        transport=httpx.MockTransport(mock),
        settle_delay=0,
    )
    app = create_app(
        _settings(tmp_path),
        manager=_Manager(store),
        access_password="test-password",
        enable_automation=False,
        telegram_apps=service,
    )
    with TestClient(app) as client:
        assert client.post(
            "/api/telegram-apps/start", json={"phone": "+8613800138000"}
        ).status_code == 401
        assert client.post(
            "/api/auth/login", json={"password": "test-password"}
        ).status_code == 200

        started = client.post(
            "/api/telegram-apps/start", json={"phone": "+8613800138000"}
        )
        assert started.status_code == 200
        payload = started.json()["data"]
        assert payload["status"] == "code_sent"
        status = client.get(
            "/api/telegram-apps/status",
            params={"attempt_id": payload["attempt_id"]},
        )
        assert status.status_code == 200
        assert status.json()["data"]["phase"] == "code_sent"

        verified = client.post(
            "/api/telegram-apps/verify",
            json={"attempt_id": payload["attempt_id"], "code": "12345"},
        )
        assert verified.status_code == 200
        credentials = verified.json()["data"]
        assert credentials["api_id"] == 987654
        assert credentials["api_hash"] == "fedcba9876543210fedcba9876543210"
        status = client.get(
            "/api/telegram-apps/status",
            params={"attempt_id": payload["attempt_id"]},
        )
        assert status.status_code == 200
        assert status.json()["data"]["phase"] == "expired"

        again = client.post(
            "/api/telegram-apps/start", json={"phone": "+8613800138000"}
        )
        assert again.status_code == 200
        assert again.json()["data"]["status"] == "existing"
