from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramUnauthorizedError

from app.channel_tool.accounts import AccountManager
from app.channel_tool.bot_api import BotApiService
from app.channel_tool.botfather import (
    BotFatherService,
    validate_bot_name,
    validate_bot_username,
    validate_description_picture,
)
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.config import Settings

TOKEN_ONE = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"
TOKEN_TWO = "987654321:abcdefghijklmnopqrstuvwxyzABCDEFGHIJ"


def _jpeg(width: int, height: int) -> bytes:
    components = b"\x00\x00\x00" * 3
    sof = (
        b"\xff\xc0\x00\x11\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03"
        + components
    )
    return b"\xff\xd8" + sof + b"\xff\xd9"


def _png(width: int, height: int) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\x0dIHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
    )


def _settings(tmp_path: Any) -> Settings:
    return Settings(
        _env_file=None,
        channel_tool_password="test-password",
        channel_tool_session_dir=str(tmp_path / "sessions"),
        channel_tool_db_path=str(tmp_path / "channel_tool.db"),
        channel_tool_auto_connect=False,
        admin_enable_scheduler=False,
    )


# ---- store ---------------------------------------------------------------


async def test_managed_bot_store_roundtrip(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "tool.db"))
    await store.init()
    try:
        bot = await store.save_managed_bot(
            bot_id=555,
            username="demo_bot",
            name="Demo Bot",
            token=TOKEN_ONE,
            owner_session="acc",
        )
        assert bot["id"] > 0
        assert bot["token"] == TOKEN_ONE
        assert bot["description"] == ""

        listed = await store.list_managed_bots()
        assert [row["username"] for row in listed] == ["demo_bot"]
        assert (await store.get_managed_bot(bot["id"]))["name"] == "Demo Bot"

        await store.update_managed_bot_profile(
            bot["id"],
            name="Renamed",
            description="Description",
            short_description="About",
        )
        await store.update_managed_bot_token(bot["id"], TOKEN_TWO)
        updated = await store.get_managed_bot(bot["id"])
        assert updated is not None
        assert updated["name"] == "Renamed"
        assert updated["description"] == "Description"
        assert updated["short_description"] == "About"
        assert updated["token"] == TOKEN_TWO

        await store.mark_managed_bot_transferred(
            bot["id"], username="target", user_id=777
        )
        transferred = await store.get_managed_bot(bot["id"])
        assert transferred is not None
        assert transferred["transferred_to_username"] == "target"
        assert transferred["transferred_to_user_id"] == 777
        assert transferred["transferred_at"]

        # Re-saving the same username updates the existing row.
        saved_again = await store.save_managed_bot(
            bot_id=555,
            username="demo_bot",
            name="Again",
            token=TOKEN_TWO,
            owner_session="acc",
        )
        assert saved_again["id"] == bot["id"]
        assert saved_again["name"] == "Again"
        assert saved_again["transferred_at"] is None
        assert saved_again["transferred_to_username"] is None
        assert len(await store.list_managed_bots()) == 1
    finally:
        await store.close()


async def test_managed_bot_photo_metadata(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "tool.db"))
    await store.init()
    try:
        bot = await store.save_managed_bot(
            bot_id=555,
            username="demo_bot",
            name="Demo Bot",
            token=TOKEN_ONE,
            owner_session="acc",
        )
        assert bot["avatar_available"] is None
        assert bot["description_picture_available"] is None

        await store.save_entity_photo(
            "bot",
            bot["id"],
            "avatar",
            data=b"\xff\xd8\xff\xe0avatar",
            media_type="image/jpeg",
        )
        await store.save_entity_photo(
            "bot",
            bot["id"],
            "description_picture",
            data=None,
            media_type="animated",
        )
        detail = await store.get_managed_bot(bot["id"])
        assert detail is not None
        assert detail["avatar_available"] is True
        assert detail["avatar_updated_at"]
        assert detail["description_picture_available"] is False
        assert detail["description_picture_updated_at"]

        picture = await store.get_entity_photo(
            "bot", bot["id"], "description_picture"
        )
        assert picture is not None
        assert picture["data"] is None
        assert picture["media_type"] == "animated"

        listed = await store.list_managed_bots()
        assert listed[0]["avatar_available"] is True
        assert listed[0]["token"] == TOKEN_ONE
    finally:
        await store.close()


