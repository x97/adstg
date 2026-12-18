from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.channel_tool.ads_api import AdsApiClient
from app.channel_tool.ads_service import (
    AdsService,
    build_user_target_payload,
    normalize_user_target,
    parse_target_bots,
    parse_target_channels,
)
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.channel_tool.web import create_app
from app.config import Settings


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


def _settings(tmp_path: Any) -> Settings:
    return Settings(
        _env_file=None,
        channel_tool_password="test-password",
        channel_tool_session_dir=str(tmp_path / "sessions"),
        channel_tool_db_path=str(tmp_path / "channel_tool.db"),
        channel_tool_auto_connect=False,
        admin_enable_scheduler=False,
    )


# ---- AdsApiClient --------------------------------------------------------


def _client(handler: Any) -> AdsApiClient:
    return AdsApiClient(
        base_url="https://ads.example.test",
        transport=httpx.MockTransport(handler),
    )


async def test_ads_api_client_auth_and_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer good-token"
        return httpx.Response(200, json={"ok": True, "result": {"account_id": "a1"}})

    client = _client(handler)
    try:
        assert await client.get_current_account("good-token") == {"account_id": "a1"}
    finally:
        await client.close()

    def invalid(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": False, "error": "ACCESS_TOKEN_INVALID"})

    client = _client(invalid)
    try:
        with pytest.raises(ToolError) as error:
            await client.get_current_account("bad-token")
        assert error.value.code == "ADS_TOKEN_INVALID"
        assert "bad-token" not in error.value.message
    finally:
        await client.close()


async def test_ads_api_client_paginates_ads_and_accounts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content or b"{}")
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getRelatedAccountsList":
            offset = int(payload.get("offset") or 0)
            accounts = [
                {"account_id": "a1"},
                {"account_id": "a2"},
            ]
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"total_count": 2, "accounts": accounts[offset:]},
                },
            )
        if method == "getAdsList":
            offset = payload.get("offset")
            if offset is None:
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "result": {
                            "ads": [{"ad_id": 1}],
                            "next_offset": "page-2",
                        },
                    },
                )
            return httpx.Response(
                200,
                json={"ok": True, "result": {"ads": [{"ad_id": 2}]}},
            )
        return httpx.Response(200, json={"ok": False, "error": "UNKNOWN"})

    client = _client(handler)
    try:
        accounts = await client.get_related_accounts("token")
        assert [item["account_id"] for item in accounts] == ["a1", "a2"]
        ads, truncated = await client.get_ads("token", "a1")
        assert [item["ad_id"] for item in ads] == [1, 2]
        assert truncated is False
    finally:
        await client.close()


async def test_ads_api_client_rate_limit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"ok": False, "error": "RATE_LIMIT", "retry_after": 12},
        )

    client = _client(handler)
    try:
        with pytest.raises(ToolError) as error:
            await client.get_current_account("token")
        assert error.value.code == "ADS_RATE_LIMITED"
        assert error.value.wait_seconds == 12
    finally:
        await client.close()


async def test_ads_api_client_resolves_channel_and_photo() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/getTargetChannel":
            payload = json.loads(request.content)
            assert payload == {"channel_id": "@telegram"}
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "channel_id": -1001005640892,
                        "title": "Telegram News",
                        "username": "telegram",
                        "photo_url": "https://t.me/i/userpic/320/abc.svg",
                    },
                },
            )
        if request.url.host == "t.me":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://cdn1.telesco.pe/file/avatar.jpg"
                },
            )
        if request.url.host == "cdn1.telesco.pe":
            return httpx.Response(
                200,
                content=b"jpeg-bytes",
                headers={"content-type": "image/jpeg"},
            )
        if request.url.host == "ads.telegram.org":
            return httpx.Response(
                200,
                content=b"ad-jpeg-bytes",
                headers={"content-type": "image/jpeg"},
            )
        return httpx.Response(404)

    client = _client(handler)
    try:
        channel = await client.get_target_channel("token", "@telegram")
        assert channel["title"] == "Telegram News"
        assert channel["channel_id"] == -1001005640892
        photo, media_type = await client.fetch_channel_photo(
            "https://t.me/i/userpic/320/abc.svg"
        )
        assert photo == b"jpeg-bytes"
        assert media_type == "image/jpeg"
        with pytest.raises(ToolError):
            await client.fetch_channel_photo("https://example.com/avatar.jpg")
        ad_photo, ad_type = await client.fetch_ad_photo(
            "https://ads.telegram.org/file/creative.jpg"
        )
        assert ad_photo == b"ad-jpeg-bytes"
        assert ad_type == "image/jpeg"
        with pytest.raises(ToolError):
            await client.fetch_ad_photo("https://example.com/ad.jpg")
    finally:
        await client.close()


async def test_ads_api_client_delete_and_budget_methods() -> None:
    requests: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append((request.url.path, payload))
        if request.url.path == "/getAdsById":
            assert payload["ad_ids"] == [5]
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {"ad_id": 5, "status": "in_review", "remaining_budget": 3}
                    ],
                },
            )
        if request.url.path == "/decreaseAdBudget":
            assert payload["amount"] == 3
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"ad_id": 5, "remaining_budget": 0},
                },
            )
        if request.url.path == "/increaseAdBudget":
            assert payload["amount"] == 4.5
            assert payload["idempotency_key"] == "key-1"
            assert payload["return_target"] is False
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "ad_id": 5,
                        "status": "active",
                        "remaining_budget": 7.5,
                    },
                },
            )
        if request.url.path == "/editAd":
            assert payload["title"] == "新标题"
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"ad_id": 5, "title": "新标题"},
                },
            )
        if request.url.path == "/deleteAd":
            assert payload["ad_id"] == 5
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(404)

    client = _client(handler)
    try:
        raw = await client.get_ad_by_id("token", "acc", 5)
        assert raw is not None
        assert raw["remaining_budget"] == 3
        await client.decrease_ad_budget("token", "acc", 5, 3)
        increased = await client.increase_ad_budget(
            "token", "acc", 5, 4.5, idempotency_key="key-1"
        )
        assert increased["status"] == "active"
        edited = await client.edit_ad_title(
            "token", "acc", 5, "新标题"
        )
        assert edited["title"] == "新标题"
        assert await client.delete_ad("token", "acc", 5) is True
        assert [path for path, _ in requests] == [
            "/getAdsById",
            "/decreaseAdBudget",
            "/increaseAdBudget",
            "/editAd",
            "/deleteAd",
        ]
    finally:
        await client.close()


