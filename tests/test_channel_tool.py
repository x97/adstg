from __future__ import annotations

import sqlite3
import stat
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from telethon import functions
from telethon.crypto import AuthKey
from telethon.errors import PasswordHashInvalidError, UserNotParticipantError
from telethon.sessions import MemorySession
from telethon.tl.types import (
    Channel,
    ChannelParticipant,
    ChannelParticipantLeft,
    ChatPhotoEmpty,
    InputCheckPasswordEmpty,
    InputPeerChannel,
    InputPeerUser,
    MessageMediaPhoto,
    PeerUser,
    Photo,
    PhotoSize,
    User,
)

from app.channel_tool import service as service_module
from app.channel_tool.__main__ import is_loopback_host, validate_production
from app.channel_tool.accounts import AccountManager
from app.channel_tool.proxy import parse_proxy_url
from app.channel_tool.service import (
    MAX_PHOTO_BYTES,
    AccountInfo,
    ChannelToolService,
    ToolError,
    _validate_photo,
    build_about_request,
    build_creator_request,
    full_admin_rights,
    mask_phone,
    normalize_phone,
    translate_exception,
    validate_session_name,
)
from app.channel_tool.store import ChannelStore, DuplicateAccountError
from app.channel_tool.web import create_app
from app.config import Settings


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


def _account(
    tg_id: int,
    username: str | None = None,
    first_name: str = "Test",
    last_name: str = "User",
) -> dict[str, Any]:
    return {
        "id": tg_id,
        "username": username,
        "first_name": first_name,
        "last_name": last_name,
        "phone_masked": "+86****8000",
    }


def _channel(
    channel_id: int,
    title: str = "Test Channel",
    *,
    creator: bool = True,
    username: str | None = None,
) -> dict[str, Any]:
    return {
        "id": channel_id,
        "title": title,
        "username": username,
        "kind": "channel",
        "is_owner": creator,
    }


# ---- pure helpers -------------------------------------------------------


def test_parse_proxy_url_variants() -> None:
    assert parse_proxy_url("") is None
    assert parse_proxy_url("http://127.0.0.1:7897") == (
        "http",
        "127.0.0.1",
        7897,
        True,
        None,
        None,
    )
    assert parse_proxy_url("socks5://user:p%40ss@proxy.example:1080") == (
        "socks5",
        "proxy.example",
        1080,
        True,
        "user",
        "p@ss",
    )
    assert parse_proxy_url("socks4://proxy.example") == (
        "socks4",
        "proxy.example",
        1080,
        True,
        None,
        None,
    )


def test_parse_proxy_url_rejects_unsupported_scheme() -> None:
    with pytest.raises(ValueError, match="http"):
        parse_proxy_url("ftp://proxy.example:21")


def test_session_name_and_permissions(tmp_path: Any) -> None:
    service = ChannelToolService(_settings(tmp_path))
    assert validate_session_name("abc_1-2") == "abc_1-2"
    with pytest.raises(ToolError):
        validate_session_name("../evil")

    path = service._session_path("default")
    assert path.name == "default.session"
    assert path.parent == (tmp_path / "sessions").resolve()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    path.write_bytes(b"")
    service._chmod_session("default")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_delete_session_files(tmp_path: Any) -> None:
    service = ChannelToolService(_settings(tmp_path))
    path = service._session_path("default")
    path.write_bytes(b"x")
    journal = path.with_name("default.session-journal")
    journal.write_bytes(b"x")
    service._delete_session_files("default")
    assert not path.exists()
    assert not journal.exists()


def test_photo_validation() -> None:
    _validate_photo(b"\x89PNG\r\n\x1a\n123")
    _validate_photo(b"\xff\xd8\xff123")
    with pytest.raises(ToolError):
        _validate_photo(b"not-an-image")
    with pytest.raises(ToolError):
        _validate_photo(b"\xff\xd8\xff" + b"x" * MAX_PHOTO_BYTES)


def test_phone_helpers() -> None:
    assert normalize_phone("+86 138-0013-8000") == "+8613800138000"
    with pytest.raises(ToolError):
        normalize_phone("13800138000")
    assert mask_phone("+8613800138000") == "+86****8000"
    assert mask_phone(None) is None


def test_build_creator_request_prefers_channels(monkeypatch: Any) -> None:
    calls: list[dict[str, Any]] = []

    class FakeRequest:
        def __init__(self, **kwargs: Any) -> None:
            calls.append(kwargs)

    monkeypatch.setattr(
        functions.channels, "EditCreatorRequest", FakeRequest, raising=False
    )
    result = build_creator_request("channel", "user", "password")
    assert isinstance(result, FakeRequest)
    assert calls == [{"channel": "channel", "user_id": "user", "password": "password"}]


def test_build_creator_request_falls_back_to_messages(monkeypatch: Any) -> None:
    monkeypatch.delattr(functions.channels, "EditCreatorRequest", raising=False)
    result = build_creator_request("channel", "user", "password")
    assert type(result).__name__ == "EditChatCreatorRequest"


def test_build_about_request_prefers_channels(monkeypatch: Any) -> None:
    calls: list[dict[str, Any]] = []

    class FakeRequest:
        def __init__(self, **kwargs: Any) -> None:
            calls.append(kwargs)

    monkeypatch.setattr(
        functions.channels, "EditAboutRequest", FakeRequest, raising=False
    )
    result = build_about_request("channel", "about")
    assert isinstance(result, FakeRequest)
    assert calls == [{"channel": "channel", "about": "about"}]


def test_build_about_request_falls_back_to_messages(monkeypatch: Any) -> None:
    monkeypatch.delattr(functions.channels, "EditAboutRequest", raising=False)
    result = build_about_request("channel", "about")
    assert type(result).__name__ == "EditChatAboutRequest"


def test_full_admin_rights() -> None:
    rights = full_admin_rights()
    assert rights.change_info is True
    assert rights.add_admins is True
    assert rights.manage_topics is True


def test_production_settings_validation(tmp_path: Any) -> None:
    production = Settings(
        _env_file=None,
        app_env="production",
        channel_tool_password="a-sufficiently-long-password",
        channel_tool_session_dir=str(tmp_path / "sessions"),
        channel_tool_db_path=str(tmp_path / "channel_tool.db"),
        clone_token_key="a-stable-random-production-key",
        channel_tool_auto_connect=False,
        admin_enable_scheduler=False,
    )
    validate_production(production)

    production.channel_tool_password = SecretStr("")
    with pytest.raises(RuntimeError, match="CHANNEL_TOOL_PASSWORD"):
        validate_production(production)

    production.channel_tool_password = SecretStr(
        "a-sufficiently-long-password"
    )
    production.clone_token_key = SecretStr("change-me-to-a-long-random-string")
    with pytest.raises(RuntimeError, match="TOKEN_ENCRYPTION_KEY"):
        validate_production(production)

    dev = Settings(
        _env_file=None,
        app_env="dev",
        channel_tool_session_dir=str(tmp_path / "sessions"),
        channel_tool_db_path=str(tmp_path / "channel_tool.db"),
        channel_tool_auto_connect=False,
        admin_enable_scheduler=False,
    )
    validate_production(dev)


def test_is_loopback_host() -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("127.1.2.3")
    assert is_loopback_host("::1")
    assert is_loopback_host("localhost")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("example.com")


# ---- store --------------------------------------------------------------


@asynccontextmanager
async def _open_store(tmp_path: Any):
    store = ChannelStore(str(tmp_path / "store.db"))
    await store.init()
    try:
        yield store
    finally:
        await store.close()


async def test_store_accounts_duplicate_and_reactivation(tmp_path: Any) -> None:
    async with _open_store(tmp_path) as store:
        await store.upsert_account("acc1", _account(1, "one"), touch_login=True)
        await store.upsert_account("acc1", _account(1, "one"))
        assert [a["session_name"] for a in await store.list_accounts()] == ["acc1"]

        with pytest.raises(DuplicateAccountError):
            await store.upsert_account("acc2", _account(1, "one"))

        await store.set_account_inactive("acc1")
        await store.upsert_account("acc2", _account(1, "one"), touch_login=True)
        accounts = await store.list_accounts()
        by_name = {item["session_name"]: item for item in accounts}
        assert by_name["acc1"]["is_active"] is False
        assert by_name["acc2"]["is_active"] is True
        assert (await store.get_account_by_tg_user_id(1))["session_name"] == "acc2"


async def test_store_sync_creator_visibility_and_owner(tmp_path: Any) -> None:
    async with _open_store(tmp_path) as store:
        await store.apply_sync(
            [
                {
                    "session_name": "acc1",
                    "account": _account(1, "one"),
                    "channels": [
                        _channel(100, "C100", creator=True),
                        _channel(101, "C101", creator=False),
                    ],
                }
            ]
        )
        channels = {item["id"]: item for item in await store.list_channels()}
        assert channels[100]["creator"]["session_name"] == "acc1"
        assert channels[100]["creator_source"] == "inferred"
        assert channels[100]["owner"]["session_name"] == "acc1"
        assert channels[101]["creator"] is None
        assert channels[101]["owner"] is None

        # A later sync that no longer sees C100 only hides the membership.
        await store.apply_sync(
            [
                {
                    "session_name": "acc1",
                    "account": _account(1, "one"),
                    "channels": [_channel(101, "C101", creator=False)],
                }
            ]
        )
        channels = {item["id"]: item for item in await store.list_channels()}
        assert 100 not in channels
        old = await store.get_channel(100)
        assert old is not None
        assert old["creator"]["session_name"] == "acc1"

        # acc2 becoming creator must not overwrite the historical creator.
        await store.upsert_account("acc2", _account(2, "two"))
        await store.apply_sync(
            [
                {
                    "session_name": "acc2",
                    "account": _account(2, "two"),
                    "channels": [_channel(100, "C100", creator=True)],
                }
            ]
        )
        channel = await store.get_channel(100)
        assert channel["creator"]["session_name"] == "acc1"
        assert channel["owner"]["session_name"] == "acc2"