# ---- validation / helpers ------------------------------------------------


def test_botfather_validation() -> None:
    assert validate_bot_name(" My Bot ") == "My Bot"
    with pytest.raises(ToolError):
        validate_bot_name("")
    with pytest.raises(ToolError):
        validate_bot_name("x" * 65)

    assert validate_bot_username("@My_Helper_bot") == "My_Helper_bot"
    assert validate_bot_username("ab_bot") == "ab_bot"
    assert validate_bot_username("a_bot") == "a_bot"
    assert (
        validate_bot_username("https://t.me/My_Helper_bot?start=1")
        == "My_Helper_bot"
    )
    for bad in ("", "no_suffix", "1bad_bot", "bad-bot", "bot", "x" * 33 + "bot"):
        with pytest.raises(ToolError):
            validate_bot_username(bad)


def test_description_picture_size_validation() -> None:
    assert validate_description_picture(_jpeg(640, 360)) == (640, 360, "jpeg")
    assert validate_description_picture(_png(640, 360)) == (640, 360, "png")
    for data in (_jpeg(639, 360), _jpeg(640, 359), _png(800, 600)):
        with pytest.raises(ToolError) as error:
            validate_description_picture(data)
        assert error.value.code == "BOT_DESCRIPTION_PICTURE_SIZE"
    with pytest.raises(ToolError) as error:
        validate_description_picture(b"GIF89a")
    assert error.value.code == "BOT_DESCRIPTION_PICTURE_FORMAT"
    with pytest.raises(ToolError) as error:
        validate_description_picture(b"")
    assert error.value.code == "BOT_DESCRIPTION_PICTURE_REQUIRED"


def test_botfather_message_helpers() -> None:
    button = SimpleNamespace(text="Yes, revoke")
    message = SimpleNamespace(
        buttons=[[SimpleNamespace(text="No")], [button]],
        raw_text="Do you want to revoke?",
    )
    found = BotFatherService._find_button(message, "revoke")
    assert found == (1, 0, "Yes, revoke")
    assert BotFatherService._looks_like_error("Sorry, this username is taken")
    assert BotFatherService._looks_like_success("Successfully transferred")
    assert not BotFatherService._looks_like_success("Something else")


# ---- BotFather flow ------------------------------------------------------


class FakeButton:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeMessage:
    def __init__(
        self,
        client: FakeClient,
        message_id: int,
        text: str,
        *,
        buttons: list[list[FakeButton]] | None = None,
        out: bool = False,
    ) -> None:
        self.client = client
        self.id = message_id
        self.raw_text = text
        self.buttons = buttons
        self.out = out

    async def click(
        self, i: int, j: int, password: str | None = None
    ) -> None:
        self.client.clicks.append((self.id, i, j, password))
        text, buttons = self.client.click_replies.pop(0)
        self.client.add_bot(text, buttons=buttons)


class FakeClient:
    def __init__(
        self,
        replies: list[str],
        click_replies: list[tuple[str, list[list[FakeButton]] | None]] | None = None,
    ) -> None:
        self._bot_replies = list(replies)
        self.click_replies = list(click_replies or [])
        self.messages: list[FakeMessage] = []
        self.sent: list[str] = []
        self.clicks: list[tuple[int, int, int, str | None]] = []
        self._next_id = 1
        self.add_bot("What can I do for you?")

    def add_bot(
        self,
        text: str,
        *,
        buttons: list[list[FakeButton]] | None = None,
    ) -> FakeMessage:
        message = FakeMessage(self, self._next_id, text, buttons=buttons)
        self._next_id += 1
        self.messages.append(message)
        return message

    async def get_messages(self, peer: str, limit: int = 10) -> list[FakeMessage]:
        return list(self.messages)

    async def send_message(self, peer: str, text: str) -> None:
        self.sent.append(text)
        if not self._bot_replies:
            raise AssertionError("unexpected BotFather message")
        self.add_bot(self._bot_replies.pop(0))

    async def send_file(
        self, peer: str, file: Any, **kwargs: Any
    ) -> None:
        self.sent.append(("file", getattr(file, "name", None), kwargs.get("mime_type")))
        self.add_bot("Success! The description picture was updated.")