async def test_ads_api_client_pauses_and_resumes_with_edit_ad() -> None:
    requests: list[str] = []
    paused_values: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        payload = json.loads(request.content)
        paused_values.append(payload.get("is_paused"))
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {"ad_id": 5, "status": "active"},
            },
        )

    client = _client(handler)
    try:
        await client.pause_ad("token", "acc", 5)
        await client.resume_ad("token", "acc", 5)
        assert requests == ["/editAd", "/editAd"]
        assert paused_values == [True, False]
    finally:
        await client.close()


async def test_ads_api_client_preserves_channel_error_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"ok": False, "error": "CHANNEL_TOO_SMALL"}
        )

    client = _client(handler)
    try:
        with pytest.raises(ToolError) as error:
            await client.get_target_channel("token", "@small")
        assert error.value.code == "ADS_API_ERROR"
        assert error.value.details == {"api_code": "CHANNEL_TOO_SMALL"}
    finally:
        await client.close()


async def test_ads_api_client_upload_and_create_ad() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "uploadAdPhoto":
            assert "multipart/form-data" in request.headers["content-type"]
            return httpx.Response(
                200, json={"ok": True, "result": {"photo_id": "photo-1"}}
            )
        if method == "createAd":
            payload = json.loads(request.content)
            assert payload["target"] == {
                "type": "channels",
                "channel_ids": ["@one", "@two"],
            }
            assert payload["photo_id"] == "photo-1"
            assert payload["placement"] == "channel_post"
            assert payload["show_userpic"] is True
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"ad_id": 42, "title": "Ad", "status": "in_review"},
                },
            )
        return httpx.Response(200, json={"ok": False, "error": "UNKNOWN"})

    client = _client(handler)
    try:
        photo = await client.upload_ad_photo(
            "token", "acc", _jpeg(640, 360), image_type="jpeg"
        )
        assert photo["photo_id"] == "photo-1"
        ad = await client.create_channel_ad(
            "token",
            "acc",
            title="Ad",
            text="Text",
            promote_url="https://t.me/one",
            cpm=1.5,
            channel_ids=["@one", "@two"],
            initial_budget=10,
            photo_id="photo-1",
            show_userpic=True,
        )
        assert ad["ad_id"] == 42
    finally:
        await client.close()


async def test_ads_api_client_creates_user_target_ad() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "createAd":
            payload = json.loads(request.content)
            assert payload["target"] == {
                "type": "users",
                "country_codes": ["CN"],
                "topic_ids": [1, 2],
                "exclude_channel_ids": ["@bad_channel"],
                "device": "ios",
                "exclude_political_channels": True,
            }
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"ad_id": 43, "title": "Users Ad", "status": "ready_for_review"},
                },
            )
        return httpx.Response(200, json={"ok": False, "error": "UNKNOWN"})

    client = _client(handler)
    try:
        ad = await client.create_channel_ad(
            "token",
            "acc",
            title="Users Ad",
            text="Text",
            promote_url="https://t.me/one",
            cpm=1.5,
            initial_budget=10,
            target={
                "type": "users",
                "country_codes": ["CN"],
                "topic_ids": [1, 2],
                "exclude_channel_ids": ["@bad_channel"],
                "device": "ios",
                "exclude_political_channels": True,
            },
        )
        assert ad["ad_id"] == 43
    finally:
        await client.close()


async def test_ads_api_client_creates_bot_target_ad() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "createAd":
            payload = json.loads(request.content)
            assert payload["target"] == {
                "type": "bots",
                "bot_ids": ["@BotFather"],
            }
            assert payload["placement"] == "bot_banner"
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "ad_id": 44,
                        "title": "Bot Ad",
                        "status": "ready_for_review",
                    },
                },
            )
        if method == "getTargetBot":
            payload = json.loads(request.content)
            assert payload["bot_id"] == "@BotFather"
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "bot_id": 93372553,
                        "title": "BotFather",
                        "username": "BotFather",
                        "photo_url": "",
                    },
                },
            )
        return httpx.Response(200, json={"ok": False, "error": "UNKNOWN"})

    client = _client(handler)
    try:
        bot = await client.get_target_bot("token", "@BotFather")
        assert bot["bot_id"] == 93372553
        ad = await client.create_channel_ad(
            "token",
            "acc",
            title="Bot Ad",
            text="Text",
            promote_url="https://t.me/one",
            cpm=1.5,
            initial_budget=10,
            target={"type": "bots", "bot_ids": ["@BotFather"]},
            placement="bot_banner",
        )
        assert ad["ad_id"] == 44
    finally:
        await client.close()


async def test_ads_api_client_fetches_target_metadata() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getTargetLanguagesList":
            return httpx.Response(
                200,
                json={"ok": True, "result": [{"language_code": "en", "name": "English"}]},
            )
        if method == "getTargetTopicsList":
            return httpx.Response(
                200,
                json={"ok": True, "result": [{"topic_id": 1, "name": "Art & Design"}]},
            )
        if method == "getTargetCountriesList":
            return httpx.Response(
                200,
                json={"ok": True, "result": [{"country_code": "CN", "name": "China"}]},
            )
        if method == "getTargetLocationsList":
            payload = json.loads(request.content)
            assert payload["country_code"] == "CN"
            assert payload["query"] == "Bei"
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "total_count": 1,
                        "locations": [
                            {
                                "location_id": 2038349,
                                "name": "Beijing",
                                "country_code": "CN",
                            }
                        ],
                    },
                },
            )
        if method == "getTargetLocationsById":
            payload = json.loads(request.content)
            assert payload["location_ids"] == [2038349]
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {
                            "location_id": 2038349,
                            "name": "Beijing",
                            "country_code": "CN",
                        }
                    ],
                },
            )
        if method == "getTargetChannel":
            payload = json.loads(request.content)
            assert payload["for_excluding"] is True
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "channel_id": -1001,
                        "title": "Bad",
                        "username": "bad_channel",
                        "photo_url": "",
                    },
                },
            )
        return httpx.Response(200, json={"ok": False, "error": "UNKNOWN"})

    client = _client(handler)
    try:
        languages = await client.get_target_languages_list("token")
        assert languages[0]["language_code"] == "en"
        topics = await client.get_target_topics_list("token")
        assert topics[0]["topic_id"] == 1
        countries = await client.get_target_countries_list("token")
        assert countries[0]["country_code"] == "CN"
        locations = await client.get_target_locations(
            "token", country_code="CN", query="Bei", limit=5
        )
        assert locations["locations"][0]["location_id"] == 2038349
        by_id = await client.get_target_locations_by_id("token", [2038349])
        assert by_id[0]["name"] == "Beijing"
        channel = await client.get_target_channel(
            "token", "@bad_channel", for_excluding=True
        )
        assert channel["channel_id"] == -1001
    finally:
        await client.close()