async def test_store_created_channel_and_transfer(tmp_path: Any) -> None:
    async with _open_store(tmp_path) as store:
        await store.upsert_account("acc1", _account(1, "one"))
        await store.upsert_account("acc2", _account(2, "two"))
        await store.record_created_channel(
            "acc1", _account(1, "one"), _channel(200, "C200")
        )
        channel = await store.get_channel(200)
        assert channel["creator"]["session_name"] == "acc1"
        assert channel["creator_source"] == "tool"
        assert channel["owner"]["session_name"] == "acc1"

        await store.record_transfer(
            200,
            from_session="acc1",
            to_username="two",
            to_user_id=2,
            to_session="acc2",
        )
        channel = await store.get_channel(200)
        assert channel["creator"]["session_name"] == "acc1"
        assert channel["owner"]["session_name"] == "acc2"
        assert channel["transferred_to_username"] == "two"
        assert channel["transferred_to_user_id"] == 2

        await store.set_account_inactive("acc2")
        channel = await store.get_channel(200)
        assert channel["owner"] is None
        assert channel["creator"]["session_name"] == "acc1"


async def test_store_sync_persists_about_and_avatar(tmp_path: Any) -> None:
    async with _open_store(tmp_path) as store:
        await store.apply_sync(
            [
                {
                    "session_name": "acc1",
                    "account": _account(1, "one"),
                    "channels": [
                        {
                            **_channel(100, "C100"),
                            "about": "频道简介",
                            "about_fetched": True,
                            "avatar": b"\xff\xd8\xff\xe0avatar",
                            "avatar_media_type": "image/jpeg",
                            "avatar_fetched": True,
                        }
                    ],
                }
            ]
        )
        channel = await store.get_channel(100)
        assert channel["about"] == "频道简介"
        assert channel["about_updated_at"]
        assert channel["avatar_available"] is True
        photo = await store.get_entity_photo("channel", 100, "avatar")
        assert photo is not None
        assert photo["data"] == b"\xff\xd8\xff\xe0avatar"
        assert photo["media_type"] == "image/jpeg"

        # A failed avatar fetch keeps the old bytes; empty about is persisted.
        await store.apply_sync(
            [
                {
                    "session_name": "acc1",
                    "account": _account(1, "one"),
                    "channels": [
                        {
                            **_channel(100, "C100"),
                            "about": "",
                            "about_fetched": True,
                            "avatar_fetched": False,
                        }
                    ],
                }
            ]
        )
        channel = await store.get_channel(100)
        assert channel["about"] == ""
        assert channel["avatar_available"] is True
        photo = await store.get_entity_photo("channel", 100, "avatar")
        assert photo is not None
        assert photo["data"] == b"\xff\xd8\xff\xe0avatar"

        # A confirmed missing avatar is recorded as unavailable.
        await store.apply_sync(
            [
                {
                    "session_name": "acc1",
                    "account": _account(1, "one"),
                    "channels": [
                        {
                            **_channel(100, "C100"),
                            "avatar": None,
                            "avatar_fetched": True,
                        }
                    ],
                }
            ]
        )
        channel = await store.get_channel(100)
        assert channel["avatar_available"] is False
        photo = await store.get_entity_photo("channel", 100, "avatar")
        assert photo is not None
        assert photo["data"] is None