class FakeService:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    @asynccontextmanager
    async def client_session(self) -> Any:
        yield self.client


async def test_botfather_create_bot_flow() -> None:
    client = FakeClient(
        [
            "Alright, a new bot. How are we going to call it?",
            "Good. Now let's choose a username for your bot.",
            f"Done! Use this token to access the HTTP API: {TOKEN_ONE}",
        ]
    )
    father = BotFatherService(timeout_seconds=0.5)
    result = await father.create_bot(FakeService(client), " Demo ", "@demo_bot")
    assert result == {"token": TOKEN_ONE, "username": "demo_bot"}
    assert client.sent == ["/newbot", "Demo", "demo_bot"]


async def test_botfather_regenerate_token_flow() -> None:
    client = FakeClient(
        [
            "",  # replaced below by the /token bot list
        ],
        click_replies=[
            (
                "Do you want to revoke the current token?",
                [[FakeButton("Yes, revoke")]],
            ),
            (f"New token: {TOKEN_TWO}", None),
        ],
    )
    # The /token response lists the bot as a button.
    client._bot_replies = [""]
    original_send = client.send_message

    async def send_message(peer: str, text: str) -> None:
        if text == "/token":
            client.sent.append(text)
            client.add_bot("Choose a bot:", buttons=[[FakeButton("demo_bot")]])
            return
        await original_send(peer, text)

    client.send_message = send_message  # type: ignore[method-assign]

    father = BotFatherService(timeout_seconds=0.5)
    token = await father.regenerate_token(
        FakeService(client), "demo_bot", "Demo Bot"
    )
    assert token == TOKEN_TWO
    assert client.clicks[0][3] is None
    assert client.clicks[1][3] is None


async def test_botfather_set_description_picture_flow() -> None:
    client = FakeClient([])

    async def send_message(peer: str, text: str) -> None:
        client.sent.append(text)
        if text == "/mybots":
            client.add_bot("Choose a bot:", buttons=[[FakeButton("demo_bot")]])
            return
        raise AssertionError(f"unexpected BotFather message: {text}")

    client.send_message = send_message  # type: ignore[method-assign]
    client.click_replies = [
        ("Bot menu", [[FakeButton("Edit Bot")]]),
        ("Edit menu", [[FakeButton("Edit Description Picture")]]),
        ("Please send me a photo.", None),
    ]
    image = _jpeg(640, 360)

    father = BotFatherService(timeout_seconds=0.5)
    message = await father.set_description_picture(
        FakeService(client), "demo_bot", "Demo Bot", image
    )
    assert "Success" in message
    assert client.sent[-1] == ("file", "description.jpg", "image/jpeg")
    assert client.clicks[0][3] is None


async def test_botfather_clear_description_picture_flow() -> None:
    client = FakeClient([])

    async def send_message(peer: str, text: str) -> None:
        client.sent.append(text)
        if text == "/mybots":
            client.add_bot("Choose a bot:", buttons=[[FakeButton("demo_bot")]])
        elif text == "/empty":
            client.add_bot("Success! The description picture was removed.")
        else:
            raise AssertionError(f"unexpected BotFather message: {text}")

    client.send_message = send_message  # type: ignore[method-assign]
    client.click_replies = [
        ("Bot menu", [[FakeButton("Edit Bot")]]),
        ("Edit menu", [[FakeButton("Edit Description Picture")]]),
        ("Please send me a photo.", None),
    ]

    father = BotFatherService(timeout_seconds=0.5)
    message = await father.clear_description_picture(
        FakeService(client), "demo_bot", "Demo Bot"
    )
    assert "removed" in message
    assert client.sent[-1] == "/empty"