def test_normalize_user_target_and_payload() -> None:
    config = normalize_user_target(
        {
            "country_codes": ["cn", "CN"],
            "language_codes": ["en"],
            "topic_ids": [1, 2],
            "exclude_topic_ids": [3],
            "channel_ids": ["@alpha", "https://t.me/beta"],
            "exclude_channel_ids": ["@gamma"],
            "device": "IOS",
            "political_channels_only": True,
        }
    )
    assert config["country_codes"] == ["CN"]
    assert config["topic_ids"] == [1, 2]
    assert config["channel_ids"] == ["@alpha", "@beta"]
    assert config["device"] == "ios"
    payload = build_user_target_payload(config)
    assert payload["type"] == "users"
    assert payload["country_codes"] == ["CN"]
    assert payload["device"] == "ios"
    assert payload["political_channels_only"] is True

    with pytest.raises(ToolError):
        normalize_user_target({"country_codes": []})
    with pytest.raises(ToolError):
        normalize_user_target(
            {"country_codes": ["CN"], "topic_ids": [1], "exclude_topic_ids": [1]}
        )
    with pytest.raises(ToolError):
        normalize_user_target(
            {
                "country_codes": ["CN"],
                "channel_ids": ["@alpha"],
                "exclude_channel_ids": ["@alpha"],
            }
        )
    with pytest.raises(ToolError):
        normalize_user_target(
            {"country_codes": ["CN", "US"], "location_ids": [1]}
        )
    with pytest.raises(ToolError):
        normalize_user_target(
            {
                "country_codes": ["CN"],
                "political_channels_only": True,
                "exclude_political_channels": True,
            }
        )


def test_normalize_user_target_limits_audience_channels_to_twenty() -> None:
    channels = [f"@audience_{index:02d}" for index in range(20)]
    config = normalize_user_target(
        {"country_codes": ["CN"], "channel_ids": channels}
    )
    assert len(config["channel_ids"]) == 20
    with pytest.raises(ToolError) as error:
        normalize_user_target(
            {
                "country_codes": ["CN"],
                "channel_ids": channels + ["@audience_20"],
            }
        )
    assert error.value.code == "PORTAL_TARGET_LIMIT"
    with pytest.raises(ToolError) as error:
        normalize_user_target(
            {
                "country_codes": ["CN"],
                "channel_ids": channels[:15],
                "exclude_channel_ids": channels[15:] + ["@audience_20"],
            }
        )
    assert error.value.code == "PORTAL_TARGET_LIMIT"


def test_target_channels_and_bots_are_limited_to_twenty() -> None:
    channels = "\n".join(f"@channel_{index:02d}" for index in range(20))
    assert len(parse_target_channels(channels)) == 20
    with pytest.raises(ToolError):
        parse_target_channels(channels + "\n@channel_20")

    bots = "\n".join(f"@bot_{index:02d}" for index in range(20))
    assert len(parse_target_bots(bots)) == 20
    with pytest.raises(ToolError):
        parse_target_bots(bots + "\n@bot_20")


def test_parse_target_channels_supports_custom_limit() -> None:
    channels = "\n".join(f"@channel_{index:03d}" for index in range(100))
    assert len(parse_target_channels(channels, max_count=100)) == 100
    with pytest.raises(ToolError) as error:
        parse_target_channels(
            channels + "\n@channel_100", max_count=100
        )
    assert error.value.code == "ADS_CHANNEL_LIMIT"


def test_parse_target_channels() -> None:
    links = (
        "https://t.me/one_channel\n"
        "t.me/two_channel/123\n"
        "@three_channel, https://telegram.me/four_channel?x=1"
    )
    assert parse_target_channels(links) == [
        "@one_channel",
        "@two_channel",
        "@three_channel",
        "@four_channel",
    ]
    with pytest.raises(ToolError):
        parse_target_channels("https://t.me/+privateInvite")
    with pytest.raises(ToolError):
        parse_target_channels("")


# ---- AdsService ----------------------------------------------------------