async def test_store_migrates_legacy_channel_columns(tmp_path: Any) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE channels (
            channel_id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            username TEXT,
            kind TEXT NOT NULL,
            creator_session TEXT,
            creator_source TEXT,
            transferred_to_username TEXT,
            transferred_to_user_id INTEGER,
            transferred_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO channels (
            channel_id, title, username, kind, created_at, updated_at
        ) VALUES (100, 'Legacy', NULL, 'channel', '2026-01-01', '2026-01-01');
        """
    )
    conn.commit()
    conn.close()

    store = ChannelStore(str(db))
    await store.init()
    try:
        columns = {
            row["name"]
            for row in store._conn.execute("PRAGMA table_info(channels)")
        }
        assert {"about", "about_updated_at"} <= columns
        tables = {
            row["name"]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "entity_photos" in tables
        channel = await store.get_channel(100)
        assert channel["title"] == "Legacy"
        assert channel["about"] is None
        assert channel["avatar_available"] is None
    finally:
        await store.close()

    # Re-opening the migrated database must stay idempotent.
    store = ChannelStore(str(db))
    await store.init()
    try:
        assert (await store.get_channel(100))["title"] == "Legacy"
    finally:
        await store.close()


async def test_store_created_channel_persists_about_and_absent_avatar(
    tmp_path: Any,
) -> None:
    async with _open_store(tmp_path) as store:
        await store.record_created_channel(
            "acc1",
            _account(1, "one"),
            _channel(200, "C200"),
            about="新频道简介",
            avatar_absent=True,
        )
        channel = await store.get_channel(200)
        assert channel["about"] == "新频道简介"
        assert channel["about_updated_at"]
        assert channel["avatar_available"] is False
        photo = await store.get_entity_photo("channel", 200, "avatar")
        assert photo is not None
        assert photo["data"] is None


async def test_store_update_channel_meta_persists_about_and_avatar(
    tmp_path: Any,
) -> None:
    async with _open_store(tmp_path) as store:
        await store.record_created_channel(
            "acc1", _account(1, "one"), _channel(200, "C200")
        )
        await store.update_channel_meta(
            200,
            title="新标题",
            about="改后简介",
            avatar=b"\x89PNG\r\n\x1a\navatar",
            avatar_media_type="image/png",
        )
        channel = await store.get_channel(200)
        assert channel["title"] == "新标题"
        assert channel["about"] == "改后简介"
        assert channel["avatar_available"] is True
        photo = await store.get_entity_photo("channel", 200, "avatar")
        assert photo is not None
        assert photo["data"] == b"\x89PNG\r\n\x1a\navatar"
        assert photo["media_type"] == "image/png"


async def test_store_file_permissions(tmp_path: Any) -> None:
    async with _open_store(tmp_path) as store:
        await store.upsert_account("acc1", _account(1, "one"))
        db = tmp_path / "store.db"
        assert stat.S_IMODE(db.stat().st_mode) == 0o600


# ---- login state machine ------------------------------------------------


class FakePasswordNeeded(Exception):
    pass


class FakeLoginClient:
    def __init__(self) -> None:
        self.connected = False
        self.authorized = False
        self.connect_calls = 0
        self.calls: list[tuple[Any, ...]] = []
        self.session = MemorySession()
        self.session.set_dc(2, "149.154.167.51", 443)
        self.session.auth_key = AuthKey(b"\x01" * 256)

    async def connect(self) -> None:
        self.connected = True
        self.connect_calls += 1

    async def disconnect(self) -> None:
        self.connected = False

    def is_connected(self) -> bool:
        return self.connected

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def send_code_request(self, phone: str) -> Any:
        self.calls.append(("send_code", phone))
        return SimpleNamespace(phone_code_hash="hash-1")

    async def sign_in(
        self,
        phone: str | None = None,
        code: str | None = None,
        *,
        password: str | None = None,
        phone_code_hash: str | None = None,
    ) -> Any:
        if password is not None:
            self.calls.append(("password", password))
            self.authorized = True
            return SimpleNamespace()
        self.calls.append(("code", phone, code, phone_code_hash))
        raise FakePasswordNeeded()

    async def get_me(self) -> Any:
        return SimpleNamespace(
            id=42,
            first_name="Test",
            last_name="User",
            username="tester",
            phone="+8613800138000",
        )

    async def __call__(self, request: Any) -> Any:
        self.calls.append(("request", type(request).__name__))
        if type(request).__name__ == "GetPasswordRequest":
            return SimpleNamespace(has_password=False)
        return SimpleNamespace()

    async def log_out(self) -> None:
        self.authorized = False


async def test_login_state_machine(tmp_path: Any, monkeypatch: Any) -> None:
    client = FakeLoginClient()
    monkeypatch.setattr(
        ChannelToolService, "_build_client", lambda self, session, **kwargs: client
    )
    monkeypatch.setattr(
        service_module, "SessionPasswordNeededError", FakePasswordNeeded
    )
    service = ChannelToolService(_settings(tmp_path))

    status = await service.send_code("+8613800138000", "default")
    assert status["telegram"]["status"] == "awaiting_code"
    status = await service.verify_code("12345")
    assert status["telegram"]["status"] == "awaiting_password"
    status = await service.verify_password("secret")
    assert status["telegram"]["status"] == "authorized"
    assert status["telegram"]["account"]["id"] == 42
    assert status["telegram"]["has_2fa"] is False

    # Reconnecting an already-authorized service is idempotent.
    connect_calls = client.connect_calls
    await service.connect_saved("default")
    assert client.connect_calls == connect_calls

    status = await service.disconnect()
    assert status["telegram"]["status"] == "disconnected"


async def test_connect_expired_removes_legacy_session_file(
    tmp_path: Any, monkeypatch: Any
) -> None:
    client = FakeLoginClient()
    monkeypatch.setattr(
        ChannelToolService, "_build_client", lambda self, session, **kwargs: client
    )
    service = ChannelToolService(_settings(tmp_path))
    path = service._session_path("acc1")
    path.write_bytes(b"x")

    with pytest.raises(ToolError) as error:
        await service.connect_saved("acc1")
    assert error.value.code == "SESSION_EXPIRED"
    assert not path.exists()


async def test_login_persists_session_only_after_success(
    tmp_path: Any, monkeypatch: Any
) -> None:
    store = ChannelStore(str(tmp_path / "tool.db"))
    await store.init()
    try:
        client = FakeLoginClient()
        monkeypatch.setattr(
            ChannelToolService, "_build_client", lambda self, session, **kwargs: client
        )
        monkeypatch.setattr(
            service_module, "SessionPasswordNeededError", FakePasswordNeeded
        )
        service = ChannelToolService(_settings(tmp_path), store)

        await service.send_code("+8613800138000", "default")
        assert await store.get_session_string("default") is None
        assert not list((tmp_path / "sessions").glob("*.session*"))

        await service.verify_code("12345")
        assert await store.get_session_string("default") is None

        await service.verify_password("secret")
        saved = await store.get_session_string("default")
        assert saved
        assert saved.startswith("1")
        assert not list((tmp_path / "sessions").glob("*.session*"))

        await service.disconnect(delete_session=True)
        assert await store.get_session_string("default") is None
    finally:
        await store.close()


async def test_login_state_guards(tmp_path: Any) -> None:
    service = ChannelToolService(_settings(tmp_path))
    with pytest.raises(ToolError):
        await service.verify_code("12345")
    with pytest.raises(ToolError):
        await service.verify_password("secret")


# ---- transfer -----------------------------------------------------------


class FakeTransferClient:
    def __init__(
        self,
        *,
        member: bool = True,
        banned: bool = False,
        has_2fa: bool = False,
        creator: bool = True,
        transfer_error: Exception | None = None,
    ) -> None:
        self.member = member
        self.banned = banned
        self.has_2fa = has_2fa
        self.creator = creator
        self.transfer_error = transfer_error
        self.requests: list[Any] = []

    def is_connected(self) -> bool:
        return True

    async def get_entity(self, ref: str) -> Any:
        if ref == "@channel":
            return Channel(
                id=100,
                title="Test Channel",
                photo=ChatPhotoEmpty(),
                date=datetime.now(UTC),
                creator=self.creator,
                broadcast=True,
                access_hash=111,
                username="channel",
            )
        if ref == "@target":
            return User(
                id=200,
                access_hash=222,
                first_name="Target",
                last_name="User",
                username="target",
                bot=False,
            )
        raise ValueError(ref)

    async def get_input_entity(self, entity: Any) -> Any:
        if isinstance(entity, Channel):
            return InputPeerChannel(entity.id, entity.access_hash or 0)
        if isinstance(entity, User):
            return InputPeerUser(entity.id, entity.access_hash or 0)
        raise TypeError(type(entity))

    async def get_permissions(self, entity: Any, user: Any) -> Any:
        return SimpleNamespace(is_creator=self.creator)

    async def __call__(self, request: Any) -> Any:
        self.requests.append(request)
        name = type(request).__name__
        if name == "GetPasswordRequest":
            return SimpleNamespace(
                has_password=self.has_2fa,
                srp_id=1,
                srp_B=b"",
                current_algo=None,
            )
        if name == "GetParticipantRequest":
            if not self.member:
                raise UserNotParticipantError(request=None)
            if self.banned:
                return SimpleNamespace(
                    participant=ChannelParticipantLeft(peer=PeerUser(200))
                )
            return SimpleNamespace(
                participant=ChannelParticipant(
                    user_id=200, date=datetime.now(UTC)
                )
            )
        if name in {"EditChatCreatorRequest", "EditCreatorRequest"}:
            if self.transfer_error is not None:
                raise self.transfer_error
        return SimpleNamespace()


def _authorized_service(
    tmp_path: Any, client: FakeTransferClient
) -> ChannelToolService:
    service = ChannelToolService(_settings(tmp_path))
    service._client = client  # type: ignore[assignment]
    service._me = AccountInfo(
        id=1,
        first_name="Me",
        last_name="",
        username="me",
        phone_masked=None,
    )
    service._me_entity = User(id=1, access_hash=999, first_name="Me", bot=False)
    service._step = "authorized"
    return service


def _request_names(client: FakeTransferClient) -> list[str]:
    return [type(request).__name__ for request in client.requests]


async def test_transfer_requires_member_and_never_invites(tmp_path: Any) -> None:
    client = FakeTransferClient(member=False)
    service = _authorized_service(tmp_path, client)

    with pytest.raises(ToolError) as error:
        await service.transfer_channel("@channel", "@target")
    assert error.value.code == "TARGET_NOT_IN_CHANNEL"
    names = _request_names(client)
    assert "InviteToChannelRequest" not in names
    assert "EditAdminRequest" not in names
    assert not any(
        name in {"EditChatCreatorRequest", "EditCreatorRequest"} for name in names
    )


async def test_transfer_rejects_banned_target(tmp_path: Any) -> None:
    client = FakeTransferClient(banned=True)
    service = _authorized_service(tmp_path, client)
    with pytest.raises(ToolError) as error:
        await service.transfer_channel("@channel", "@target")
    assert error.value.code == "TARGET_NOT_IN_CHANNEL"


async def test_transfer_without_2fa_uses_empty_password(tmp_path: Any) -> None:
    client = FakeTransferClient(has_2fa=False)
    service = _authorized_service(tmp_path, client)

    result = await service.transfer_channel("@channel", "@target")

    assert result["transferred"] is True
    assert result["channel"]["is_owner"] is False
    names = _request_names(client)
    assert "EditAdminRequest" in names
    creator = next(
        request
        for request in client.requests
        if type(request).__name__ in {"EditChatCreatorRequest", "EditCreatorRequest"}
    )
    assert isinstance(creator.password, InputCheckPasswordEmpty)


async def test_transfer_with_2fa_uses_computed_check(
    tmp_path: Any, monkeypatch: Any
) -> None:
    client = FakeTransferClient(has_2fa=True)
    service = _authorized_service(tmp_path, client)
    monkeypatch.setattr(
        service_module, "compute_check", lambda password_info, password: "check"
    )

    await service.transfer_channel("@channel", "@target", "secret")

    creator = next(
        request
        for request in client.requests
        if type(request).__name__ in {"EditChatCreatorRequest", "EditCreatorRequest"}
    )
    assert creator.password == "check"


async def test_transfer_missing_2fa_does_not_promote(tmp_path: Any) -> None:
    client = FakeTransferClient(has_2fa=True)
    service = _authorized_service(tmp_path, client)
    with pytest.raises(ToolError) as error:
        await service.transfer_channel("@channel", "@target")
    assert error.value.code == "TWOFA_REQUIRED"
    assert "EditAdminRequest" not in _request_names(client)


async def test_transfer_non_owner_rejected(tmp_path: Any) -> None:
    client = FakeTransferClient(creator=False)
    service = _authorized_service(tmp_path, client)
    with pytest.raises(ToolError) as error:
        await service.transfer_channel("@channel", "@target")
    assert error.value.code == "NOT_OWNER"
    assert "EditAdminRequest" not in _request_names(client)


async def test_transfer_promoted_but_failed(
    tmp_path: Any, monkeypatch: Any
) -> None:
    client = FakeTransferClient(
        has_2fa=True,
        transfer_error=PasswordHashInvalidError(request=None),
    )
    service = _authorized_service(tmp_path, client)
    monkeypatch.setattr(
        service_module, "compute_check", lambda password_info, password: "check"
    )
    with pytest.raises(ToolError) as error:
        await service.transfer_channel("@channel", "@target", "wrong")
    assert error.value.code == "TRANSFER_PROMOTED_BUT_FAILED"
    assert error.value.details == {
        "promoted": True,
        "underlying_code": "PASSWORD_INVALID",
    }
    assert "EditAdminRequest" in _request_names(client)


# ---- account manager ----------------------------------------------------


class FakeAccountService:
    def __init__(
        self,
        name: str,
        account: dict[str, Any],
        channels: list[dict[str, Any]] | None = None,
        *,
        status: str = "authorized",
        list_error: Exception | None = None,
        posts_error: Exception | None = None,
    ) -> None:
        self.name = name
        self.account = account
        self.channels = channels or []
        self.status_value = status
        self.list_error = list_error
        self.posts_error = posts_error
        self.list_calls = 0
        self.posts_calls: list[tuple[str, int]] = []
        self.transfer_calls: list[tuple[str, str, str | None]] = []
        self.create_calls: list[tuple[str, str, str]] = []

    def status(self) -> dict[str, Any]:
        authorized = self.status_value == "authorized"
        return {
            "config_ready": True,
            "saved_sessions": [],
            "telegram": {
                "status": self.status_value,
                "session_name": self.name,
                "account": self.account if authorized else None,
                "has_2fa": False,
                "phone_masked": self.account.get("phone_masked"),
            },
        }

    async def connect_saved(self, session_name: str) -> dict[str, Any]:
        self.status_value = "authorized"
        return self.status()

    async def disconnect(self, delete_session: bool = False) -> dict[str, Any]:
        self.status_value = "disconnected"
        return self.status()

    async def list_channels(self, force: bool = False) -> list[dict[str, Any]]:
        self.list_calls += 1
        if self.list_error is not None:
            raise self.list_error
        return self.channels

    async def list_recent_posts(
        self, channel_ref: str, *, limit: int = 10
    ) -> list[dict[str, Any]]:
        self.posts_calls.append((channel_ref, limit))
        if self.posts_error is not None:
            raise self.posts_error
        return [
            {
                "id": 1,
                "message_ids": [1],
                "date": 1767312000,
                "views": 5,
                "forwards": 0,
                "edited": False,
                "album": False,
                "text_html": "hello",
                "url": "https://t.me/channel/1",
                "media": [],
            }
        ]

    async def post_thumbnail(self, channel_ref: str, message_id: int) -> bytes:
        return b"\xff\xd8\xff\xe0thumb"

    async def create_channel(
        self, title: str, about: str, kind: str
    ) -> dict[str, Any]:
        self.create_calls.append((title, about, kind))
        return {
            "id": 300,
            "title": title,
            "username": None,
            "kind": kind,
            "is_owner": True,
            "message": "创建成功",
        }

    async def edit_channel(self, channel_ref: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "channel": {"id": int(channel_ref)},
            "changed": ["title"],
            "message": "修改成功",
        }

    async def transfer_channel(
        self, channel_ref: str, target: str, password: str | None = None
    ) -> dict[str, Any]:
        self.transfer_calls.append((channel_ref, target, password))
        return {
            "channel": {"id": int(channel_ref), "is_owner": False},
            "target": {
                "id": 200,
                "first_name": "Target",
                "last_name": "",
                "username": "target",
            },
            "transferred": True,
            "message": "转让成功",
        }

    async def send_code(self, phone: str, session_name: str) -> dict[str, Any]:
        self.status_value = "awaiting_code"
        return self.status()

    async def verify_code(self, code: str) -> dict[str, Any]:
        self.status_value = "authorized"
        return self.status()

    async def verify_password(self, password: str) -> dict[str, Any]:
        self.status_value = "authorized"
        return self.status()


@asynccontextmanager
async def _open_manager(tmp_path: Any):
    manager = AccountManager(_settings(tmp_path))
    await manager.initialize()
    try:
        yield manager
    finally:
        await manager.shutdown()


async def test_manager_sync_aggregates_and_dedupes(tmp_path: Any) -> None:
    async with _open_manager(tmp_path) as manager:
        acc1 = FakeAccountService(
            "acc1",
            _account(1, "one"),
            [
                _channel(100, "C100", creator=True),
                _channel(101, "C101", creator=False),
            ],
        )
        acc2 = FakeAccountService(
            "acc2",
            _account(2, "two"),
            [_channel(100, "C100", creator=False)],
        )
        manager._services["acc1"] = acc1
        manager._services["acc2"] = acc2
        await manager._store.upsert_account("acc1", _account(1, "one"))
        await manager._store.upsert_account("acc2", _account(2, "two"))

        result = await manager.sync_all()
        assert result["errors"] == {}
        channels = {item["id"]: item for item in await manager.list_channels()}
        assert set(channels) == {100, 101}
        assert channels[100]["creator"]["session_name"] == "acc1"
        assert channels[100]["creator_source"] == "inferred"
        assert channels[100]["owner"]["session_name"] == "acc1"
        assert {member["session_name"] for member in channels[100]["accounts"]} == {
            "acc1",
            "acc2",
        }

        # Listing channels must be DB-only and must not call Telegram.
        acc1.list_error = ToolError("NETWORK", "offline")
        acc2.list_error = ToolError("NETWORK", "offline")
        assert len(await manager.list_channels()) == 2
        assert acc1.list_calls == 1


class FakeChannelReadService:
    def __init__(self) -> None:
        self.about_calls = 0
        self.photo_calls = 0
        self.snapshot_calls = 0

    async def channel_about(self, channel_ref: str) -> str:
        self.about_calls += 1
        return "频道简介"

    async def channel_photo(self, channel_ref: str) -> bytes:
        self.photo_calls += 1
        return b"\xff\xd8\xff\xe0photo"

    async def channel_snapshot(self, channel_ref: str) -> dict[str, Any]:
        self.snapshot_calls += 1
        return {
            "id": 100,
            "title": "New Title",
            "username": "new_name",
            "kind": "channel",
            "is_owner": True,
            "about": "新简介",
            "about_fetched": True,
            "avatar": b"\x89PNG\r\n\x1a\navatar",
            "avatar_media_type": "image/png",
            "avatar_fetched": True,
            "warnings": [],
        }


async def test_manager_channel_reads_are_db_first(tmp_path: Any) -> None:
    async with _open_manager(tmp_path) as manager:
        await manager._store.upsert_account(
            "acc1", _account(1, "one")
        )
        await manager._store.apply_sync(
            [
                {
                    "session_name": "acc1",
                    "account": _account(1, "one"),
                    "channels": [_channel(100, "C100")],
                }
            ]
        )
        fake = FakeChannelReadService()

        async def ensure_authorized(session_name: str) -> Any:
            return fake

        manager.ensure_authorized = ensure_authorized  # type: ignore[method-assign]

        assert await manager.channel_about(100) == {"about": "频道简介"}
        assert await manager.channel_about(100) == {"about": "频道简介"}
        assert fake.about_calls == 1

        first = await manager.channel_photo(100)
        second = await manager.channel_photo(100)
        assert first == second == b"\xff\xd8\xff\xe0photo"
        assert fake.photo_calls == 1


async def test_manager_refresh_channel_updates_store(tmp_path: Any) -> None:
    async with _open_manager(tmp_path) as manager:
        await manager._store.upsert_account(
            "acc1", _account(1, "one")
        )
        await manager._store.apply_sync(
            [
                {
                    "session_name": "acc1",
                    "account": _account(1, "one"),
                    "channels": [_channel(100, "C100")],
                }
            ]
        )
        fake = FakeChannelReadService()

        async def ensure_authorized(session_name: str) -> Any:
            return fake

        manager.ensure_authorized = ensure_authorized  # type: ignore[method-assign]

        result = await manager.refresh_channel(100)
        assert fake.snapshot_calls == 1
        channel = result["channel"]
        assert channel["title"] == "New Title"
        assert channel["username"] == "new_name"
        assert channel["about"] == "新简介"
        assert channel["avatar_available"] is True
        photo = await manager._store.get_entity_photo(
            "channel", 100, "avatar"
        )
        assert photo is not None
        assert photo["data"] == b"\x89PNG\r\n\x1a\navatar"


async def test_manager_edit_channel_persists_about_and_photo(
    tmp_path: Any,
) -> None:
    async with _open_manager(tmp_path) as manager:
        acc = FakeAccountService("acc1", _account(1, "one"))

        async def edit_channel(channel_ref: str, **kwargs: Any) -> dict[str, Any]:
            return {
                "channel": {
                    "id": 100,
                    "title": "C100",
                    "username": None,
                    "kind": "channel",
                    "is_owner": True,
                },
                "changed": ["about", "photo"],
                "message": "修改成功",
            }

        acc.edit_channel = edit_channel  # type: ignore[attr-defined]
        manager._services["acc1"] = acc  # type: ignore[assignment]
        await manager._store.upsert_account("acc1", _account(1, "one"))
        await manager._store.record_created_channel(
            "acc1", _account(1, "one"), _channel(100, "C100")
        )

        result = await manager.edit_channel(
            100,
            about="改后简介",
            photo_data=b"\xff\xd8\xff\xe0new",
        )
        assert result["persisted"] is True
        channel = await manager._store.get_channel(100)
        assert channel["about"] == "改后简介"
        assert channel["avatar_available"] is True
        photo = await manager._store.get_entity_photo(
            "channel", 100, "avatar"
        )
        assert photo is not None
        assert photo["data"] == b"\xff\xd8\xff\xe0new"


async def test_manager_create_transfer_and_remove(tmp_path: Any) -> None:
    async with _open_manager(tmp_path) as manager:
        acc1 = FakeAccountService("acc1", _account(1, "one"))
        acc2 = FakeAccountService(
            "acc2", _account(200, "target", first_name="Target", last_name="")
        )
        manager._services["acc1"] = acc1
        manager._services["acc2"] = acc2
        await manager._store.upsert_account("acc1", _account(1, "one"))
        await manager._store.upsert_account(
            "acc2", _account(200, "target", first_name="Target", last_name="")
        )

        created = await manager.create_channel("acc1", "New", "about", "channel")
        assert created["persisted"] is True
        detail = await manager.channel_detail(300)
        assert detail["creator"]["session_name"] == "acc1"
        assert detail["creator_source"] == "tool"
        assert detail["owner"]["session_name"] == "acc1"

        transferred = await manager.transfer_channel(300, "@target", None)
        assert transferred["persisted"] is True
        assert transferred["owner_account"] == "acc2"
        detail = await manager.channel_detail(300)
        assert detail["creator"]["session_name"] == "acc1"
        assert detail["owner"]["session_name"] == "acc2"
        assert detail["transferred_to_username"] == "target"

        with pytest.raises(ToolError) as error:
            await manager.disconnect("acc2", delete_session=True)
        assert error.value.code == "ACCOUNT_OWNS_CHANNELS"

        await manager.disconnect("acc2", delete_session=True, force=True)
        detail = await manager.channel_detail(300)
        assert detail["owner"] is None
        assert detail["creator"]["session_name"] == "acc1"

        # Removing the historical creator keeps the channel row and labels it.
        await manager.disconnect("acc1", delete_session=True)
        detail = await manager.channel_detail(300)
        assert "已移除" in detail["creator"]["display_name"]


async def test_manager_sync_partial_failure_and_cooldown(tmp_path: Any) -> None:
    async with _open_manager(tmp_path) as manager:
        acc1 = FakeAccountService(
            "acc1", _account(1, "one"), [_channel(100, "C100")]
        )
        acc2 = FakeAccountService(
            "acc2",
            _account(2, "two"),
            list_error=ToolError("FLOOD_WAIT", "wait", wait_seconds=7),
        )
        manager._services["acc1"] = acc1
        manager._services["acc2"] = acc2
        await manager._store.upsert_account("acc1", _account(1, "one"))
        await manager._store.upsert_account("acc2", _account(2, "two"))

        result = await manager.sync_all()
        assert set(result["errors"]) == {"acc2"}
        assert [item["id"] for item in await manager.list_channels()] == [100]
        statuses = await manager.account_statuses()
        acc2_status = next(
            item for item in statuses["accounts"] if item["session_name"] == "acc2"
        )
        assert acc2_status["wait_seconds"] == 7


async def test_manager_account_statuses_and_connect(tmp_path: Any) -> None:
    async with _open_manager(tmp_path) as manager:
        saved = FakeAccountService("saved", _account(3, "three"), status="disconnected")
        manager._services["saved"] = saved
        await manager._store.upsert_account("saved", _account(3, "three"))
        statuses = await manager.account_statuses()
        item = next(
            entry for entry in statuses["accounts"] if entry["session_name"] == "saved"
        )
        assert item["status"] in {"error", "no_session", "missing_credentials"}

        await manager.connect("saved")
        statuses = await manager.account_statuses()
        item = next(
            entry for entry in statuses["accounts"] if entry["session_name"] == "saved"
        )
        assert item["status"] == "authorized"


async def test_manager_channel_posts_falls_back_to_admin(tmp_path: Any) -> None:
    async with _open_manager(tmp_path) as manager:
        acc1 = FakeAccountService(
            "acc1", _account(1, "one"), [_channel(100, "C100")]
        )
        acc2 = FakeAccountService(
            "acc2",
            _account(2, "two"),
            [_channel(100, "C100", creator=False)],
        )
        acc1.posts_error = ToolError("CHANNEL_PRIVATE", "无法访问", status=403)
        manager._services["acc1"] = acc1
        manager._services["acc2"] = acc2
        await manager._store.upsert_account("acc1", _account(1, "one"))
        await manager._store.upsert_account("acc2", _account(2, "two"))
        await manager.sync_all()

        result = await manager.channel_posts(100, limit=5)
        assert result["channel"]["id"] == 100
        assert result["posts"][0]["id"] == 1
        assert acc1.posts_calls == [("100", 5)]
        assert acc2.posts_calls == [("100", 5)]
        thumb = await manager.channel_post_thumb(100, 1)
        assert thumb.startswith(b"\xff\xd8\xff")


async def test_manager_channel_posts_requires_active_account(
    tmp_path: Any,
) -> None:
    async with _open_manager(tmp_path) as manager:
        acc1 = FakeAccountService("acc1", _account(1, "one"), [_channel(100)])
        manager._services["acc1"] = acc1
        await manager._store.upsert_account("acc1", _account(1, "one"))
        await manager.sync_all()
        await manager.disconnect("acc1", delete_session=True, force=True)

        with pytest.raises(ToolError) as error:
            await manager.channel_posts(100)
        assert error.value.code == "NO_CHANNEL_ACCOUNT"


async def test_manager_channel_posts_surfaces_permission_error(
    tmp_path: Any,
) -> None:
    async with _open_manager(tmp_path) as manager:
        acc1 = FakeAccountService(
            "acc1", _account(1, "one"), [_channel(100, "C100")]
        )
        acc2 = FakeAccountService(
            "acc2",
            _account(2, "two"),
            [_channel(100, "C100", creator=False)],
        )
        acc1.posts_error = ToolError("CHANNEL_PRIVATE", "无法访问", status=403)
        acc2.posts_error = ToolError("SESSION_EXPIRED", "过期", status=409)
        manager._services["acc1"] = acc1
        manager._services["acc2"] = acc2
        await manager._store.upsert_account("acc1", _account(1, "one"))
        await manager._store.upsert_account("acc2", _account(2, "two"))
        await manager.sync_all()

        with pytest.raises(ToolError) as error:
            await manager.channel_posts(100)
        assert error.value.code == "CHANNEL_PRIVATE"


# ---- web ----------------------------------------------------------------


class FakeManager:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def initialize(self) -> None:
        self.calls.append(("initialize",))

    async def start(self) -> None:
        self.calls.append(("start",))

    async def shutdown(self) -> None:
        self.calls.append(("shutdown",))

    async def account_statuses(self) -> dict[str, Any]:
        return {
            "config_ready": True,
            "saved_sessions": ["acc1"],
            "accounts": [
                {
                    "session_name": "acc1",
                    "status": "authorized",
                    "display_name": "One",
                    "account": _account(1, "one"),
                    "has_2fa": False,
                }
            ],
        }

    async def send_code(
        self,
        session_name: str,
        phone: str,
        api_id: int | None = None,
        api_hash: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("send_code", session_name, phone, api_id, api_hash))
        return await self.account_statuses()

    async def verify_code(self, session_name: str, code: str) -> dict[str, Any]:
        self.calls.append(("verify_code", session_name, code))
        return await self.account_statuses()

    async def verify_password(
        self, session_name: str, password: str
    ) -> dict[str, Any]:
        self.calls.append(("verify_password", session_name, password))
        return await self.account_statuses()

    async def connect(self, session_name: str) -> dict[str, Any]:
        self.calls.append(("connect", session_name))
        return await self.account_statuses()

    async def disconnect(
        self, session_name: str, *, delete_session: bool, force: bool
    ) -> dict[str, Any]:
        self.calls.append(("disconnect", session_name, delete_session, force))
        return await self.account_statuses()

    async def sync_all(self) -> dict[str, Any]:
        self.calls.append(("sync_all",))
        return {"accounts": [], "errors": {}, "synced": ["acc1"]}

    async def list_channels(self, account: str | None = None) -> list[dict[str, Any]]:
        return [
            {
                "id": 100,
                "title": "Test Channel",
                "username": "channel",
                "kind": "channel",
                "creator": {"session_name": "acc1", "display_name": "One"},
                "creator_source": "tool",
                "owner": {"session_name": "acc1", "display_name": "One"},
                "accounts": [
                    {
                        "session_name": "acc1",
                        "display_name": "One",
                        "is_creator": True,
                        "is_admin": True,
                        "is_active": True,
                    }
                ],
                "transferred_to_username": None,
                "transferred_to_user_id": None,
                "transferred_at": None,
                "updated_at": "2026-12-09T00:00:00+00:00",
            }
        ]

    async def create_channel(
        self, account: str, title: str, about: str, kind: str
    ) -> dict[str, Any]:
        self.calls.append(("create_channel", account, title, about, kind))
        return {
            "id": 100,
            "title": title,
            "username": None,
            "kind": kind,
            "is_owner": True,
            "persisted": True,
            "message": "创建成功",
        }

    async def channel_detail(self, channel_id: int) -> dict[str, Any]:
        self.calls.append(("channel_detail", channel_id))
        return {
            "id": channel_id,
            "title": "Test Channel",
            "username": "channel",
            "kind": "channel",
            "creator": {"session_name": "acc1", "display_name": "One"},
            "creator_source": "tool",
            "owner": {"session_name": "acc1", "display_name": "One"},
            "accounts": [],
            "transferred_to_username": None,
            "transferred_at": None,
            "updated_at": "2026-12-09T00:00:00+00:00",
            "owner_connected": True,
            "owner_has_2fa": False,
            "can_transfer": True,
            "can_edit": True,
        }

    async def edit_channel(self, channel_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("edit_channel", channel_id, kwargs))
        return {"channel": {"id": channel_id}, "changed": ["title"], "message": "修改成功"}

    async def channel_about(self, channel_id: int) -> dict[str, Any]:
        self.calls.append(("channel_about", channel_id))
        return {"about": "频道简介"}

    async def channel_photo(self, channel_id: int) -> bytes:
        self.calls.append(("channel_photo", channel_id))
        return b"\xff\xd8\xff\xe0demo"

    async def refresh_channel(self, channel_id: int) -> dict[str, Any]:
        self.calls.append(("refresh_channel", channel_id))
        return {
            "channel": await self.channel_detail(channel_id),
            "warnings": [],
        }

    async def channel_posts(
        self, channel_id: int, *, limit: int = 10
    ) -> dict[str, Any]:
        self.calls.append(("channel_posts", channel_id, limit))
        return {
            "channel": {
                "id": channel_id,
                "title": "Test Channel",
                "username": "channel",
                "kind": "channel",
            },
            "posts": [
                {
                    "id": 9012,
                    "message_ids": [9012, 9013],
                    "date": 1765350000,
                    "views": 12345,
                    "forwards": 12,
                    "edited": False,
                    "album": True,
                    "text_html": "<strong>hi</strong>",
                    "url": "https://t.me/channel/9012",
                    "media": [
                        {
                            "kind": "photo",
                            "message_id": 9012,
                            "width": 1280,
                            "height": 720,
                            "duration": None,
                            "mime_type": "image/jpeg",
                            "file_name": None,
                            "size": 184320,
                            "has_thumb": True,
                        }
                    ],
                }
            ],
        }

    async def channel_post_thumb(
        self, channel_id: int, message_id: int
    ) -> bytes:
        self.calls.append(("channel_post_thumb", channel_id, message_id))
        return b"\xff\xd8\xff\xe0thumb"

    async def check_channel_username(
        self, channel_id: int, username: str
    ) -> dict[str, Any]:
        self.calls.append(("check_channel_username", channel_id, username))
        return {"username": username, "available": True, "current": False}

    async def transfer_channel(
        self, channel_id: int, target: str, password: str | None
    ) -> dict[str, Any]:
        self.calls.append(("transfer_channel", channel_id, target, password))
        return {
            "channel": {"id": channel_id},
            "target": {"id": 200, "username": "target"},
            "transferred": True,
            "persisted": True,
            "message": "转让成功",
        }

    @staticmethod
    def _bot() -> dict[str, Any]:
        return {
            "id": 7,
            "bot_id": 555,
            "username": "demo_bot",
            "name": "Demo Bot",
            "owner_session": "acc1",
            "description": "Description",
            "short_description": "About",
            "created_at": "2026-12-09T00:00:00+00:00",
            "updated_at": "2026-12-09T00:00:00+00:00",
            "transferred_to_username": None,
            "transferred_to_user_id": None,
            "transferred_at": None,
            "token_set": True,
            "transferred": False,
            "owner_connected": True,
            "owner_has_2fa": False,
        }

    async def list_bots(self) -> list[dict[str, Any]]:
        self.calls.append(("list_bots",))
        return [self._bot()]

    async def create_bot(
        self, owner_session: str, name: str, username: str
    ) -> dict[str, Any]:
        self.calls.append(("create_bot", owner_session, name, username))
        return {
            **self._bot(),
            "name": name,
            "username": username,
            "token": "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij",
        }

    async def bot_detail(self, bot_row_id: int) -> dict[str, Any]:
        self.calls.append(("bot_detail", bot_row_id))
        return self._bot()

    async def refresh_bot(self, bot_row_id: int) -> dict[str, Any]:
        self.calls.append(("refresh_bot", bot_row_id))
        return {"bot": self._bot(), "warnings": []}

    async def update_bot(
        self,
        bot_row_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        short_description: str | None = None,
        photo_data: bytes | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "update_bot",
                bot_row_id,
                name,
                description,
                short_description,
                photo_data,
            )
        )
        bot = self._bot()
        if name is not None:
            bot["name"] = name
        if description is not None:
            bot["description"] = description
        if short_description is not None:
            bot["short_description"] = short_description
        return {"bot": bot, "changed": ["name"], "message": "机器人资料已更新"}

    async def reveal_bot_token(self, bot_row_id: int) -> str:
        self.calls.append(("reveal_bot_token", bot_row_id))
        return "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"

    async def regenerate_bot_token(self, bot_row_id: int) -> dict[str, Any]:
        self.calls.append(("regenerate_bot_token", bot_row_id))
        return {
            "token": "987654321:abcdefghijklmnopqrstuvwxyzABCDEFGHIJ",
            "bot": self._bot(),
            "message": "token 已重新生成",
        }

    async def transfer_bot(
        self, bot_row_id: int, target: str, password: str
    ) -> dict[str, Any]:
        self.calls.append(("transfer_bot", bot_row_id, target, password))
        bot = self._bot()
        bot["transferred"] = True
        bot["transferred_to_username"] = target
        return {"bot": bot, "message": "Successfully transferred"}

    async def bot_photo(self, bot_row_id: int) -> bytes:
        self.calls.append(("bot_photo", bot_row_id))
        return b"\xff\xd8\xff\xe0bot-photo"

    async def bot_description_picture(self, bot_row_id: int) -> bytes:
        self.calls.append(("bot_description_picture", bot_row_id))
        return b"\xff\xd8\xff\xe0description-photo"

    async def set_bot_description_picture(
        self, bot_row_id: int, photo_data: bytes
    ) -> dict[str, Any]:
        self.calls.append(
            ("set_bot_description_picture", bot_row_id, photo_data)
        )
        return {"bot": self._bot(), "message": "落地页图已更新"}

    async def clear_bot_description_picture(
        self, bot_row_id: int
    ) -> dict[str, Any]:
        self.calls.append(("clear_bot_description_picture", bot_row_id))
        return {"bot": self._bot(), "message": "落地页图已移除"}


def _web_client(tmp_path: Any) -> TestClient:
    app = create_app(
        _settings(tmp_path),
        manager=FakeManager(),
        access_password="test-password",
        enable_automation=False,
    )
    return TestClient(app)


def test_web_auth_and_accounts(tmp_path: Any) -> None:
    with _web_client(tmp_path) as client:
        root = client.get("/", follow_redirects=False)
        assert root.status_code == 200
        assert "TG流量引擎" in root.text
        admin = client.get("/tgadmin", follow_redirects=False)
        assert admin.status_code == 303
        assert admin.headers["location"] == "/tgadmin/login"
        login_page = client.get("/tgadmin/login")
        assert login_page.status_code == 200
        assert "网页密码登录" in login_page.text
        assert client.get("/tgadmin/passwd_login").status_code == 200
        legacy = client.get("/admin", follow_redirects=False)
        assert legacy.status_code == 303
        assert legacy.headers["location"] == "/tgadmin"
        assert client.get("/login").status_code == 200
        assert client.get("/login.css").status_code == 200
        assert client.get("/login.js").status_code == 200
        assert client.get("/app.js").status_code == 200
        assert client.get("/style.css").status_code == 200
        assert client.get("/api/accounts").status_code == 401
        assert client.post(
            "/api/auth/login", json={"password": "wrong"}
        ).status_code == 401
        assert client.post(
            "/api/auth/login", json={"password": "test-password"}
        ).status_code == 200
        assert client.get("/api/accounts").status_code == 200
        assert client.get("/").status_code == 200
        assert client.get("/tgadmin").status_code == 200
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/accounts").status_code == 401


class _StoreManager(FakeManager):
    def __init__(self, store: ChannelStore) -> None:
        super().__init__()
        self.store = store

    async def initialize(self) -> None:
        await super().initialize()
        await self.store.init()

    async def shutdown(self) -> None:
        await super().shutdown()
        await self.store.close()


async def test_store_web_session_lifecycle(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "channel_tool.db"))
    await store.init()
    try:
        await store.create_web_session("hash-a", 2_000)
        assert await store.get_web_session("hash-a", 1_000) is not None
        assert await store.get_web_session("hash-a", 2_000) is None
        assert await store.get_web_session("hash-missing", 1_000) is None

        await store.create_web_session("hash-b", 500)
        await store.delete_expired_web_sessions(1_000)
        assert await store.get_web_session("hash-b", 1_000) is None
        assert await store.get_web_session("hash-a", 1_000) is not None

        await store.delete_web_session("hash-a")
        assert await store.get_web_session("hash-a", 1_000) is None
    finally:
        await store.close()


def test_web_session_survives_restart_and_logout(tmp_path: Any) -> None:
    def build() -> Any:
        manager = _StoreManager(ChannelStore(str(tmp_path / "channel_tool.db")))
        return create_app(
            _settings(tmp_path),
            manager=manager,
            access_password="test-password",
            enable_automation=False,
        )

    with TestClient(build()) as client:
        response = client.post(
            "/api/auth/login", json={"password": "test-password"}
        )
        assert response.status_code == 200
        token = client.cookies.get("channel_tool_session")
        assert token
        assert client.get("/api/accounts").status_code == 200

    # A fresh app and store (simulated redeploy) still trusts the cookie.
    headers = {"cookie": f"channel_tool_session={token}"}
    with TestClient(build()) as client:
        assert client.get("/api/accounts", headers=headers).status_code == 200
        assert client.post("/api/auth/logout", headers=headers).status_code == 200
        assert client.get("/api/accounts", headers=headers).status_code == 401

    # Logout revoked the stored session, so it stays dead after a restart.
    with TestClient(build()) as client:
        assert client.get("/api/accounts", headers=headers).status_code == 401


def test_web_health_and_ready(tmp_path: Any) -> None:
    with _web_client(tmp_path) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        ready = client.get("/readyz")
        assert ready.status_code == 503
        checks = ready.json()["checks"]
        assert checks["sqlite"] is False
        assert checks["data_dir"] is False


def test_web_clone_routes_unavailable_and_brand_assets(tmp_path: Any) -> None:
    with _web_client(tmp_path) as client:
        client.post(
            "/api/auth/login", json={"password": "test-password"}
        )
        response = client.get("/api/clones")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "CLONE_UNAVAILABLE"
        assert client.get("/logo.png").status_code == 200
        assert client.get("/favicon.png").status_code == 200


def test_web_login_rate_limit(tmp_path: Any) -> None:
    with _web_client(tmp_path) as client:
        for _ in range(5):
            assert client.post(
                "/api/auth/login", json={"password": "wrong"}
            ).status_code == 401
        assert client.post(
            "/api/auth/login", json={"password": "test-password"}
        ).status_code == 429


def test_web_validation_does_not_echo_password(tmp_path: Any) -> None:
    secret = "x" * 300
    with _web_client(tmp_path) as client:
        response = client.post("/api/auth/login", json={"password": secret})
        assert response.status_code == 422
        assert secret not in response.text


def test_web_channels_and_accounts_flow(tmp_path: Any) -> None:
    manager = FakeManager()
    app = create_app(
        _settings(tmp_path),
        manager=manager,
        access_password="test-password",
        enable_automation=False,
    )
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"password": "test-password"})
        assert client.get("/api/accounts").json()["data"]["accounts"][0][
            "session_name"
        ] == "acc1"

        response = client.post(
            "/api/accounts/send_code",
            json={
                "session_name": "acc2",
                "phone": "+8613800138000",
                "api_id": 123,
                "api_hash": "abcdef",
            },
        )
        assert response.status_code == 200
        assert (
            "send_code",
            "acc2",
            "+8613800138000",
            123,
            "abcdef",
        ) in manager.calls

        response = client.post(
            "/api/accounts/verify_code",
            json={"session_name": "acc2", "code": "12345"},
        )
        assert response.status_code == 200

        response = client.post(
            "/api/accounts/verify_password",
            json={"session_name": "acc2", "password": "secret"},
        )
        assert response.status_code == 200

        response = client.post(
            "/api/accounts/connect", json={"session_name": "acc1"}
        )
        assert response.status_code == 200

        response = client.post("/api/accounts/sync")
        assert response.status_code == 200
        assert response.json()["data"]["synced"] == ["acc1"]

        response = client.get("/api/channels")
        assert response.status_code == 200
        assert response.json()["data"]["channels"][0]["id"] == 100

        response = client.get("/api/channels/100")
        assert response.status_code == 200
        assert response.json()["data"]["owner"]["session_name"] == "acc1"

        response = client.post(
            "/api/channels/create",
            json={"account": "acc1", "title": "New", "about": "", "kind": "channel"},
        )
        assert response.status_code == 200
        assert response.json()["data"]["id"] == 100

        response = client.post(
            "/api/channels/100/edit",
            data={"title": "New Title", "about": ""},
            files={"photo": ("photo.png", b"\x89PNG\r\n\x1a\n123", "image/png")},
        )
        assert response.status_code == 200
        names = [call[0] for call in manager.calls]
        assert "edit_channel" in names

        response = client.post(
            "/api/channels/100/transfer",
            json={"target": "@target", "password": None},
        )
        assert response.status_code == 200
        assert response.json()["data"]["transferred"] is True

        response = client.post(
            "/api/accounts/disconnect",
            json={"session_name": "acc1", "delete_session": True, "force": False},
        )
        assert response.status_code == 200
        assert (
            "disconnect",
            "acc1",
            True,
            False,
        ) in manager.calls


def test_web_security_headers(tmp_path: Any) -> None:
    with _web_client(tmp_path) as client:
        response = client.get("/passwd_login")
        assert response.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in response.headers["content-security-policy"]
        assert "img-src 'self' data: blob:" in response.headers["content-security-policy"]
        assert response.headers["cache-control"] == "no-store"


class _FakePermissions:
    def __init__(self, allowed: bool) -> None:
        self.is_creator = allowed
        self.is_admin = True
        self.post_messages = allowed


class _FakeMessage:
    def __init__(self, message_id: int) -> None:
        self.id = message_id


class _FakeSendClient:
    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []
        self.is_connected = lambda: True

    async def get_permissions(self, entity: Any, user: Any) -> _FakePermissions:
        return _FakePermissions(self.allowed)

    async def send_message(self, entity: Any, text: str, **kwargs: Any) -> _FakeMessage:
        self.calls.append(("message", text, kwargs))
        return _FakeMessage(11)

    async def send_file(self, entity: Any, file: Any, **kwargs: Any) -> Any:
        self.calls.append(("file", file, kwargs))
        if isinstance(file, list):
            return [_FakeMessage(21), _FakeMessage(22)]
        return _FakeMessage(20)

    async def get_input_entity(self, entity: Any) -> Any:
        return entity

    async def get_entity(self, entity: Any) -> Any:
        return User(id=555, first_name="Demo Bot")

    async def __call__(self, request: Any) -> Any:
        self.calls.append(("request", type(request).__name__))
        if type(request).__name__ == "GetFullChannelRequest":
            return SimpleNamespace(full_chat=SimpleNamespace(about="频道简介"))
        if type(request).__name__ == "GetFullUserRequest":
            return SimpleNamespace(
                full_user=SimpleNamespace(
                    bot_info=SimpleNamespace(
                        description_photo=None,
                        description_document=None,
                    )
                )
            )
        return True

    async def download_profile_photo(
        self,
        entity: Any,
        file: Any = None,
        *,
        download_big: bool = True,
    ) -> None:
        file.write(b"\xff\xd8\xff\xe0demo")
        return None


def _send_service(
    tmp_path: Any, monkeypatch: Any, client: _FakeSendClient
) -> ChannelToolService:
    service = ChannelToolService(_settings(tmp_path))
    service._client = client  # type: ignore[assignment]
    service._me = AccountInfo(
        id=1,
        first_name="Test",
        last_name="User",
        username="tester",
        phone_masked="+86****8000",
    )
    service._me_entity = object()  # type: ignore[assignment]
    service._step = "authorized"

    async def resolve(_: Any, ref: str) -> Any:
        return SimpleNamespace(
            id=int(ref), title="Test", username="", megagroup=False
        )

    monkeypatch.setattr(service, "_resolve_channel", resolve)
    return service


@pytest.mark.asyncio
async def test_send_post_text_photo_album_and_permission(
    tmp_path: Any, monkeypatch: Any
) -> None:
    from app.services.posting import OutgoingPost

    client = _FakeSendClient()
    service = _send_service(tmp_path, monkeypatch, client)

    assert await service.send_post(1001, OutgoingPost(text="hello", media=[])) == [11]
    assert client.calls[-1][2]["link_preview"] is False

    photo = tmp_path / "one.jpg"
    photo.write_bytes(b"image")
    assert await service.send_post(
        1001,
        OutgoingPost(
            text="caption",
            media=[photo],
            button_label="Open",
            button_url="https://example.com",
        ),
    ) == [20]
    assert client.calls[-1][2]["caption"] == "caption"
    assert client.calls[-1][2]["buttons"] is not None

    second = tmp_path / "two.jpg"
    second.write_bytes(b"image2")
    assert await service.send_post(
        1001,
        OutgoingPost(text="album", media=[photo, second]),
    ) == [21, 22]
    assert client.calls[-1][2]["caption"] == "album"
    assert isinstance(client.calls[-1][1], list)

    denied_client = _FakeSendClient(allowed=False)
    denied_service = _send_service(tmp_path, monkeypatch, denied_client)
    with pytest.raises(ToolError) as exc_info:
        await denied_service.send_post(1001, OutgoingPost(text="nope", media=[]))
    assert exc_info.value.code == "PERMISSION_MISSING"
    assert not denied_client.calls


def test_web_bot_management_flow(tmp_path: Any) -> None:
    manager = FakeManager()
    app = create_app(
        _settings(tmp_path),
        manager=manager,
        access_password="test-password",
        enable_automation=False,
    )
    with TestClient(app) as client:
        assert client.get("/api/bots").status_code == 401
        client.post("/api/auth/login", json={"password": "test-password"})

        response = client.get("/api/bots")
        assert response.status_code == 200
        bot = response.json()["data"]["bots"][0]
        assert bot["username"] == "demo_bot"
        assert "token" not in bot

        response = client.post(
            "/api/bots",
            json={
                "owner_session": "acc1",
                "name": "Demo Bot",
                "username": "demo_bot",
            },
        )
        assert response.status_code == 200
        assert response.json()["data"]["token"].startswith("123456789:")
        assert ("create_bot", "acc1", "Demo Bot", "demo_bot") in manager.calls

        assert client.get("/api/bots/7").status_code == 200

        response = client.post("/api/bots/7/edit", data={"name": "New Name"})
        assert response.status_code == 200
        assert response.json()["data"]["bot"]["name"] == "New Name"
        assert manager.calls[-1] == ("update_bot", 7, "New Name", None, None, None)

        photo = b"\xff\xd8\xff\xe0bot-photo"
        response = client.post(
            "/api/bots/7/edit",
            files={"photo": ("bot.jpg", photo, "image/jpeg")},
        )
        assert response.status_code == 200
        assert manager.calls[-1][-1] == photo

        response = client.get("/api/bots/7/token")
        assert response.status_code == 200
        assert response.json()["data"]["token"].startswith("123456789:")

        response = client.post("/api/bots/7/regenerate_token")
        assert response.status_code == 200
        assert response.json()["data"]["token"].startswith("987654321:")

        response = client.post(
            "/api/bots/7/transfer",
            json={"target": "@target", "password": "2fa-secret"},
        )
        assert response.status_code == 200
        assert response.json()["data"]["bot"]["transferred"] is True
        assert ("transfer_bot", 7, "@target", "2fa-secret") in manager.calls

        response = client.get("/api/bots/7/photo")
        assert response.status_code == 200
        assert response.content == b"\xff\xd8\xff\xe0bot-photo"
        assert response.headers["content-type"].startswith("image/jpeg")

        response = client.get("/api/bots/7/description_photo")
        assert response.status_code == 200
        assert response.content == b"\xff\xd8\xff\xe0description-photo"
        assert response.headers["content-type"].startswith("image/jpeg")

        description = b"\xff\xd8\xff\xe0description-upload"
        response = client.post(
            "/api/bots/7/description_photo",
            files={"photo": ("description.jpg", description, "image/jpeg")},
        )
        assert response.status_code == 200
        assert (
            "set_bot_description_picture",
            7,
            description,
        ) in manager.calls

        response = client.post("/api/bots/7/description_photo/clear")
        assert response.status_code == 200
        assert (
            "clear_bot_description_picture",
            7,
        ) in manager.calls


def test_web_content_unavailable_without_stack(tmp_path: Any) -> None:
    app = create_app(
        _settings(tmp_path),
        manager=FakeManager(),
        access_password="test-password",
        enable_automation=False,
    )
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"password": "test-password"})
        response = client.get("/api/tool/themes?tool_channel_id=1")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "AUTOMATION_UNAVAILABLE"


async def test_store_session_strings(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "sessions.db"))
    await store.init()
    try:
        await store.save_session_string("acc-b", "session-b")
        await store.save_session_string("acc-a", "session-a")
        assert await store.get_session_string("acc-a") == "session-a"
        assert await store.list_session_names() == ["acc-a", "acc-b"]
        await store.save_session_string("acc-a", "session-a2")
        assert await store.get_session_string("acc-a") == "session-a2"
        await store.delete_session_string("acc-a")
        assert await store.get_session_string("acc-a") is None
        assert await store.list_session_names() == ["acc-b"]
    finally:
        await store.close()


async def test_manager_cleans_orphan_legacy_sessions(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    await store.init()
    try:
        await store.upsert_login_account(
            "orphan",
            phone_number="+8613800000001",
            api_id=1,
            api_hash="hash",
        )
        await store.upsert_login_account(
            "valid",
            phone_number="+8613800000002",
            api_id=1,
            api_hash="hash",
        )
        await store.upsert_account("valid", _account(7, "seven"))
    finally:
        await store.close()

    service = ChannelToolService(settings)
    orphan_path = service._session_path("orphan")
    valid_path = service._session_path("valid")
    orphan_path.write_bytes(b"x")
    valid_path.write_bytes(b"x")

    manager = AccountManager(settings)
    await manager.initialize()
    try:
        assert not orphan_path.exists()
        assert valid_path.exists()
    finally:
        await manager.shutdown()


def test_request_unsuccessful_is_not_a_credential_error() -> None:
    temporary = translate_exception(
        ValueError("Request was unsuccessful 1 time(s)")
    )
    assert temporary.code == "TELEGRAM_TEMPORARY"
    assert temporary.status == 503
    credentials = translate_exception(
        ValueError("Your API ID or Hash cannot be empty or None.")
    )
    assert credentials.code == "API_CREDENTIALS_REQUIRED"
    assert credentials.status == 400


def test_web_channel_about_photo_and_username_check(tmp_path: Any) -> None:
    with _web_client(tmp_path) as client:
        client.post("/api/auth/login", json={"password": "test-password"})
        about = client.get("/api/channels/100/about")
        assert about.status_code == 200
        assert about.json()["data"]["about"] == "频道简介"
        photo = client.get("/api/channels/100/photo")
        assert photo.status_code == 200
        assert photo.headers["content-type"] == "image/jpeg"
        check = client.post(
            "/api/channels/100/check_username",
            json={"username": "new_channel"},
        )
        assert check.status_code == 200
        assert check.json()["data"]["available"] is True


def test_web_refresh_routes(tmp_path: Any) -> None:
    manager = FakeManager()
    app = create_app(
        _settings(tmp_path),
        manager=manager,
        access_password="test-password",
        enable_automation=False,
    )
    with TestClient(app) as client:
        assert client.post("/api/channels/100/refresh").status_code == 401
        client.post("/api/auth/login", json={"password": "test-password"})

        channel = client.post("/api/channels/100/refresh")
        assert channel.status_code == 200
        channel_data = channel.json()["data"]
        assert channel_data["channel"]["id"] == 100
        assert channel_data["warnings"] == []

        bot = client.post("/api/bots/7/refresh")
        assert bot.status_code == 200
        bot_data = bot.json()["data"]
        assert bot_data["bot"]["id"] == 7
        assert bot_data["warnings"] == []

        assert ("refresh_channel", 100) in manager.calls
        assert ("refresh_bot", 7) in manager.calls


def test_web_channel_posts_and_thumbnail(tmp_path: Any) -> None:
    manager = FakeManager()
    app = create_app(
        _settings(tmp_path),
        manager=manager,
        access_password="test-password",
        enable_automation=False,
    )
    with TestClient(app) as client:
        assert client.get("/api/channels/100/posts").status_code == 401
        client.post("/api/auth/login", json={"password": "test-password"})

        listed = client.get("/api/channels/100/posts?limit=5")
        assert listed.status_code == 200
        data = listed.json()["data"]
        assert data["channel"]["id"] == 100
        assert data["posts"][0]["id"] == 9012
        assert data["posts"][0]["media"][0]["kind"] == "photo"
        assert ("channel_posts", 100, 5) in manager.calls

        assert client.get("/api/channels/100/posts?limit=0").status_code == 422
        assert client.get("/api/channels/100/posts?limit=31").status_code == 422

        thumb = client.get("/api/channels/100/posts/9012/thumb")
        assert thumb.status_code == 200
        assert thumb.headers["content-type"].startswith("image/jpeg")
        assert thumb.headers["x-content-type-options"] == "nosniff"
        assert ("channel_post_thumb", 100, 9012) in manager.calls


async def test_channel_metadata_helpers(tmp_path: Any, monkeypatch: Any) -> None:
    client = _FakeSendClient()
    service = _send_service(tmp_path, monkeypatch, client)

    checked = await service.check_username(1001, "new_name")
    assert checked == {"username": "new_name", "available": True, "current": False}

    assert await service.channel_about(1001) == "频道简介"
    photo = await service.channel_photo(1001)
    assert photo.startswith(b"\xff\xd8\xff")


async def test_channel_snapshot_and_bot_photos(
    tmp_path: Any, monkeypatch: Any
) -> None:
    client = _FakeSendClient()
    service = _send_service(tmp_path, monkeypatch, client)

    snapshot = await service.channel_snapshot(1001)
    assert snapshot["about"] == "频道简介"
    assert snapshot["about_fetched"] is True
    assert snapshot["avatar_fetched"] is True
    assert snapshot["avatar"] is None

    photos = await service.bot_photos("demo")
    assert photos["avatar_fetched"] is True
    assert photos["avatar"] is None
    assert photos["description_picture_fetched"] is True
    assert photos["description_picture"] is None
    assert photos["description_picture_animated"] is False


# ---- recent posts -------------------------------------------------------


def _post_message(
    message_id: int,
    *,
    text: str = "",
    media: Any = None,
    grouped_id: int | None = None,
    views: int | None = 7,
    forwards: int | None = 1,
    edit_date: datetime | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=message_id,
        message=text,
        entities=[],
        media=media,
        date=datetime(2026, 1, 2, tzinfo=UTC),
        views=views,
        forwards=forwards,
        edit_date=edit_date,
        grouped_id=grouped_id,
        action=None,
    )


def _photo_media() -> MessageMediaPhoto:
    photo = Photo(
        id=1,
        access_hash=2,
        file_reference=b"",
        date=None,
        sizes=[PhotoSize(type="m", w=320, h=180, size=1000)],
        dc_id=2,
    )
    return MessageMediaPhoto(photo=photo)


class _FakePostsClient:
    def __init__(
        self, messages: list[Any], *, media: bytes = b"\xff\xd8\xff\xe0thumb"
    ) -> None:
        self.messages = messages
        self.lookup = {int(item.id): item for item in messages}
        self.media = media
        self.downloads = 0
        self.is_connected = lambda: True

    def iter_messages(
        self,
        entity: Any,
        limit: int | None = None,
        wait_time: Any = None,
    ) -> Any:
        items = self.messages[: limit or len(self.messages)]

        async def gen() -> Any:
            for item in items:
                yield item

        return gen()

    async def get_messages(self, entity: Any, ids: Any = None) -> Any:
        return self.lookup.get(int(ids))

    async def download_media(
        self, message: Any, file: Any = None, thumb: Any = None
    ) -> None:
        self.downloads += 1
        file.write(self.media)


async def test_service_list_recent_posts_groups_albums(
    tmp_path: Any, monkeypatch: Any
) -> None:
    messages = [
        _post_message(4, text="album caption", grouped_id=9),
        _post_message(3, media=_photo_media(), grouped_id=9),
        _post_message(2, text="single"),
    ]
    client = _FakePostsClient(messages)
    service = _send_service(tmp_path, monkeypatch, client)

    async def resolve(_: Any, ref: str) -> Any:
        return SimpleNamespace(id=int(ref), title="Test", username="chan")

    monkeypatch.setattr(service, "_resolve_channel", resolve)
    built = await service.list_recent_posts("100", limit=2)
    assert [post["id"] for post in built] == [3, 2]
    assert built[0]["album"] is True
    assert built[0]["message_ids"] == [3, 4]
    assert built[0]["text_html"] == "album caption"
    assert built[0]["url"] == "https://t.me/chan/3"
    assert built[0]["media"][0]["kind"] == "photo"
    assert built[1]["album"] is False


async def test_service_post_thumbnail_cache_and_errors(
    tmp_path: Any, monkeypatch: Any
) -> None:
    messages = [_post_message(3, media=_photo_media()), _post_message(2)]
    client = _FakePostsClient(messages)
    service = _send_service(tmp_path, monkeypatch, client)

    async def resolve(_: Any, ref: str) -> Any:
        return SimpleNamespace(id=int(ref), title="Test", username="chan")

    monkeypatch.setattr(service, "_resolve_channel", resolve)

    first = await service.post_thumbnail("100", 3)
    second = await service.post_thumbnail("100", 3)
    assert first == second == b"\xff\xd8\xff\xe0thumb"
    assert client.downloads == 1

    with pytest.raises(ToolError) as missing:
        await service.post_thumbnail("100", 999)
    assert missing.value.code == "POST_NOT_FOUND"

    with pytest.raises(ToolError) as no_thumb:
        await service.post_thumbnail("100", 2)
    assert no_thumb.value.code == "NO_THUMB"