async def test_botfather_transfer_bot_flow() -> None:
    client = FakeClient([])
    original_send = client.send_message

    async def send_message(peer: str, text: str) -> None:
        client.sent.append(text)
        if text == "/mybots":
            client.add_bot("Choose a bot:", buttons=[[FakeButton("demo_bot")]])
        elif text == "@target_user":
            client.add_bot(
                "Are you sure? This cannot be undone.",
                buttons=[[FakeButton("Yes, transfer")]],
            )
        else:
            await original_send(peer, text)

    client.send_message = send_message  # type: ignore[method-assign]
    client.click_replies = [
        ("Bot menu", [[FakeButton("Transfer Bot")]]),
        ("Send the username of the user to transfer to", None),
        ("Successfully transferred the bot.", None),
    ]

    father = BotFatherService(timeout_seconds=0.5)
    message = await father.transfer_bot(
        FakeService(client), "demo_bot", "Demo Bot", "@target_user", "2fa-secret"
    )
    assert "Successfully" in message
    assert client.sent[-1] == "@target_user"
    assert client.clicks[-1][3] == "2fa-secret"
    assert client.clicks[0][3] is None
    assert client.clicks[1][3] is None


# ---- Bot API service -----------------------------------------------------


class FakeBot:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def get_me(self) -> Any:
        return SimpleNamespace(id=555, username="demo_bot", first_name="Demo Bot")

    async def set_my_name(self, name: str) -> None:
        self.calls.append(("name", name))

    async def set_my_description(self, description: str) -> None:
        self.calls.append(("description", description))

    async def set_my_short_description(self, short_description: str) -> None:
        self.calls.append(("short_description", short_description))

    async def set_my_profile_photo(self, photo: Any) -> None:
        self.calls.append(("photo", photo))

    async def get_my_description(self) -> Any:
        return SimpleNamespace(description="Bot description")

    async def get_my_short_description(self) -> Any:
        return SimpleNamespace(short_description="Bot about")


async def test_bot_api_service(monkeypatch: Any, tmp_path: Any) -> None:
    bot = FakeBot()

    @asynccontextmanager
    async def fake_bot(_self: BotApiService, token: str) -> Any:
        assert token == TOKEN_ONE
        yield bot

    monkeypatch.setattr(BotApiService, "_bot", fake_bot)
    service = BotApiService(_settings(tmp_path))

    assert await service.get_me(TOKEN_ONE) == {
        "id": 555,
        "username": "demo_bot",
        "name": "Demo Bot",
    }
    await service.set_name(TOKEN_ONE, "New")
    await service.set_description(TOKEN_ONE, "Description")
    await service.set_short_description(TOKEN_ONE, "About")
    await service.set_photo(TOKEN_ONE, b"\xff\xd8\xff\xe0data")
    assert [call[0] for call in bot.calls] == [
        "name",
        "description",
        "short_description",
        "photo",
    ]


async def test_bot_api_get_profile(monkeypatch: Any, tmp_path: Any) -> None:
    bot = FakeBot()

    @asynccontextmanager
    async def fake_bot(_self: BotApiService, token: str) -> Any:
        assert token == TOKEN_ONE
        yield bot

    monkeypatch.setattr(BotApiService, "_bot", fake_bot)
    service = BotApiService(_settings(tmp_path))

    profile = await service.get_profile(TOKEN_ONE)
    assert profile["id"] == 555
    assert profile["username"] == "demo_bot"
    assert profile["name"] == "Demo Bot"
    assert profile["description"] == "Bot description"
    assert profile["description_fetched"] is True
    assert profile["short_description"] == "Bot about"
    assert profile["short_description_fetched"] is True


async def test_bot_api_get_profile_degrades_on_description_error(
    monkeypatch: Any, tmp_path: Any
) -> None:
    class BadDescriptionBot(FakeBot):
        async def get_my_description(self) -> Any:
            raise TelegramBadRequest(SimpleNamespace(), "Bad Request")

    @asynccontextmanager
    async def fake_bot(_self: BotApiService, token: str) -> Any:
        yield BadDescriptionBot()

    monkeypatch.setattr(BotApiService, "_bot", fake_bot)
    service = BotApiService(_settings(tmp_path))

    profile = await service.get_profile(TOKEN_ONE)
    assert profile["name"] == "Demo Bot"
    assert profile["description_fetched"] is False
    assert profile["description"] is None
    assert profile["short_description_fetched"] is True


async def test_bot_api_service_rejects_non_jpeg(tmp_path: Any) -> None:
    service = BotApiService(_settings(tmp_path))
    with pytest.raises(ToolError) as error:
        await service.set_photo(TOKEN_ONE, b"\x89PNG\r\n\x1a\n")
    assert error.value.code == "BOT_PHOTO_INVALID"