class FakeAdsApi:
    def __init__(self) -> None:
        self.current = {
            "main": {
                "account_id": "acc-main",
                "title": "Main",
                "currency": "EUR",
                "remaining_budget": 40,
            },
            "second": {
                "account_id": "acc-two",
                "title": "Second",
                "currency": "EUR",
                "remaining_budget": 8,
            },
        }
        self.related = {
            "main": [
                {
                    "account_id": "acc-related",
                    "title": "Related",
                    "currency": "EUR",
                    "remaining_budget": 2,
                }
            ],
            "second": [],
        }
        self.ads = {
            "acc-main": [
                {
                    "ad_id": 10,
                    "title": "Main ad",
                    "status": "active",
                    "views": 100,
                    "clicks": 5,
                    "spent_budget": 2.5,
                    "remaining_budget": 10,
                    "photo": {
                        "photo_id": "photo-1",
                        "photo_url": "https://ads.telegram.org/file/ad.jpg",
                    },
                },
                {
                    "ad_id": 11,
                    "title": "Declined ad",
                    "status": "declined",
                    "views": 10,
                    "decline_reason": {
                        "text": "Policy",
                        "description_html": "<b>Please fix</b> the link.",
                    },
                },
            ],
            "acc-related": [
                {
                    "ad_id": 20,
                    "title": "Related ad",
                    "status": "in_review",
                    "views": 30,
                    "remaining_budget": 5,
                }
            ],
            "acc-two": [
                {
                    "ad_id": 30,
                    "title": "Second ad",
                    "status": "ready_for_review",
                }
            ],
        }
        self.calls: list[tuple[Any, ...]] = []
        self.channels = {
            "@big_channel": {
                "channel_id": -1001234567890,
                "title": "Big Channel",
                "username": "big_channel",
                "photo_url": "https://t.me/i/userpic/320/big.svg",
            },
            "@promoted_channel": {
                "channel_id": -1001234567891,
                "title": "Promoted Channel",
                "username": "promoted_channel",
                "photo_url": "https://t.me/i/userpic/320/promoted.svg",
            },
        }

    async def get_current_account(self, token: str) -> dict[str, Any]:
        self.calls.append(("current", token))
        if token == "bad-token":
            raise ToolError("ADS_TOKEN_INVALID", "token invalid", status=401)
        return self.current[token]

    async def get_related_accounts(self, token: str) -> list[dict[str, Any]]:
        return list(self.related.get(token, []))

    async def get_ads(
        self, token: str, account_id: str
    ) -> tuple[list[dict[str, Any]], bool]:
        return list(self.ads.get(account_id, [])), False

    async def get_target_channel(
        self, token: str, channel: str
    ) -> dict[str, Any]:
        self.calls.append(("target_channel", token, channel))
        if channel == "@small_channel":
            raise ToolError(
                "ADS_API_ERROR",
                "Telegram Ads API 返回错误：CHANNEL_TOO_SMALL",
                details={"api_code": "CHANNEL_TOO_SMALL"},
            )
        return dict(self.channels[channel])

    async def upload_ad_photo(
        self,
        token: str,
        account_id: str,
        data: bytes,
        *,
        image_type: str = "jpeg",
    ) -> dict[str, Any]:
        self.calls.append(("upload_photo", account_id, len(data), image_type))
        return {"photo_id": "photo-1"}

    async def create_channel_ad(
        self,
        token: str,
        account_id: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.calls.append(("create", account_id, kwargs))
        return {
            "ad_id": 99,
            "title": kwargs["title"],
            "status": "ready_for_review",
            "views": 0,
        }

    async def pause_ad(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        self.calls.append(("pause", token, account_id, ad_id))
        return {
            "ad_id": ad_id,
            "title": "Paused",
            "status": "stopped",
            "is_paused": True,
        }

    async def resume_ad(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        return {"ad_id": ad_id, "title": "Resumed", "status": "active"}

    async def submit_ad_for_review(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        self.calls.append(("submit", account_id, ad_id))
        return {"ad_id": ad_id, "title": "Submitted", "status": "in_review"}

    async def edit_ad_title(
        self, token: str, account_id: str, ad_id: int, title: str
    ) -> dict[str, Any]:
        self.calls.append(("edit_title", account_id, ad_id, title))
        return {"ad_id": ad_id, "title": title, "status": "in_review"}

    async def edit_ad(
        self,
        token: str,
        account_id: str,
        ad_id: int,
        *,
        title: str | None = None,
        text: str | None = None,
        promote_url: str | None = None,
        cpm: float | None = None,
        impression_frequency: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "edit",
                account_id,
                ad_id,
                title,
                text,
                promote_url,
                cpm,
                impression_frequency,
            )
        )
        return {
            "ad_id": ad_id,
            "title": title or "Edited",
            "text": text or "",
            "promote_url": promote_url or "",
            "cpm": cpm or 0,
            "status": "ready_for_review",
        }

    async def get_ad_by_id(
        self, token: str, account_id: str, ad_id: int
    ) -> dict[str, Any] | None:
        self.calls.append(("get_ad", account_id, ad_id))
        for ad in self.ads.get(account_id, []):
            if ad.get("ad_id") == ad_id:
                return dict(ad)
        return None

    async def decrease_ad_budget(
        self, token: str, account_id: str, ad_id: int, amount: float
    ) -> dict[str, Any]:
        self.calls.append(("decrease_budget", account_id, ad_id, amount))
        return {"ad_id": ad_id, "remaining_budget": 0}

    async def delete_ad(
        self, token: str, account_id: str, ad_id: int
    ) -> bool:
        self.calls.append(("delete", account_id, ad_id))
        return True

    async def get_target_languages_list(
        self, token: str
    ) -> list[dict[str, Any]]:
        return [
            {"language_code": "en", "name": "English"},
            {"language_code": "zh-hant", "name": "Chinese (Traditional)"},
            {"language_code": "zh-hans", "name": "Chinese (Simplified)"},
        ]

    async def get_target_topics_list(
        self, token: str
    ) -> list[dict[str, Any]]:
        return [
            {"topic_id": 2, "name": "Business"},
            {"topic_id": 1, "name": "Art & Design"},
        ]

    async def get_target_countries_list(
        self, token: str
    ) -> list[dict[str, Any]]:
        return [
            {"country_code": "US", "name": "United States"},
            {"country_code": "CN", "name": "China"},
            {"country_code": "DE", "name": "Germany"},
        ]

    async def get_target_locations(
        self,
        token: str,
        *,
        country_code: str,
        query: str,
        offset: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        return {
            "total_count": 1,
            "locations": [
                {
                    "location_id": 2038349,
                    "name": "Beijing",
                    "country_code": country_code,
                }
            ],
        }

    async def get_target_locations_by_id(
        self, token: str, location_ids: list[int]
    ) -> list[dict[str, Any]]:
        return [
            {
                "location_id": location_id,
                "name": "Beijing",
                "country_code": "CN",
            }
            for location_id in location_ids
        ]

    async def get_target_bot(
        self, token: str, bot: str
    ) -> dict[str, Any]:
        if bot.lower() != "@botfather":
            raise ToolError(
                "ADS_API_ERROR",
                "Telegram Ads API 返回错误：BOT_NOT_FOUND",
                details={"api_code": "BOT_NOT_FOUND"},
            )
        return {
            "bot_id": 93372553,
            "title": "BotFather",
            "username": "BotFather",
            "photo_url": "",
        }

    async def close(self) -> None:
        return None


async def test_ads_service_target_options_put_china_and_chinese_first(
    tmp_path: Any,
) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = FakeAdsApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    try:
        await service.add_token("main", "Main token")
        options = await service.target_options()
        assert options["countries"][0] == {"code": "CN", "name": "China"}
        assert [item["code"] for item in options["languages"][:2]] == [
            "zh-hans",
            "zh-hant",
        ]
        locations = await service.search_target_locations("CN", "Bei")
        assert locations["locations"][0]["name"] == "Beijing"
        config = await service.prepare_user_target(
            {
                "country_codes": ["CN"],
                "location_ids": [2038349],
                "language_codes": ["zh-hans"],
                "topic_ids": [1],
                "channel_ids": ["@telegram"],
                "device": "ios",
            }
        )
        assert config["locations"][0]["name"] == "Beijing"
        assert config["labels"]["countries"][0]["name"] == "China"
        assert config["labels"]["languages"][0]["code"] == "zh-hans"
    finally:
        await service.close()
        await store.close()


async def test_ads_service_bot_target(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = FakeAdsApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    try:
        await service.add_token("main", "Main token")
        resolved = await service.resolve_bots(
            "acc-main", bot_links="https://t.me/BotFather"
        )
        assert resolved["targets"][0]["username"] == "BotFather"
        assert resolved["targets"][0]["bot_id"] == 93372553
        assert resolved["target_errors"] == []

        prepared = await service.prepare_bot_target(
            {"bot_ids": ["https://t.me/BotFather"]}
        )
        assert prepared["bot_ids"] == ["@BotFather"]
        assert prepared["bots"][0]["title"] == "BotFather"

        result = await service.create_ad(
            "acc-main",
            title="Bot ad",
            text="Hello",
            promote_url="https://t.me/one_channel",
            cpm=2.5,
            initial_budget=10,
            target_type="bots",
            target_config=prepared,
            submit_for_review=True,
        )
        assert result["ad_id"] == 99
        create_call = [call for call in api.calls if call[0] == "create"][-1]
        assert create_call[2]["target"] == {
            "type": "bots",
            "bot_ids": ["@BotFather"],
        }
        assert create_call[2]["placement"] == "bot_banner"

        with pytest.raises(ToolError):
            await service.prepare_bot_target({"bot_ids": ["@missing_bot"]})
    finally:
        await service.close()
        await store.close()


async def test_ads_service_tokens_accounts_and_overview(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = FakeAdsApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    try:
        token = await service.add_token("main", "Main token")
        second = await service.add_token("second", "Second token")
        assert token["account_id"] == "acc-main"
        assert "token" not in token
        tokens = await service.list_tokens()
        assert {item["label"] for item in tokens} == {"Main token", "Second token"}
        assert all("token" not in item for item in tokens)

        api.current["updated"] = {
            "account_id": "acc-two",
            "title": "Updated",
            "currency": "EUR",
            "remaining_budget": 8,
        }
        updated = await service.update_token(
            int(second["id"]), "updated", "Updated token"
        )
        assert updated["label"] == "Updated token"
        assert updated["account_id"] == "acc-two"
        stored = await store.get_ads_token(int(second["id"]))
        assert stored is not None
        assert stored["token"] == "updated"
        renamed = await service.update_token(
            int(second["id"]), "", "Renamed token"
        )
        assert renamed["label"] == "Renamed token"
        stored = await store.get_ads_token(int(second["id"]))
        assert stored is not None
        assert stored["token"] == "updated"
        with pytest.raises(ToolError) as error:
            await service.update_token(int(second["id"]), "bad-token", "")
        assert error.value.code == "ADS_TOKEN_INVALID"

        overview = await service.overview()
        assert overview["summary"]["account_count"] == 3
        assert overview["summary"]["selected_account_count"] == 3
        assert overview["summary"]["ad_count"] == 4
        assert overview["summary"]["review_count"] == 3
        assert overview["summary"]["views"] == 140
        assert overview["summary"]["spent_by_currency"]["EUR"] == 2.5
        assert overview["summary"]["balance_by_currency"]["EUR"] == 50
        active = [ad for ad in overview["ads"] if ad["status"] == "active"][0]
        assert active["photo"]["photo_url"] == "https://ads.telegram.org/file/ad.jpg"
        declined = [ad for ad in overview["ads"] if ad["status"] == "declined"][0]
        assert declined["decline_reason"]["description"] == "Please fix the link."
        assert all("token" not in account for account in overview["accounts"])

        filtered = await service.overview(account_ids={"acc-two"})
        assert filtered["summary"]["selected_account_count"] == 1
        assert [ad["ad_id"] for ad in filtered["ads"]] == [30]

        paused = await service.ad_action("acc-main", 10, "pause")
        assert paused["is_paused"] is True
        assert ("pause", "main", "acc-main", 10) in api.calls

        edited = await service.edit_ad_title("acc-related", 20, "新标题")
        assert edited["title"] == "新标题"
        assert ("edit_title", "acc-related", 20, "新标题") in api.calls

        full_edit = await service.edit_ad(
            "acc-related",
            20,
            title="新标题 2",
            text="新的广告文案",
            promote_url="https://t.me/yeyousz",
            cpm=3,
            impression_frequency=2,
        )
        assert full_edit["title"] == "新标题 2"
        assert full_edit["status"] == "ready_for_review"
        assert (
            "edit",
            "acc-related",
            20,
            "新标题 2",
            "新的广告文案",
            "https://t.me/yeyousz",
            3.0,
            2,
        ) in api.calls

        deleted = await service.delete_ad("acc-related", 20)
        assert deleted["deleted"] is True
        assert deleted["returned_budget"] == 5
        assert ("decrease_budget", "acc-related", 20, 5.0) in api.calls
        assert ("delete", "acc-related", 20) in api.calls

        with pytest.raises(ToolError) as error:
            await service.delete_ad("acc-main", 10)
        assert error.value.code == "ADS_DELETE_ACTIVE"
    finally:
        await service.close()
        await store.close()


async def test_ads_service_create_ad(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = FakeAdsApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    try:
        await service.add_token("main", "Main")
        result = await service.create_ad(
            "acc-main",
            title="New ad",
            text="Hello",
            promote_url="https://t.me/one_channel",
            cpm=2.5,
            initial_budget=10,
            channel_links="https://t.me/one_channel\nhttps://t.me/two_channel",
            photo_data=_jpeg(640, 360),
            show_userpic=True,
            impression_frequency=2,
            submit_for_review=True,
        )
        assert result["ad_id"] == 99
        assert result["status"] == "in_review"
        assert result["created"] is True
        assert ("upload_photo", "acc-main", len(_jpeg(640, 360)), "jpeg") in api.calls
        create_call = [call for call in api.calls if call[0] == "create"][0]
        assert create_call[2]["channel_ids"] == ["@one_channel", "@two_channel"]
        assert create_call[2]["photo_id"] == "photo-1"
        assert create_call[2]["show_userpic"] is False
        assert ("submit", "acc-main", 99) in api.calls
        assert (
            await store.get_admin_ad_targets("acc-main", 99)
            == "@one_channel\n@two_channel"
        )

        await service.create_ad(
            "acc-main",
            title="Avatar ad",
            text="Hello",
            promote_url="https://t.me/one_channel",
            cpm=2.5,
            initial_budget=10,
            channel_links="https://t.me/one_channel",
            show_userpic=True,
            submit_for_review=False,
        )
        avatar_call = [call for call in api.calls if call[0] == "create"][-1]
        assert avatar_call[2]["show_userpic"] is True
        assert avatar_call[2]["photo_id"] is None

        with pytest.raises(ToolError) as error:
            await service.create_ad(
                "acc-main",
                title="Bad",
                text="Hello",
                promote_url="https://t.me/one_channel",
                cpm=1,
                initial_budget=10,
                channel_links="https://t.me/one_channel",
                photo_data=_jpeg(800, 600),
            )
        assert error.value.code == "ADS_PHOTO_SIZE"

        with pytest.raises(ToolError) as error:
            await service.create_ad(
                "acc-main",
                title="Bad",
                text="Hello\nWorld",
                promote_url="https://t.me/one_channel",
                cpm=1,
                initial_budget=10,
                channel_links="https://t.me/one_channel",
            )
        assert error.value.code == "ADS_TEXT_NEWLINES"

        with pytest.raises(ToolError) as error:
            await service.create_ad(
                "acc-main",
                title="Bad\nTitle",
                text="Hello",
                promote_url="https://t.me/one_channel",
                cpm=1,
                initial_budget=10,
                channel_links="https://t.me/one_channel",
            )
        assert error.value.code == "ADS_TEXT_NEWLINES"

        with pytest.raises(ToolError) as error:
            await service.create_ad(
                "acc-main",
                title="Bad",
                text="Hello",
                promote_url="ftp://example.test/ad",
                cpm=1,
                initial_budget=10,
                channel_links="https://t.me/one_channel",
            )
        assert error.value.code == "ADS_URL_INVALID"
    finally:
        await service.close()
        await store.close()


async def test_ads_service_resolves_promoted_and_target_channels(
    tmp_path: Any,
) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = FakeAdsApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    try:
        await service.add_token("main", "Main")
        data = await service.resolve_channels(
            "acc-main",
            promote_url="https://t.me/promoted_channel",
            channel_links="@big_channel\nhttps://t.me/small_channel",
        )
        assert data["promote"]["title"] == "Promoted Channel"
        assert [item["channel"] for item in data["targets"]] == [
            "@big_channel"
        ]
        assert data["target_errors"][0]["code"] == "CHANNEL_TOO_SMALL"
        assert "人数不足" in data["target_errors"][0]["message"]
        assert data["promote_error"] is None

        await service.resolve_channels(
            "acc-main",
            promote_url="https://example.com/landing",
            channel_links="@big_channel",
        )
        target_calls = [
            call
            for call in api.calls
            if call[0] == "target_channel" and call[2] == "@big_channel"
        ]
        assert len(target_calls) == 1
    finally:
        await service.close()
        await store.close()


async def test_ads_service_resolves_promoted_bot_profile(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = FakeAdsApi()
    calls: list[str] = []

    async def resolver(ref: str) -> dict[str, Any]:
        calls.append(ref)
        return {
            "kind": "bot",
            "title": "Demo Bot",
            "username": "demo_bot",
            "photo_url": "data:image/jpeg;base64,Ym90",
        }

    service = AdsService(
        _settings(tmp_path),
        store,
        api,
        profile_resolver=resolver,
        cache_seconds=0,
    )
    try:
        await service.add_token("main", "Main")
        data = await service.resolve_channels(
            "acc-main",
            promote_url="https://t.me/demo_bot?start=hello",
            channel_links="",
        )
        assert calls == ["@demo_bot"]
        assert data["promote"]["kind"] == "bot"
        assert data["promote"]["title"] == "Demo Bot"
        assert data["promote"]["photo_url"].startswith("data:image/jpeg")
        assert data["promote_error"] is None
        assert data["targets"] == []
    finally:
        await service.close()
        await store.close()


async def test_ads_service_token_error_is_reported(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = FakeAdsApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    try:
        await store.save_ads_token(
            token="bad-token",
            label="Broken",
            account_id="",
            account_title="",
            currency="",
        )
        overview = await service.overview()
        assert overview["accounts"] == []
        assert overview["errors"][0]["code"] == "ADS_TOKEN_INVALID"
        rows = await store.list_ads_tokens()
        assert rows[0]["last_error"] == "token invalid"
    finally:
        await service.close()
        await store.close()


async def test_ads_store_token_roundtrip(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    try:
        row = await store.save_ads_token(
            token="secret-token",
            label="Main",
            account_id="acc",
            account_title="Account",
            currency="EUR",
        )
        assert row["label"] == "Main"
        assert (await store.list_ads_tokens())[0]["token"] == "secret-token"
        await store.update_ads_token_check(
            row["id"], last_error="boom", account_title="New title"
        )
        updated = await store.get_ads_token(row["id"])
        assert updated is not None
        assert updated["last_error"] == "boom"
        assert updated["account_title"] == "New title"
        assert updated["last_checked_at"]
        await store.delete_ads_token(row["id"])
        assert await store.get_ads_token(row["id"]) is None
    finally:
        await store.close()


# ---- web routes ----------------------------------------------------------


class AdsFakeManager:
    async def initialize(self) -> None:
        pass

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass


class FakeAdsService:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def list_tokens(self) -> list[dict[str, Any]]:
        return [{"id": 1, "label": "Main", "account_id": "acc", "last_error": None}]

    async def add_token(self, token: str, label: str) -> dict[str, Any]:
        self.calls.append(("add_token", token, label))
        return {"id": 2, "label": label, "account_id": "acc-2"}

    async def update_token(
        self, token_id: int, token: str = "", label: str = ""
    ) -> dict[str, Any]:
        self.calls.append(("update_token", token_id, token, label))
        return {"id": token_id, "label": label, "account_id": "acc"}

    async def delete_token(self, token_id: int) -> None:
        self.calls.append(("delete_token", token_id))

    async def increase_ad_budget(
        self,
        account_id: str,
        ad_id: int,
        amount: float,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        self.calls.append(
            ("increase_ad_budget", account_id, ad_id, amount, idempotency_key)
        )
        return {"ad_id": ad_id, "remaining_budget": amount}

    async def overview(
        self, *, force: bool = False, account_ids: set[str] | None = None
    ) -> dict[str, Any]:
        self.calls.append(("overview", force, account_ids))
        return {
            "accounts": [
                {
                    "account_id": "acc",
                    "title": "Main",
                    "currency": "EUR",
                    "spent_budget": 0,
                    "remaining_budget": 0,
                    "ads_budget": 0,
                    "token_id": 1,
                    "token_label": "Main",
                    "is_primary": True,
                }
            ],
            "ads": [
                {
                    "ad_id": 1,
                    "title": "Ad",
                    "status": "active",
                    "status_label": "投放中",
                    "account_id": "acc",
                }
            ],
            "review": [],
            "summary": {
                "account_count": 1,
                "selected_account_count": 1,
                "ad_count": 1,
                "review_count": 0,
                "status_counts": {"active": 1},
                "views": 1,
                "clicks": 0,
                "opens": 0,
                "actions": 0,
                "spent_by_currency": {"EUR": 0},
                "balance_by_currency": {"EUR": 0},
                "remaining_by_currency": {"EUR": 0},
            },
            "errors": [],
            "truncated": [],
            "fetched_at": "2026-12-09T00:00:00+00:00",
        }

    async def ad_action(
        self, account_id: str, ad_id: int, action: str
    ) -> dict[str, Any]:
        self.calls.append(("ad_action", account_id, ad_id, action))
        return {"ad_id": ad_id, "title": "Ad", "status": "stopped"}

    async def delete_ad(
        self, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        self.calls.append(("delete_ad", account_id, ad_id))
        return {
            "ad_id": ad_id,
            "deleted": True,
            "returned_budget": 2.0,
            "currency": "EUR",
        }

    async def edit_ad_title(
        self, account_id: str, ad_id: int, title: str
    ) -> dict[str, Any]:
        self.calls.append(("edit_ad_title", account_id, ad_id, title))
        return {"ad_id": ad_id, "title": title, "status": "in_review"}

    async def edit_ad(
        self,
        account_id: str,
        ad_id: int,
        *,
        title: str | None = None,
        text: str | None = None,
        promote_url: str | None = None,
        cpm: float | None = None,
        impression_frequency: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "edit_ad",
                account_id,
                ad_id,
                title,
                text,
                promote_url,
                cpm,
                impression_frequency,
            )
        )
        return {
            "ad_id": ad_id,
            "title": title or "Ad",
            "text": text or "",
            "promote_url": promote_url or "",
            "cpm": cpm or 0,
            "status": "ready_for_review",
        }

    async def create_ad(
        self, account_id: str, **kwargs: Any
    ) -> dict[str, Any]:
        self.calls.append(("create_ad", account_id, kwargs))
        return {
            "ad_id": 99,
            "title": kwargs.get("title"),
            "status": "in_review",
            "status_label": "审核中",
        }

    async def resolve_channels(
        self,
        account_id: str,
        *,
        promote_url: str = "",
        channel_links: str = "",
    ) -> dict[str, Any]:
        self.calls.append(
            ("resolve_channels", account_id, promote_url, channel_links)
        )
        return {
            "promote": {
                "channel": "@promoted_channel",
                "title": "Promoted Channel",
                "username": "promoted_channel",
                "photo_url": "",
            },
            "promote_error": None,
            "targets": [
                {
                    "channel": "@big_channel",
                    "title": "Big Channel",
                    "username": "big_channel",
                    "photo_url": "",
                }
            ],
            "target_errors": [],
            "resolved_at": "2026-12-09T00:00:00+00:00",
        }

    async def fetch_channel_photo(self, url: str) -> tuple[bytes, str]:
        self.calls.append(("channel_photo", url))
        return b"avatar-bytes", "image/jpeg"

    async def fetch_ad_photo(self, url: str) -> tuple[bytes, str]:
        self.calls.append(("ad_photo", url))
        return b"ad-photo-bytes", "image/jpeg"

    async def close(self) -> None:
        return None


def test_web_ads_routes(tmp_path: Any) -> None:
    service = FakeAdsService()
    app = create_app(
        _settings(tmp_path),
        manager=AdsFakeManager(),
        access_password="test-password",
        enable_automation=False,
        ads_service=service,
    )
    with TestClient(app) as client:
        assert client.get("/api/ads/tokens").status_code == 401
        client.post("/api/auth/login", json={"password": "test-password"})

        response = client.get("/api/ads/tokens")
        assert response.status_code == 200
        assert response.json()["data"]["tokens"][0]["label"] == "Main"
        assert "token" not in response.json()["data"]["tokens"][0]

        response = client.post(
            "/api/ads/tokens",
            json={"token": "secret-ads-token", "label": "New"},
        )
        assert response.status_code == 200
        assert ("add_token", "secret-ads-token", "New") in service.calls

        response = client.put(
            "/api/ads/tokens/1",
            json={"token": "replacement-token", "label": "Renamed"},
        )
        assert response.status_code == 200
        assert response.json()["data"]["label"] == "Renamed"
        assert (
            "update_token",
            1,
            "replacement-token",
            "Renamed",
        ) in service.calls

        response = client.get("/api/ads/overview?refresh=true&accounts=acc")
        assert response.status_code == 200
        assert response.json()["data"]["ads"][0]["ad_id"] == 1
        assert ("overview", True, {"acc"}) in service.calls

        response = client.post("/api/ads/accounts/acc/ads/1/pause")
        assert response.status_code == 200
        assert ("ad_action", "acc", 1, "pause") in service.calls

        response = client.post("/api/ads/accounts/acc/ads/1/delete")
        assert response.status_code == 200
        assert response.json()["data"]["deleted"] is True
        assert ("delete_ad", "acc", 1) in service.calls

        response = client.post(
            "/api/ads/accounts/acc/ads/1/title",
            json={"title": "新标题"},
        )
        assert response.status_code == 200
        assert response.json()["data"]["title"] == "新标题"
        assert ("edit_ad_title", "acc", 1, "新标题") in service.calls

        response = client.post(
            "/api/ads/accounts/acc/ads/1/budget",
            json={"amount": 12.5},
        )
        assert response.status_code == 200
        budget_call = next(
            call
            for call in service.calls
            if call[0] == "increase_ad_budget"
        )
        assert budget_call[1:4] == ("acc", 1, 12.5)
        assert budget_call[4]

        response = client.post(
            "/api/ads/accounts/acc/ads/1/edit",
            json={
                "title": "新标题 2",
                "text": "新的广告文案",
                "promote_url": "https://t.me/yeyousz",
                "cpm": 3,
                "impression_frequency": 2,
            },
        )
        assert response.status_code == 200
        assert response.json()["data"]["status"] == "ready_for_review"
        assert (
            "edit_ad",
            "acc",
            1,
            "新标题 2",
            "新的广告文案",
            "https://t.me/yeyousz",
            3.0,
            2,
        ) in service.calls

        response = client.post(
            "/api/ads/channels/resolve",
            json={
                "account_id": "acc",
                "promote_url": "https://t.me/promoted_channel",
                "channels": "https://t.me/big_channel",
            },
        )
        assert response.status_code == 200
        assert response.json()["data"]["promote"]["title"] == "Promoted Channel"
        assert (
            "resolve_channels",
            "acc",
            "https://t.me/promoted_channel",
            "https://t.me/big_channel",
        ) in service.calls

        response = client.get(
            "/api/ads/channel_photo",
            params={"url": "https://t.me/i/userpic/320/abc.svg"},
        )
        assert response.status_code == 200
        assert response.content == b"avatar-bytes"
        assert response.headers["content-type"] == "image/jpeg"
        assert (
            "channel_photo",
            "https://t.me/i/userpic/320/abc.svg",
        ) in service.calls

        response = client.get(
            "/api/ads/ad_photo",
            params={"url": "https://ads.telegram.org/file/creative.jpg"},
        )
        assert response.status_code == 200
        assert response.content == b"ad-photo-bytes"
        assert ("ad_photo", "https://ads.telegram.org/file/creative.jpg") in service.calls

        photo = b"\xff\xd8\xff\xe0ad-photo"
        response = client.post(
            "/api/ads/accounts/acc/ads",
            data={
                "title": "Ad",
                "text": "Text",
                "promote_url": "https://t.me/one",
                "cpm": "1.5",
                "initial_budget": "10",
                "channels": "https://t.me/one",
                "show_userpic": "true",
                "impression_frequency": "2",
                "is_paused": "false",
                "submit_for_review": "true",
            },
            files={"photo": ("ad.jpg", photo, "image/jpeg")},
        )
        assert response.status_code == 200
        create_call = [call for call in service.calls if call[0] == "create_ad"][0]
        assert create_call[1] == "acc"
        assert create_call[2]["photo_data"] == photo
        assert create_call[2]["show_userpic"] is True
        assert create_call[2]["impression_frequency"] == 2
        assert create_call[2]["is_paused"] is False
        assert create_call[2]["submit_for_review"] is True

        response = client.delete("/api/ads/tokens/1")
        assert response.status_code == 200
        assert ("delete_token", 1) in service.calls


async def test_ads_api_client_reads_ad_target_channels() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/getAdsById"
        payload = json.loads(request.content)
        assert payload["return_target"] is True
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "ads": [
                        {
                            "ad_id": 5,
                            "target": {
                                "channels": [
                                    {
                                        "channel_id": 7001,
                                        "username": "target_one",
                                        "title": "目标频道一",
                                    }
                                ]
                            },
                        }
                    ]
                },
            },
        )

    client = _client(handler)
    try:
        channels = await client.get_ad_target_channels("token", "acc", 5)
        assert channels == [
            {
                "channel_id": 7001,
                "username": "target_one",
                "title": "目标频道一",
            }
        ]
    finally:
        await client.close()


@pytest.mark.parametrize(
    ("status", "body", "expected_code"),
    [
        (200, {"ok": False, "error": "INVALID_TARGET"}, "ADS_API_ERROR"),
        (400, {"ok": False, "error": "INVALID_IMAGE"}, "ADS_API_ERROR"),
        (429, b"rate limited", "ADS_RATE_LIMITED"),
        (200, {"ok": False, "error": "FLOOD_WAIT", "retry_after": 15}, "ADS_RATE_LIMITED"),
        (200, {"ok": False}, "ADS_RESPONSE_UNCERTAIN"),
        (200, b"<html>", "ADS_RESPONSE_UNCERTAIN"),
        (504, {"ok": False, "error": "GATEWAY_TIMEOUT"}, "ADS_RESPONSE_UNCERTAIN"),
        (200, {"ok": False, "error": "IDEMPOTENT_REQUEST_IN_PROGRESS"}, "ADS_RESPONSE_UNCERTAIN"),
    ],
)
async def test_ads_mutation_distinguishes_explicit_errors_from_uncertain_responses(
    status: int, body: dict[str, Any] | bytes, expected_code: str,
) -> None:
    def serve(_: httpx.Request) -> httpx.Response:
        if isinstance(body, bytes):
            return httpx.Response(status, content=body)
        return httpx.Response(status, json=body)

    client = _client(serve)
    try:
        with pytest.raises(ToolError) as error:
            await client.decrease_ad_budget("token", "acc", 1, 10)
        assert error.value.code == expected_code
        if isinstance(body, dict) and "retry_after" in body:
            assert error.value.wait_seconds == body["retry_after"]
    finally:
        await client.close()


async def test_ads_service_preserves_withdrawal_retry_status(tmp_path: Any) -> None:
    class RateLimitedAdsApi(FakeAdsApi):
        async def decrease_ad_budget(
            self, token: str, account_id: str, ad_id: int, amount: float,
        ) -> dict[str, Any]:
            raise ToolError("ADS_RATE_LIMITED", "rate limited", status=429, wait_seconds=12)

    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = RateLimitedAdsApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    attempts: list[float] = []

    async def before_withdrawal(amount: float) -> None:
        attempts.append(amount)

    try:
        await service.add_token("main", "Main")
        with pytest.raises(ToolError) as error:
            await service.delete_ad("acc-related", 20, before_withdrawal=before_withdrawal)
        assert attempts == [5]
        assert error.value.code == "ADS_RATE_LIMITED"
        assert error.value.wait_seconds == 12
        assert ("delete", "acc-related", 20) not in api.calls
    finally:
        await service.close()
        await store.close()


@pytest.mark.parametrize("api_code", ["AD_NOT_FOUND", "ADS_NOT_FOUND", "NOT_FOUND"])
async def test_ads_read_normalizes_all_supported_missing_ad_codes(api_code: str) -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["account_id"] == "acc"
        if request.url.path == "/getAdsList":
            assert api_code == "NOT_FOUND"
            return httpx.Response(200, json={"ok": True, "result": {"ads": []}})
        if payload["ad_ids"] == [2]:
            return httpx.Response(200, json={"ok": True, "result": [{"ad_id": 2}]})
        return httpx.Response(200, json={"ok": False, "error": api_code})

    client = _client(serve)
    try:
        assert await client.get_ad_by_id("token", "acc", 1) is None
        assert await client.get_ads_by_ids("token", "acc", [1, 2]) == {2: {"ad_id": 2}}
    finally:
        await client.close()


async def test_generic_not_found_with_inaccessible_account_keeps_lookup_error() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"ok": False, "error": "NOT_FOUND"})

    client = _client(serve)
    try:
        with pytest.raises(ToolError) as error:
            await client.get_ad_by_id("token", "acc", 1)
        assert error.value.code == "ADS_NOT_FOUND"
    finally:
        await client.close()


async def test_creating_ad_classifies_upload_timeout_before_create(tmp_path: Any) -> None:
    class UploadTimeoutApi(FakeAdsApi):
        async def upload_ad_photo(
            self, token: str, account_id: str, data: bytes, *, image_type: str = "jpeg",
        ) -> dict[str, Any]:
            raise ToolError("ADS_NETWORK_ERROR", "timeout uploading", status=502)

    store = ChannelStore(str(tmp_path / "ads.db"))
    await store.init()
    api = UploadTimeoutApi()
    service = AdsService(_settings(tmp_path), store, api, cache_seconds=0)
    try:
        await service.add_token("main", "Main")
        with pytest.raises(ToolError) as error:
            await service.create_ad(
                "acc-main", title="New ad", text="Hello", promote_url="https://t.me/one_channel",
                cpm=2.5, initial_budget=10, channel_links="https://t.me/one_channel",
                photo_data=_jpeg(640, 360), submit_for_review=False,
            )
        assert error.value.code == "ADS_PHOTO_UPLOAD_FAILED"
        assert error.value.details == {"upload_error": "ADS_NETWORK_ERROR"}
        assert not any(call[0] == "create" for call in api.calls)
    finally:
        await service.close()
        await store.close()