async def test_bot_api_service_translates_unauthorized(
    monkeypatch: Any, tmp_path: Any
) -> None:
    class BadBot(FakeBot):
        async def get_me(self) -> Any:
            raise TelegramUnauthorizedError(SimpleNamespace(), "Unauthorized")

    @asynccontextmanager
    async def fake_bot(_self: BotApiService, token: str) -> Any:
        yield BadBot()

    monkeypatch.setattr(BotApiService, "_bot", fake_bot)
    service = BotApiService(_settings(tmp_path))
    with pytest.raises(ToolError) as error:
        await service.get_me(TOKEN_ONE)
    assert error.value.code == "BOT_TOKEN_INVALID"
    assert TOKEN_ONE not in error.value.message


# ---- AccountManager ------------------------------------------------------


class FakeOwnerService:
    def __init__(self, has_2fa: bool = True) -> None:
        self.has_2fa = has_2fa
        self.photo = b"\xff\xd8\xff\xe0photo"

    def status(self) -> dict[str, Any]:
        return {
            "telegram": {
                "status": "authorized",
                "has_2fa": self.has_2fa,
            }
        }

    async def bot_photo(self, username: str) -> bytes:
        assert username == "demo_bot"
        return self.photo

    async def bot_description_picture(self, username: str) -> bytes:
        assert username == "demo_bot"
        return _jpeg(640, 360)


class FakeBotFatherManager:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def create_bot(
        self, service: Any, name: str, username: str
    ) -> dict[str, str]:
        self.calls.append(("create", name, username))
        return {"token": TOKEN_ONE, "username": username}

    async def regenerate_token(
        self, service: Any, username: str, name: str, password: str | None = None
    ) -> str:
        self.calls.append(("regenerate", username, name))
        return TOKEN_TWO

    async def set_description_picture(
        self, service: Any, username: str, name: str, image: bytes
    ) -> str:
        self.calls.append(("description_picture", username, name, image))
        return "落地页图已更新"

    async def clear_description_picture(
        self, service: Any, username: str, name: str
    ) -> str:
        self.calls.append(("clear_description_picture", username, name))
        return "落地页图已移除"

    async def transfer_bot(
        self,
        service: Any,
        username: str,
        name: str,
        target: str,
        password: str,
    ) -> str:
        self.calls.append(("transfer", username, target, password))
        return "Successfully transferred"


class FakeBotApiManager:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def get_me(self, token: str) -> dict[str, Any]:
        return {"id": 555, "username": "demo_bot", "name": "Demo Bot"}

    async def set_name(self, token: str, name: str) -> None:
        self.calls.append(("name", name))

    async def set_description(self, token: str, description: str) -> None:
        self.calls.append(("description", description))

    async def set_short_description(
        self, token: str, short_description: str
    ) -> None:
        self.calls.append(("short_description", short_description))

    async def set_photo(self, token: str, data: bytes) -> None:
        self.calls.append(("photo", data))


async def test_account_manager_bot_lifecycle(tmp_path: Any) -> None:
    manager = AccountManager(_settings(tmp_path))
    await manager._store.init()
    owner = FakeOwnerService()
    father = FakeBotFatherManager()
    api = FakeBotApiManager()
    manager._services["acc"] = owner  # type: ignore[assignment]
    manager._botfather = father  # type: ignore[assignment]
    manager._bot_api = api  # type: ignore[assignment]
    try:
        created = await manager.create_bot("acc", "Demo Bot", "demo_bot")
        assert created["bot_id"] == 555
        assert created["username"] == "demo_bot"
        assert created["token"] == TOKEN_ONE
        assert created["owner_connected"] is True
        bot_row_id = int(created["id"])

        detail = await manager.bot_detail(bot_row_id)
        assert detail["name"] == "Demo Bot"
        assert "token" not in detail
        assert detail["token_set"] is True

        updated = await manager.update_bot(
            bot_row_id,
            name="Renamed",
            description="Description",
            short_description="About",
            photo_data=b"\xff\xd8\xff\xe0photo",
        )
        assert updated["changed"] == [
            "name",
            "description",
            "short_description",
            "photo",
        ]
        assert updated["bot"]["name"] == "Renamed"
        assert updated["bot"]["description"] == "Description"
        assert updated["bot"]["short_description"] == "About"

        assert await manager.reveal_bot_token(bot_row_id) == TOKEN_ONE
        regenerated = await manager.regenerate_bot_token(bot_row_id)
        assert regenerated["token"] == TOKEN_TWO
        assert await manager.reveal_bot_token(bot_row_id) == TOKEN_TWO
        assert await manager.bot_photo(bot_row_id) == owner.photo

        picture = _jpeg(640, 360)
        picture_result = await manager.set_bot_description_picture(
            bot_row_id, picture
        )
        assert picture_result["message"] == "落地页图已更新"
        assert ("description_picture", "demo_bot", "Renamed", picture) in father.calls
        assert await manager.bot_description_picture(bot_row_id) == picture
        cleared = await manager.clear_bot_description_picture(bot_row_id)
        assert cleared["message"] == "落地页图已移除"
        assert ("clear_description_picture", "demo_bot", "Renamed") in father.calls
        with pytest.raises(ToolError) as error:
            await manager.set_bot_description_picture(
                bot_row_id, _jpeg(800, 600)
            )
        assert error.value.code == "BOT_DESCRIPTION_PICTURE_SIZE"

        owner.has_2fa = False
        with pytest.raises(ToolError) as error:
            await manager.transfer_bot(bot_row_id, "@target", "2fa-secret")
        assert error.value.code == "TWOFA_REQUIRED"

        owner.has_2fa = True
        transferred = await manager.transfer_bot(
            bot_row_id, "@target", "2fa-secret"
        )
        assert transferred["bot"]["transferred"] is True
        assert transferred["bot"]["transferred_to_username"] == "target"
        assert ("transfer", "demo_bot", "target", "2fa-secret") in father.calls

        with pytest.raises(ToolError) as error:
            await manager.reveal_bot_token(bot_row_id)
        assert error.value.code == "BOT_TRANSFERRED"
        with pytest.raises(ToolError) as error:
            await manager.update_bot(bot_row_id, name="No")
        assert error.value.code == "BOT_TRANSFERRED"
        with pytest.raises(ToolError) as error:
            await manager.bot_photo(bot_row_id)
        assert error.value.code == "BOT_TRANSFERRED"
        with pytest.raises(ToolError) as error:
            await manager.bot_description_picture(bot_row_id)
        assert error.value.code == "BOT_TRANSFERRED"
    finally:
        await manager._store.close()


class CountingOwnerService(FakeOwnerService):
    def __init__(self, has_2fa: bool = True) -> None:
        super().__init__(has_2fa)
        self.photo_calls = 0
        self.picture_calls = 0

    async def bot_photo(self, username: str) -> bytes:
        self.photo_calls += 1
        return await super().bot_photo(username)

    async def bot_description_picture(self, username: str) -> bytes:
        self.picture_calls += 1
        return await super().bot_description_picture(username)


async def test_manager_bot_media_reads_are_db_first(tmp_path: Any) -> None:
    manager = AccountManager(_settings(tmp_path))
    await manager._store.init()
    owner = CountingOwnerService()
    manager._services["acc"] = owner  # type: ignore[assignment]
    manager._bot_api = FakeBotApiManager()  # type: ignore[assignment]
    bot = await manager._store.save_managed_bot(
        bot_id=555,
        username="demo_bot",
        name="Demo Bot",
        token=TOKEN_ONE,
        owner_session="acc",
    )

    async def ensure_authorized(session_name: str) -> Any:
        return owner

    manager.ensure_authorized = ensure_authorized  # type: ignore[method-assign]
    try:
        bot_row_id = int(bot["id"])
        first = await manager.bot_photo(bot_row_id)
        second = await manager.bot_photo(bot_row_id)
        assert first == second == b"\xff\xd8\xff\xe0photo"
        assert owner.photo_calls == 1

        picture = _jpeg(640, 360)
        assert (
            await manager.bot_description_picture(bot_row_id) == picture
        )
        assert (
            await manager.bot_description_picture(bot_row_id) == picture
        )
        assert owner.picture_calls == 1

        detail = await manager.bot_detail(bot_row_id)
        assert detail["avatar_available"] is True
        assert detail["description_picture_available"] is True
    finally:
        await manager._store.close()


async def test_manager_refresh_bot_updates_text_and_photos(
    tmp_path: Any,
) -> None:
    manager = AccountManager(_settings(tmp_path))
    await manager._store.init()
    owner = CountingOwnerService()
    manager._services["acc"] = owner  # type: ignore[assignment]

    class ChangedApi:
        async def get_me(self, token: str) -> dict[str, Any]:
            assert token == TOKEN_ONE
            return {"id": 555, "username": "demo_bot", "name": "New Bot"}

    manager._bot_api = ChangedApi()  # type: ignore[assignment]
    bot = await manager._store.save_managed_bot(
        bot_id=555,
        username="demo_bot",
        name="Demo Bot",
        token=TOKEN_ONE,
        owner_session="acc",
    )

    async def ensure_authorized(session_name: str) -> Any:
        return owner

    manager.ensure_authorized = ensure_authorized  # type: ignore[method-assign]
    try:
        result = await manager.refresh_bot(int(bot["id"]))
        assert result["bot"]["name"] == "New Bot"
        assert result["bot"]["avatar_available"] is True
        assert result["bot"]["description_picture_available"] is True
        assert result["warnings"] == []
        assert owner.photo_calls == 1
        assert owner.picture_calls == 1
    finally:
        await manager._store.close()


async def test_manager_refresh_bot_text_survives_disconnected_owner(
    tmp_path: Any,
) -> None:
    manager = AccountManager(_settings(tmp_path))
    await manager._store.init()

    class ChangedApi:
        async def get_me(self, token: str) -> dict[str, Any]:
            return {"id": 555, "username": "demo_bot", "name": "New Bot"}

    manager._bot_api = ChangedApi()  # type: ignore[assignment]
    bot = await manager._store.save_managed_bot(
        bot_id=555,
        username="demo_bot",
        name="Demo Bot",
        token=TOKEN_ONE,
        owner_session="acc",
    )

    async def ensure_authorized(session_name: str) -> Any:
        raise ToolError(
            "OWNER_NOT_CONNECTED", "所有者账号未连接", status=409
        )

    manager.ensure_authorized = ensure_authorized  # type: ignore[method-assign]
    try:
        result = await manager.refresh_bot(int(bot["id"]))
        assert result["bot"]["name"] == "New Bot"
        assert result["warnings"]
    finally:
        await manager._store.close()


# ---- paginated /mybots discovery ----------------------------------------


TOKEN_THREE = "555555555:abcdefghijklmnopqrstuvwxyzABCDEFGHIJ"


class PagedBotFatherClient:
    def __init__(self) -> None:
        self.bots = [
            ("Demo One", "demo_one_bot", TOKEN_ONE),
            ("Demo Two", "demo_two_bot", TOKEN_TWO),
            ("Demo Three", "demo_three_bot", TOKEN_THREE),
        ]
        self.pages = [
            [bot[0] for bot in self.bots[:2]],
            [bot[0] for bot in self.bots[2:]],
        ]
        self.messages: list[PagedMessage] = []
        self.sent: list[str] = []
        self._next_id = 1
        self.add("list", 0)

    def add(
        self, kind: str, page: int = 0, label: str = ""
    ) -> PagedMessage:
        message = PagedMessage(self, self._next_id, kind, page, label)
        self._next_id += 1
        self.messages.append(message)
        return message

    async def get_messages(self, peer: str, limit: int = 10) -> list[Any]:
        return list(self.messages)

    async def send_message(self, peer: str, text: str) -> None:
        self.sent.append(text)
        if text == "/mybots":
            self.add("list", 0)
            return
        raise AssertionError(f"unexpected BotFather message: {text}")

    def token_for(self, label: str) -> str:
        for name, _username, token in self.bots:
            if name == label:
                return token
        raise AssertionError(f"unknown label: {label}")

    def handle_click(self, message: PagedMessage, text: str) -> None:
        if message.kind == "list":
            if text == ">>":
                self.add("list", message.page + 1)
            elif text == "<<":
                self.add("list", message.page - 1)
            else:
                self.add("menu", message.page, text)
        elif message.kind == "menu":
            if text == "API Token":
                self.add("token", message.page, message.label)
            elif text == "Bot Settings":
                self.add("settings", message.page, message.label)
        elif message.kind == "settings" and text == "API Token":
            self.add("token", message.page, message.label)


class PagedMessage:
    def __init__(
        self,
        client: PagedBotFatherClient,
        message_id: int,
        kind: str,
        page: int,
        label: str,
    ) -> None:
        self.client = client
        self.id = message_id
        self.kind = kind
        self.page = page
        self.label = label
        self.out = False
        self.buttons = self._buttons()
        self.raw_text = self._text()

    def _buttons(self) -> list[list[FakeButton]]:
        if self.kind == "list":
            labels = self.client.pages[self.page]
            rows = [
                [FakeButton(label) for label in labels[index : index + 2]]
                for index in range(0, len(labels), 2)
            ]
            nav: list[FakeButton] = []
            if self.page > 0:
                nav.append(FakeButton("<<"))
            if self.page < len(self.client.pages) - 1:
                nav.append(FakeButton(">>"))
            if nav:
                rows.append(nav)
            return rows
        if self.kind == "menu":
            return [[FakeButton("API Token")], [FakeButton("Bot Settings")]]
        if self.kind == "settings":
            return [[FakeButton("API Token")]]
        return None  # type: ignore[return-value]

    def _text(self) -> str:
        if self.kind == "list":
            return "Choose a bot from the list below:"
        if self.kind == "menu":
            username = next(
                username
                for name, username, _token in self.client.bots
                if name == self.label
            )
            return f"Alright, here is what I can do with @{username}:"
        if self.kind == "settings":
            return "Bot Settings"
        return f"Use this token to access the HTTP API: {self.client.token_for(self.label)}"

    async def click(
        self, i: int, j: int, password: str | None = None
    ) -> None:
        self.client.handle_click(self, self.buttons[i][j].text)


async def test_botfather_lists_paginated_mybots() -> None:
    client = PagedBotFatherClient()
    father = BotFatherService(timeout_seconds=0.5)
    results = await father.list_owned_bots(FakeService(client))  # type: ignore[arg-type]
    assert [item["label"] for item in results] == [
        "Demo One",
        "Demo Two",
        "Demo Three",
    ]
    assert [item["token"] for item in results] == [
        TOKEN_ONE,
        TOKEN_TWO,
        TOKEN_THREE,
    ]
    assert client.sent.count("/mybots") >= 4


async def test_account_manager_sync_imports_botfather_bots(
    tmp_path: Any,
) -> None:
    manager = AccountManager(_settings(tmp_path))
    await manager._store.init()
    owner = FakeOwnerService()
    await manager._store.upsert_account(
        "acc",
        {"id": 1, "username": "owner", "first_name": "Owner"},
    )

    class SyncFather:
        async def list_owned_bots(self, service: Any) -> list[dict[str, Any]]:
            return [
                {"label": "Demo One", "token": TOKEN_ONE},
                {"label": "Demo Two", "token": TOKEN_TWO},
            ]

    class SyncApi:
        async def get_me(self, token: str) -> dict[str, Any]:
            if token == TOKEN_ONE:
                return {"id": 111, "username": "demo_one_bot", "name": "Demo One"}
            return {"id": 222, "username": "demo_two_bot", "name": "Demo Two"}

    async def ensure_authorized(session_name: str) -> Any:
        assert session_name == "acc"
        return owner

    manager.ensure_authorized = ensure_authorized  # type: ignore[method-assign]
    manager._botfather = SyncFather()  # type: ignore[assignment]
    manager._bot_api = SyncApi()  # type: ignore[assignment]
    try:
        result = await manager.sync_bots()
        assert result["synced"] == 2
        assert result["skipped"] == 0
        assert result["errors"] == []
        bots = await manager._store.list_managed_bots()
        assert {bot["username"] for bot in bots} == {
            "demo_one_bot",
            "demo_two_bot",
        }
        assert all(bot["owner_session"] == "acc" for bot in bots)
    finally:
        await manager._store.close()
