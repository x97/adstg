from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.channel_tool.ads_service import AdsAccount
from app.channel_tool.portal import PortalService
from app.channel_tool.service import ToolError
from app.channel_tool.static_assets import asset_version
from app.channel_tool.store import ChannelStore
from app.channel_tool.telegram_login import (
    LOGIN_ALLOWED_SETTING,
    LOGIN_TOKEN_SETTING,
    LOGIN_USERNAME_SETTING,
)
from app.channel_tool.web import create_app
from app.config import Settings

BOT_TOKEN = "123456789:AAH-test-token-abcdefghijklmnopqrstuv"
BOT_USERNAME = "adstg_login_bot"
_PNG = base64.b64encode(
    b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
).decode("ascii")


def _settings(tmp_path: Any, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "channel_tool_password": "test-password",
        "channel_tool_session_dir": str(tmp_path / "sessions"),
        "channel_tool_db_path": str(tmp_path / "channel_tool.db"),
        "channel_tool_public_url": "https://testserver",
        "channel_tool_auto_connect": False,
        "admin_enable_scheduler": False,
        "portal_sync_interval_seconds": 0,
        "portal_create_cooldown_seconds": 0,
        "portal_edit_cooldown_seconds": 0,
        "portal_submit_cooldown_seconds": 0,
        "portal_review_limit_24h": 0,
        "support_username": "adstg_service",
    }
    values.update(overrides)
    return Settings(**values)


def _signed_query(
    *, token: str = BOT_TOKEN, tg_id: int = 42, **overrides: str
) -> dict[str, str]:
    data = {
        "id": str(tg_id),
        "first_name": "Ada",
        "last_name": "Lovelace",
        "username": f"user{tg_id}",
        "auth_date": str(int(time.time())),
    }
    data.update(overrides)
    check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret = hashlib.sha256(token.encode("utf-8")).digest()
    data["hash"] = hmac.new(
        secret, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return data


def _signed_webapp_init_data(
    *, token: str = BOT_TOKEN, tg_id: int = 42
) -> str:
    data = {
        "query_id": "AAH-test-query",
        "user": json.dumps(
            {
                "id": tg_id,
                "first_name": "Ada",
                "last_name": "Lovelace",
                "username": f"user{tg_id}",
            },
            separators=(",", ":"),
        ),
        "auth_date": str(int(time.time())),
    }
    check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret = hmac.new(
        b"WebAppData", token.encode("utf-8"), hashlib.sha256
    ).digest()
    data["hash"] = hmac.new(
        secret, check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return urlencode(data)


class _Manager:
    def __init__(self, store: ChannelStore) -> None:
        self.store = store

    async def initialize(self) -> None:
        await self.store.init()

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        await self.store.close()


class _FakeAds:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.ads: dict[tuple[str, int], dict[str, Any]] = {}
        self._next_id = 1
        self.get_ad_error: Exception | None = None
        self.create_ad_error: Exception | None = None
        self.edit_ad_error: Exception | None = None
        self.ad_action_error: Exception | None = None
        self.increase_ad_budget_error: Exception | None = None
        self._accounts = [
            AdsAccount(
                account_id="acc-a",
                title="主账号 A",
                currency="Gram",
                spent_budget=0,
                remaining_budget=500,
                ads_budget=500,
                token_row_id=1,
                token_label="A",
                is_primary=True,
                token="token-a",
            ),
            AdsAccount(
                account_id="acc-b",
                title="备用账号 B",
                currency="Gram",
                spent_budget=0,
                remaining_budget=300,
                ads_budget=300,
                token_row_id=2,
                token_label="B",
                is_primary=False,
                token="token-b",
            ),
        ]

    async def list_accounts(self, *, force: bool = False) -> tuple[Any, Any]:
        return self._accounts, []

    async def resolve_channels(
        self,
        account_id: str,
        *,
        promote_url: str = "",
        channel_links: str = "",
        for_excluding: bool = False,
        max_channels: int = 20,
    ) -> dict[str, Any]:
        del for_excluding, max_channels
        self.calls.append(
            ("resolve_channels", account_id, promote_url, channel_links)
        )
        targets: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for raw in channel_links.replace(",", "\n").splitlines():
            name = raw.strip().lstrip("@")
            if not name:
                continue
            if name == "tiny_channel":
                errors.append(
                    {
                        "channel": f"@{name}",
                        "code": "CHANNEL_TOO_SMALL",
                        "message": "目标频道订阅者不足 1000",
                    }
                )
                continue
            if name.endswith("bot"):
                errors.append(
                    {
                        "channel": f"@{name}",
                        "code": "CHANNEL_NOT_FOUND",
                        "message": "Telegram Ads 不支持机器人目标频道",
                    }
                )
                continue
            targets.append(
                {
                    "channel": f"@{name}",
                    "kind": "channel",
                    "channel_id": 7000 + len(targets),
                    "title": (
                        "官方频道" if name == "official_channel" else name
                    ),
                    "username": name,
                    "photo_url": "",
                }
            )
        return {
            "promote": None,
            "promote_error": None,
            "targets": targets,
            "target_errors": errors,
            "resolved_at": "2026-01-01T00:00:00+00:00",
        }

    async def resolve_profile(self, ref: str) -> dict[str, Any] | None:
        name = ref.strip().lstrip("@")
        if name == "portal_test_bot":
            return {
                "id": 9201730751,
                "kind": "bot",
                "title": "测试机器人",
                "username": name,
                "photo_url": "",
            }
        return None

    async def target_options(self) -> dict[str, Any]:
        return {
            "countries": [
                {"code": "CN", "name": "China"},
                {"code": "US", "name": "United States"},
            ],
            "languages": [{"code": "en", "name": "English"}],
            "topics": [
                {"id": 1, "name": "Art & Design"},
                {"id": 2, "name": "Business"},
            ],
        }

    async def search_target_locations(
        self, country_code: str, query: str
    ) -> dict[str, Any]:
        return {
            "locations": [
                {
                    "location_id": 2038349,
                    "name": "Beijing",
                    "country_code": country_code,
                }
            ]
            if query.strip()
            else [],
            "total_count": 1,
            "next_offset": "",
        }

    async def prepare_user_target(self, raw: Any) -> dict[str, Any]:
        from app.channel_tool.ads_service import normalize_user_target

        config = normalize_user_target(raw)
        config["locations"] = []
        config["labels"] = {
            "countries": [
                {"code": code, "name": code} for code in config["country_codes"]
            ],
            "languages": [
                {"code": code, "name": code}
                for code in config["language_codes"]
            ],
            "topics": [
                {"id": item, "name": f"Topic {item}"}
                for item in config["topic_ids"]
            ],
            "exclude_topics": [
                {"id": item, "name": f"Topic {item}"}
                for item in config["exclude_topic_ids"]
            ],
        }
        return config

    async def resolve_bots(
        self, account_id: str, *, bot_links: str = ""
    ) -> dict[str, Any]:
        from app.channel_tool.ads_service import parse_target_bots

        del account_id
        bots = parse_target_bots(bot_links)
        targets = [
            {
                "bot": bot,
                "channel": bot,
                "kind": "bot",
                "bot_id": 93372553,
                "title": "BotFather" if bot.lower() == "@botfather" else bot,
                "username": bot.lstrip("@"),
                "photo_url": "",
            }
            for bot in bots
        ]
        return {
            "targets": targets,
            "target_errors": [],
            "resolved_at": "2026-01-01T00:00:00+00:00",
        }

    async def prepare_bot_target(self, raw: Any) -> dict[str, Any]:
        from app.channel_tool.ads_service import normalize_bot_target

        config = normalize_bot_target(raw)
        config["bots"] = [
            {
                "bot_id": 93372553,
                "username": bot.lstrip("@"),
                "title": "BotFather" if bot.lower() == "@botfather" else bot,
                "photo_url": "",
            }
            for bot in config["bot_ids"]
        ]
        return config

    async def create_ad(
        self, account_id: str, **kwargs: Any
    ) -> dict[str, Any]:
        if self.create_ad_error is not None:
            raise self.create_ad_error
        self.calls.append(("create_ad", account_id, kwargs))
        ad_id = self._next_id
        self._next_id += 1
        account = next(
            item for item in self._accounts if item.account_id == account_id
        )
        is_paused = bool(kwargs.get("is_paused"))
        ad = {
            "ad_id": ad_id,
            "account_id": account_id,
            "account_title": account.title,
            "token_id": account.token_row_id,
            "currency": "Gram",
            "title": kwargs["title"],
            "text": kwargs["text"],
            "status": "on_hold" if is_paused else "active",
            "is_paused": is_paused,
            "promote_url": kwargs["promote_url"],
            "cpm": kwargs["cpm"],
            "spent_budget": 0,
            "remaining_budget": kwargs["initial_budget"],
            "views": 0,
            "clicks": 0,
            "opens": 0,
            "photo": None,
            "decline_reason": None,
        }
        self.ads[(account_id, ad_id)] = ad
        return dict(ad)

    async def get_ad(self, account_id: str, ad_id: int) -> dict[str, Any] | None:
        if self.get_ad_error is not None:
            raise self.get_ad_error
        ad = self.ads.get((account_id, ad_id))
        return dict(ad) if ad else None

    async def get_ad_target_channels(
        self, account_id: str, ad_id: int
    ) -> list[str]:
        return ["@target_one"]

    async def ad_action(
        self, account_id: str, ad_id: int, action: str
    ) -> dict[str, Any]:
        if self.ad_action_error is not None:
            raise self.ad_action_error
        self.calls.append(("ad_action", account_id, ad_id, action))
        ad = self.ads[(account_id, ad_id)]
        if action == "pause":
            ad["is_paused"] = True
        elif action == "resume":
            ad["is_paused"] = False
        elif action == "submit_review":
            ad["status"] = "in_review"
        return dict(ad)

    async def get_ads_by_ids(self, account_id: str, ad_ids: list[int]) -> dict[int, Any]:
        return {ad_id: ad for ad_id in ad_ids if (ad := await self.get_ad(account_id, ad_id))}

    async def delete_ad(self, account_id: str, ad_id: int, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("delete_ad", account_id, ad_id))
        ad = self.ads[(account_id, ad_id)]
        returned = kwargs.get("returned_budget")
        if returned is None:
            if kwargs.get("before_withdrawal"):
                await kwargs["before_withdrawal"](ad["remaining_budget"])
            returned = ad["remaining_budget"]
            if kwargs.get("after_withdrawal"):
                await kwargs["after_withdrawal"](returned)
        ad["status"] = "deleted"
        ad["remaining_budget"] = 0
        return {
            "ad_id": ad_id,
            "account_id": account_id,
            "deleted": True,
            "returned_budget": returned,
            "currency": "Gram",
        }

    async def edit_ad(
        self, account_id: str, ad_id: int, **kwargs: Any
    ) -> dict[str, Any]:
        if self.edit_ad_error is not None:
            raise self.edit_ad_error
        self.calls.append(("edit_ad", account_id, ad_id, kwargs))
        ad = self.ads[(account_id, ad_id)]
        if kwargs.get("title") is not None:
            ad["title"] = kwargs["title"]
        if kwargs.get("text") is not None:
            ad["text"] = kwargs["text"]
        if kwargs.get("cpm") is not None:
            ad["cpm"] = kwargs["cpm"]
        return dict(ad)

    async def increase_ad_budget(
        self,
        account_id: str,
        ad_id: int,
        amount: float,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if self.increase_ad_budget_error is not None:
            raise self.increase_ad_budget_error
        self.calls.append(
            (
                "increase_ad_budget",
                account_id,
                ad_id,
                amount,
                idempotency_key,
            )
        )
        ad = self.ads[(account_id, ad_id)]
        ad["remaining_budget"] = float(ad["remaining_budget"]) + float(
            amount
        )
        if ad.get("status") == "stopped" and not ad.get("is_paused"):
            ad["status"] = "active"
        return dict(ad)

    async def fetch_ad_photo(self, url: str) -> tuple[bytes, str]:
        return b"\xff\xd8\xff\xe0photo", "image/jpeg"


class _FakeAI:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def config(self) -> dict[str, Any]:
        return {
            "default_provider": "zhipu",
            "providers": {"zhipu": {"configured": True}},
        }

    async def generate(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {
            "provider": "zhipu",
            "provider_label": "智谱 CogView-4",
            "data_url": f"data:image/png;base64,{_PNG}",
            "target": "ad_photo",
        }


def _shared_ad(ad_id: int = 9001) -> dict[str, Any]:
    return {
        "ad_id": ad_id,
        "account_id": "acc-a",
        "account_title": "主账号 A",
        "token_id": 1,
        "currency": "Gram",
        "title": "官方样板",
        "text": "这是一条官方样板文案",
        "status": "active",
        "is_paused": False,
        "promote_url": "https://t.me/official_channel",
        "cpm": 2.0,
        "spent_budget": 0.0,
        "remaining_budget": 0.1,
        "views": 0,
        "clicks": 0,
        "opens": 0,
        "photo": {
            "photo_id": "photo-1",
            "photo_url": "https://example.test/ad.jpg",
        },
        "decline_reason": None,
    }


def _app(
    settings: Settings,
    store: ChannelStore,
    ads: _FakeAds,
    ai: _FakeAI,
) -> Any:
    return create_app(
        settings,
        manager=_Manager(store),
        access_password="test-password",
        enable_automation=False,
        ads_service=ads,
        ai_service=ai,
    )


def _login_as(client: TestClient, tg_id: int) -> dict[str, Any]:
    start = client.get("/portal/api/auth/telegram/start", follow_redirects=False)
    callback = parse_qs(urlsplit(start.headers["location"]).query)["return_to"][0]
    state = parse_qs(urlsplit(callback).query)["state"][0]
    signed = _signed_query(tg_id=tg_id, test_exchange=state)
    response = client.get(
        "/portal/api/auth/telegram/callback",
        params={**signed, "state": state},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/portal"
    dashboard = client.get("/portal/api/dashboard")
    assert dashboard.status_code == 200
    return dashboard.json()["data"]


async def _seed_portal_service(
    tmp_path: Any, **overrides: Any
) -> tuple[ChannelStore, _FakeAds, PortalService, dict[str, Any], dict[str, Any]]:
    settings = _settings(tmp_path, **overrides)
    store = ChannelStore(settings.channel_tool_db_path)
    await store.init()
    ads = _FakeAds()
    service = PortalService(settings, store, ads)
    user = await store.upsert_portal_user(
        tg_user_id=42, username="user42", first_name="Ada"
    )
    await store.adjust_portal_balance(
        int(user["id"]), 100, kind="recharge", description="seed"
    )
    link = await store.create_portal_link(
        title="测试频道",
        url="https://t.me/test_channel",
        kind="channel",
        entity_id=5551,
        username="test_channel",
        source="test",
    )
    await store.assign_portal_link(int(user["id"]), int(link["id"]))
    return store, ads, service, user, link


async def _create_portal_order(
    service: PortalService,
    user: dict[str, Any],
    link: dict[str, Any],
    *,
    title: str = "测试广告",
    budget: str = "10",
    is_paused: bool = False,
) -> dict[str, Any]:
    return await service.create_order(
        int(user["id"]),
        link_id=int(link["id"]),
        title=title,
        text="这是一条测试广告文案",
        cpm="2",
        budget=budget,
        target_channels="@target_one",
        show_userpic=False,
        is_paused=is_paused,
    )


async def test_portal_creates_order_with_user_target(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        result = await service.create_order(
            int(user["id"]),
            link_id=int(link["id"]),
            title="用户定向测试",
            text="这是一条测试广告文案",
            cpm="2",
            budget="10",
            target_type="users",
            target_config=json.dumps(
                {
                    "country_codes": ["CN"],
                    "language_codes": ["en"],
                    "topic_ids": [1],
                    "exclude_topic_ids": [2],
                    "channel_ids": ["@audience_channel"],
                    "exclude_channel_ids": ["@excluded_channel"],
                    "device": "ios",
                    "exclude_political_channels": True,
                }
            ),
            show_userpic=False,
        )
        order = result["order"]
        assert order["target_type"] == "users"
        assert order["target_config"]["country_codes"] == ["CN"]
        assert order["target_config"]["language_codes"] == ["en"]
        assert order["target_config"]["locations"] == []
        assert order["target_config"]["labels"]["topics"][0]["name"] == "Topic 1"
        create_calls = [call for call in ads.calls if call[0] == "create_ad"]
        assert create_calls
        payload = create_calls[-1][2]
        assert payload["target_type"] == "users"
        assert payload["target_config"]["country_codes"] == ["CN"]
        assert payload["channel_links"] == ""
    finally:
        await store.close()


async def test_portal_creates_order_with_bot_target(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        resolved = await service.resolve_targets(
            "https://t.me/BotFather",
            user_id=int(user["id"]),
            kind="bots",
        )
        assert resolved["channels"][0]["username"] == "BotFather"
        assert resolved["channels"][0]["title"] == "BotFather"

        result = await service.create_order(
            int(user["id"]),
            link_id=int(link["id"]),
            title="机器人定向测试",
            text="这是一条测试广告文案",
            cpm="2",
            budget="10",
            target_type="bots",
            target_config=json.dumps({"bot_ids": ["@BotFather"]}),
            show_userpic=False,
        )
        order = result["order"]
        assert order["target_type"] == "bots"
        assert order["target_config"]["bot_ids"] == ["@BotFather"]
        assert order["target_config"]["bots"][0]["title"] == "BotFather"
        create_calls = [call for call in ads.calls if call[0] == "create_ad"]
        assert create_calls
        payload = create_calls[-1][2]
        assert payload["target_type"] == "bots"
        assert payload["target_config"]["bot_ids"] == ["@BotFather"]
    finally:
        await store.close()


async def test_portal_resolves_up_to_hundred_audience_channels(
    tmp_path: Any,
) -> None:
    store, _ads, service, user, _link = await _seed_portal_service(tmp_path)
    try:
        raw = "\n".join(f"@audience_{index:03d}" for index in range(100))
        resolved = await service.resolve_targets(
            raw, user_id=int(user["id"])
        )
        assert resolved["requested"] == 100
        assert len(resolved["channels"]) == 100
        assert resolved["errors"] == []
        with pytest.raises(ToolError) as error:
            await service.resolve_targets(
                raw + "\n@audience_100", user_id=int(user["id"])
            )
        assert error.value.code == "ADS_CHANNEL_LIMIT"
    finally:
        await store.close()


async def test_portal_rejects_user_target_without_countries(tmp_path: Any) -> None:
    store, _ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        with pytest.raises(ToolError) as exc_info:
            await service.create_order(
                int(user["id"]),
                link_id=int(link["id"]),
                title="缺少国家",
                text="这是一条测试广告文案",
                cpm="2",
                budget="10",
                target_type="users",
                target_config=json.dumps({"device": "ios"}),
            )
        assert exc_info.value.code == "PORTAL_TARGET_REQUIRED"
    finally:
        await store.close()


async def test_portal_prefers_account_that_already_advertises_channel(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        first = await service.create_order(
            int(user["id"]),
            link_id=int(link["id"]),
            title="首单",
            text="这是一条测试广告文案",
            cpm="2",
            budget="10",
            target_channels="@target_one\n@target_two",
            show_userpic=False,
        )
        first_row = await store.get_portal_order(int(first["order"]["id"]))
        assert first_row is not None
        assert first_row["ads_account_id"] == "acc-a"

        # @target_two already has an ad under acc-a, so reuse that account
        # instead of the idle acc-b.
        second = await service.create_order(
            int(user["id"]),
            link_id=int(link["id"]),
            title="复用账号",
            text="这是一条测试广告文案",
            cpm="2",
            budget="10",
            target_channels="@target_two",
            show_userpic=False,
        )
        second_row = await store.get_portal_order(int(second["order"]["id"]))
        assert second_row is not None
        assert second_row["ads_account_id"] == "acc-a"

        # @target_one_extra is a different channel, so the least-loaded
        # account still wins.
        third = await service.create_order(
            int(user["id"]),
            link_id=int(link["id"]),
            title="新频道",
            text="这是一条测试广告文案",
            cpm="2",
            budget="10",
            target_channels="@target_one_extra",
            show_userpic=False,
        )
        third_row = await store.get_portal_order(int(third["order"]["id"]))
        assert third_row is not None
        assert third_row["ads_account_id"] == "acc-b"
    finally:
        await store.close()


def test_portal_webapp_login(tmp_path: Any) -> None:
    settings = _settings(tmp_path, recharge_wallet_address="TVFzfuqziBcnYQu4zSJh5JicfEgfhXPrCJ")
    store = ChannelStore(settings.channel_tool_db_path)
    ads = _FakeAds()
    ai = _FakeAI()

    async def setup() -> int:
        await store.init()
        await store.set_web_secret(LOGIN_TOKEN_SETTING, BOT_TOKEN)
        await store.save_portal_recharge_rate(
            price_usdt="0.5", rate_ton_per_usdt="1.99", markup_percent="0.5", source="test",
        )
        user = await store.upsert_portal_user(tg_user_id=42)
        await store.adjust_portal_balance(user["id"], 10, kind="recharge", description="seed")
        link = await store.create_portal_link(
            title="测试频道", url="https://t.me/test_channel", kind="channel",
        )
        await store.assign_portal_link(user["id"], link["id"])
        return int(link["id"])

    link_id = asyncio.run(setup())
    app = _app(settings, store, ads, ai)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            response = client.post(
                "/portal/api/auth/telegram/webapp",
                json={"init_data": _signed_webapp_init_data(tg_id=42)},
            )
            assert response.status_code == 200
            assert response.json()["data"]["user"]["tg_user_id"] == 42
            assert client.get("/portal").status_code == 200
            dashboard = client.get("/portal/api/dashboard").json()["data"]
            assert dashboard["config"]["recharge"]["enabled"] is True
            recharge = client.post("/portal/api/recharge/orders", json={"amount_usdt": "10"})
            assert recharge.status_code == 200
            assert recharge.json()["data"]["order"]["ton_amount"] == "19.9"
            generated = client.post("/portal/api/ai/generate", json={"title": "测试广告"})
            assert generated.status_code == 200
            created = client.post(
                "/portal/api/orders",
                data={
                    "link_id": str(link_id), "title": "测试投流", "text": "测试广告文案",
                    "cpm": "2", "budget": "1", "target_channels": "@target_one",
                },
            )
            assert created.status_code == 200
            order_id = created.json()["data"]["order"]["id"]
            increased = client.post(f"/portal/api/orders/{order_id}/budget", json={"budget": "2"})
            assert increased.status_code == 200
            assert increased.json()["data"]["order"]["budget_input"] == "2"
            replay = client.post(
                "/portal/api/auth/telegram/webapp",
                json={"init_data": _signed_webapp_init_data(tg_id=42)},
            )
            assert replay.status_code == 400

        with TestClient(app, base_url="https://testserver") as client:
            bad = client.post(
                "/portal/api/auth/telegram/webapp",
                json={
                    "init_data": _signed_webapp_init_data(
                        token="999999:other-token"
                    )
                },
            )
            assert bad.status_code == 400
            assert bad.json()["error"]["code"] == "TELEGRAM_LOGIN_INVALID"
    finally:
        asyncio.run(store.close())


def test_portal_user_login_and_admin_flow(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    ads = _FakeAds()
    ai = _FakeAI()
    # Configure the Telegram OAuth bot directly in the store; the signature
    # checks in verify() do not call the Bot API.
    async def setup() -> None:
        await store.init()
        await store.set_web_secret(LOGIN_TOKEN_SETTING, BOT_TOKEN)
        await store.set_web_setting(LOGIN_USERNAME_SETTING, BOT_USERNAME)

    asyncio.run(setup())
    app = _app(settings, store, ads, ai)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            page = client.get("/portal", follow_redirects=False)
            assert page.status_code == 200
            assert "使用 Telegram 登录" in page.text
            login_page = client.get("/portal/login")
            assert login_page.status_code == 200
            assert "使用 Telegram 登录" in login_page.text
            assert "version-check.js" not in login_page.text
            assert client.get("/telegram-web-app.js").status_code == 200
            assert client.get("/portal/api/dashboard").status_code == 401
            assert client.get("/landing.css").status_code == 200
            assert client.get("/landing.js").status_code == 200
            assert client.get("/portal.css").status_code == 200
            landing = client.get("/")
            assert landing.status_code == 200
            assert "mini-login-splash" in landing.text
            assert "/telegram-web-app.js" in landing.text

            current = asset_version()
            version_response = client.get("/version")
            assert version_response.status_code == 200
            assert version_response.json() == {
                "ok": True,
                "version": current,
            }
            assert version_response.headers["cache-control"] == "no-store"
            assert 'name="app-version"' in landing.text
            assert f"/assets/{current}/landing.js" in landing.text
            assert f"/assets/{current}/version-check.js" in landing.text

            versioned = client.get(f"/assets/{current}/landing.js")
            assert versioned.status_code == 200
            assert "immutable" in versioned.headers["cache-control"]
            assert (
                client.get(f"/assets/{current}/version-check.js").status_code
                == 200
            )
            assert (
                client.get("/assets/000000000000/landing.js").status_code
                == 404
            )
            unversioned = client.get("/landing.js")
            assert unversioned.headers["cache-control"] == "no-store"

            dashboard = _login_as(client, 42)
            portal_page = client.get("/portal")
            assert portal_page.status_code == 200
            assert "version-check.js" not in portal_page.text
            user = dashboard["user"]
            assert user["tg_user_id"] == 42
            assert user["balance_ton"] == "0"
            assert dashboard["config"]["ai_price_ton"] == "0.08"
            assert dashboard["config"]["support_username"] == "adstg_service"
            assert (
                dashboard["config"]["support_url"]
                == "https://t.me/adstg_service"
            )
            assert (
                client.get("/api/admin/portal/overview").status_code == 401
            )

            # Admin authentication uses the separate admin cookie.
            assert client.post(
                "/api/auth/login", json={"password": "test-password"}
            ).status_code == 200

            # Seed a local channel so the admin link flow reuses local data
            # instead of calling the Ads API.
            async def seed_channel() -> None:
                await store.cache_channel(
                    channel_id=5551,
                    title="官方频道",
                    username="official_channel",
                    source="test",
                )

            asyncio.run(seed_channel())

            parsed = client.post(
                "/api/admin/portal/links/parse",
                json={"url": "https://t.me/official_channel"},
            )
            assert parsed.status_code == 200
            parsed_data = parsed.json()["data"]
            assert parsed_data["kind"] == "channel"
            assert parsed_data["entity_id"] == 5551
            assert parsed_data["source"] == "local_channel"
            assert parsed_data["exists"] is False

            assigned = client.post(
                f"/api/admin/portal/users/{user['id']}/links",
                json={"url": "https://t.me/official_channel"},
            )
            assert assigned.status_code == 200
            assigned_data = assigned.json()["data"]
            assert len(assigned_data["assigned_links"]) == 1
            link_data = assigned_data["assigned_links"][0]
            assert link_data["entity_id"] == 5551
            assert link_data["username"] == "official_channel"

            # Re-adding the same entity is idempotent.
            again = client.post(
                f"/api/admin/portal/users/{user['id']}/links",
                json={"url": "@official_channel"},
            )
            assert again.status_code == 200
            assert len(again.json()["data"]["assigned_links"]) == 1

            # A bot that is not in the local bot table is resolved through
            # the connected Telegram account and saved as an entity ID.
            bot_assigned = client.post(
                f"/api/admin/portal/users/{user['id']}/links",
                json={"url": "https://t.me/portal_test_bot"},
            )
            assert bot_assigned.status_code == 200
            bot_links = bot_assigned.json()["data"]["assigned_links"]
            assert len(bot_links) == 2
            bot_link = next(
                item for item in bot_links if item["kind"] == "bot"
            )
            assert bot_link["entity_id"] == 9201730751

            # The admin can remove a single link from the user.
            unassigned = client.delete(
                f"/api/admin/portal/users/{user['id']}/links/{bot_link['id']}"
            )
            assert unassigned.status_code == 200
            assert [
                item["id"] for item in unassigned.json()["data"]["assigned_links"]
            ] == [link_data["id"]]

            # A bot already in the local managed-bots table reuses local data
            # and its stable bot ID without any external request.
            async def seed_bot() -> None:
                await store.save_managed_bot(
                    bot_id=777001,
                    username="local_bot",
                    name="本地机器人",
                    token="bot-token",
                    owner_session="owner",
                )

            asyncio.run(seed_bot())
            parsed_bot = client.post(
                "/api/admin/portal/links/parse",
                json={"url": "https://t.me/local_bot"},
            )
            assert parsed_bot.status_code == 200
            assert parsed_bot.json()["data"]["source"] == "local_bot"
            assert parsed_bot.json()["data"]["entity_id"] == 777001

            # Partial updates must not overwrite unrelated fields.
            disabled = client.patch(
                f"/api/admin/portal/links/{link_data['id']}",
                json={"is_active": False},
            )
            assert disabled.status_code == 200
            assert disabled.json()["data"]["kind"] == "channel"
            assert disabled.json()["data"]["is_active"] is False
            enabled = client.patch(
                f"/api/admin/portal/links/{link_data['id']}",
                json={"is_active": True},
            )
            assert enabled.status_code == 200

            assigned = client.put(
                f"/api/admin/portal/users/{user['id']}/links",
                json={"link_ids": [link_data["id"]]},
            )
            assert assigned.status_code == 200

            recharge = client.post(
                f"/api/admin/portal/users/{user['id']}/balance",
                json={"amount": "100", "note": "客户充值"},
            )
            assert recharge.status_code == 200
            assert recharge.json()["data"]["user"]["balance_ton"] == "100"

            # User only sees assigned links.
            links = client.get("/portal/api/links").json()["data"]["links"]
            assert [item["id"] for item in links] == [link_data["id"]]
            assert links[0]["entity_id"] == 5551

            # Target links are parsed in one batch; failures are returned
            # alongside valid channels so the UI can render removable chips.
            targets = client.post(
                "/portal/api/targets/resolve",
                json={"targets": "@target_one\n@tiny_channel"},
            )
            assert targets.status_code == 200
            targets_data = targets.json()["data"]
            assert [item["username"] for item in targets_data["channels"]] == [
                "target_one"
            ]
            assert targets_data["errors"][0]["channel"] == "@tiny_channel"

            # Cached local channel avatars are exposed to the preview.
            async def save_avatar() -> None:
                await store.save_entity_photo(
                    "channel",
                    5551,
                    "avatar",
                    data=b"\x89PNG\r\n\x1a\npreview",
                    media_type="image/png",
                )

            asyncio.run(save_avatar())
            avatar = client.get(
                f"/portal/api/links/{link_data['id']}/avatar"
            )
            assert avatar.status_code == 200
            assert avatar.headers["content-type"] == "image/png"
            assert avatar.content.startswith(b"\x89PNG")

            # AI generation succeeds, charges 0.08 TON, and returns an asset.
            generated = client.post(
                "/portal/api/ai/generate",
                json={
                    "title": "城市夜景",
                    "subtitle": "霓虹灯光",
                    "style": "tech",
                    "layout": "left",
                    "scene": "city_night",
                },
            )
            assert generated.status_code == 200
            generated_data = generated.json()["data"]
            assert generated_data["price_ton"] == "0.08"
            assert generated_data["balance_ton"] == "99.92"
            assert generated_data["asset_id"] > 0
            # The portal must not disclose which provider generated the image.
            assert "provider" not in generated_data
            assert "provider_label" not in generated_data
            assert ai.calls[-1]["title"] == "城市夜景"
            assert ai.calls[-1]["subtitle"] == "霓虹灯光"
            assert ai.calls[-1]["layout"] == "left"
            assert ai.calls[-1]["scene"] == "city_night"
            assert ai.calls[-1]["show_text"] is True

            # Create an order: the portal charges the entered 10 TON but sends
            # 8 TON and CPM 1.6 downstream (0.8 factor).
            created = client.post(
                "/portal/api/orders",
                data={
                    "link_id": str(link_data["id"]),
                    "title": "测试投流",
                    "text": "这是一条测试广告文案",
                    "cpm": "2",
                    "budget": "10",
                    "target_channels": "@target_one\n@target_two",
                    "show_userpic": "true",
                },
            )
            assert created.status_code == 200
            order = created.json()["data"]["order"]
            assert order["budget_input"] == "10"
            assert order["cpm_input"] == "2"
            assert order["status"] == "active"
            # Upstream reserved 8 Gram; the portal shows the user's 10 TON.
            assert order["remaining_budget"] == "10"
            assert created.json()["data"]["balance_ton"] == "89.92"
            create_call = next(
                call for call in ads.calls if call[0] == "create_ad"
            )
            assert create_call[1] == "acc-a"
            assert create_call[2]["initial_budget"] == 8.0
            assert create_call[2]["cpm"] == 1.6
            assert create_call[2]["channel_links"] == (
                "@target_one\n@target_two"
            )

            # The account is recorded for admins, but not exposed to the user.
            assert "ads_account_id" not in order
            admin_orders = client.get(
                "/api/admin/portal/orders", params={"user_id": user["id"]}
            ).json()["data"]["orders"]
            assert admin_orders[0]["ads_account_id"] == "acc-a"
            assert admin_orders[0]["ads_account_title"] == "主账号 A"
            assert admin_orders[0]["source"] == "portal"
            assert admin_orders[0]["remaining_budget"] == "8"

            # Pause and resume while the ad is active.
            paused = client.post(
                f"/portal/api/orders/{order['id']}/pause"
            )
            assert paused.status_code == 200
            assert paused.json()["data"]["order"]["status"] == "paused"
            resumed = client.post(
                f"/portal/api/orders/{order['id']}/resume"
            )
            assert resumed.status_code == 200
            assert resumed.json()["data"]["order"]["status"] == "active"

            # A second order for @target_one reuses acc-a even though it is
            # the more loaded account: that channel already has an ad there.
            second = client.post(
                "/portal/api/orders",
                data={
                    "link_id": str(link_data["id"]),
                    "title": "第二笔投流",
                    "text": "第二条测试广告文案",
                    "cpm": "1",
                    "budget": "5",
                    "target_channels": "@target_one",
                    "show_userpic": "true",
                },
            )
            assert second.status_code == 200
            second_order = second.json()["data"]["order"]
            create_calls = [
                call for call in ads.calls if call[0] == "create_ad"
            ]
            assert create_calls[1][1] == "acc-a"

            # Deleting the second order refunds the 5 TON the user paid.
            deleted2 = client.post(
                f"/portal/api/orders/{second_order['id']}/delete"
            )
            assert deleted2.status_code == 200
            assert deleted2.json()["data"]["refund_ton"] == "4"
            assert deleted2.json()["data"]["balance_ton"] == "88.92"

            # Create user 2 directly so the admin can share the still-active
            # first ad with them.
            async def make_user2() -> dict[str, Any]:
                return await store.upsert_portal_user(
                    tg_user_id=99, username="user99", first_name="Bob"
                )

            user2_row = asyncio.run(make_user2())

            share = client.post(
                "/api/admin/portal/orders/share",
                json={
                    "account_id": "acc-a",
                    "ad_id": 1,
                    "user_id": user2_row["id"],
                    "note": "客户自行管理",
                },
            )
            assert share.status_code == 200
            shared = share.json()["data"]
            assert shared["user_id"] == user2_row["id"]
            assert shared["source"] == "admin_share"

            # Logout user 1 and sign in user 2.
            client.post("/portal/api/auth/logout")
            dashboard2 = _login_as(client, 99)
            user2 = dashboard2["user"]
            assert user2["id"] == user2_row["id"]
            assert client.get(
                f"/portal/api/orders/{order['id']}"
            ).status_code == 404

            shared_orders = client.get("/portal/api/orders").json()["data"][
                "orders"
            ]
            assert [item["id"] for item in shared_orders] == [shared["id"]]
            assert shared_orders[0]["shared"] is True
            assert shared_orders[0]["read_only"] is True
            assert shared_orders[0]["can_copy"] is True
            assert shared_orders[0]["can_remove_share"] is True
            assert shared_orders[0]["can_delete"] is False

            # Shared orders are read-only for the user.
            shared_pause = client.post(
                f"/portal/api/orders/{shared['id']}/pause"
            )
            assert shared_pause.status_code == 403
            assert (
                shared_pause.json()["error"]["code"]
                == "PORTAL_ORDER_READ_ONLY"
            )
            shared_edit = client.post(
                f"/portal/api/orders/{shared['id']}/edit",
                json={"title": "改共享标题"},
            )
            assert shared_edit.status_code == 403
            shared_submit = client.post(
                f"/portal/api/orders/{shared['id']}/submit_review"
            )
            assert shared_submit.status_code == 403

            # Admin revokes the share; the user no longer sees it.
            revoke = client.post(
                f"/api/admin/portal/orders/{shared['id']}/revoke"
            )
            assert revoke.status_code == 200
            assert client.get("/portal/api/orders").json()["data"][
                "orders"
            ] == []

            # Back as user 1: deleting the first order refunds 10 TON.
            client.post("/portal/api/auth/logout")
            _login_as(client, 42)
            deleted = client.post(
                f"/portal/api/orders/{order['id']}/delete"
            )
            assert deleted.status_code == 200
            assert deleted.json()["data"]["refund_ton"] == "8"
            assert deleted.json()["data"]["balance_ton"] == "96.92"
    finally:
        asyncio.run(store.close())


async def test_portal_sync_waits_for_evidence_before_refunding_missing_ad(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        ads.ads.pop((str(row["ads_account_id"]), int(row["ad_id"])))

        synced = await service.get_order(int(user["id"]), order_id)
        assert synced["status"] == "reconciling"
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "90"
        transactions = await store.list_portal_transactions(int(user["id"]))
        refunds = [item for item in transactions if item["kind"] == "refund"]
        assert not refunds

        await service.get_order(int(user["id"]), order_id)
        transactions = await store.list_portal_transactions(int(user["id"]))
        refunds = [item for item in transactions if item["kind"] == "refund"]
        assert not refunds
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "90"
    finally:
        await store.close()


async def test_portal_sync_handles_not_found_and_transient_errors(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])

        ads.get_ad_error = ToolError("ADS_API_ERROR", "temporary", status=502)
        synced = await service.get_order(int(user["id"]), order_id)
        assert synced["status"] == "active"
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "90"
        transactions = await store.list_portal_transactions(int(user["id"]))
        assert not [
            item for item in transactions if item["kind"] == "refund"
        ]

        ads.get_ad_error = ToolError("ADS_NOT_FOUND", "account inaccessible", status=404)
        synced = await service.get_order(int(user["id"]), order_id)
        assert synced["status"] == "active"

        ads.get_ad_error = None
        ads.ads.clear()
        synced = await service.get_order(int(user["id"]), order_id)
        assert synced["status"] == "reconciling"
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "90"
    finally:
        await store.close()


async def test_portal_sync_does_not_refund_admin_share(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        user2 = await store.upsert_portal_user(
            tg_user_id=99, username="user99", first_name="Bob"
        )
        shared = await service.admin_share_ad(
            account_id=str(row["ads_account_id"]),
            ad_id=int(row["ad_id"]),
            user_id=int(user2["id"]),
        )
        ads.ads.pop((str(row["ads_account_id"]), int(row["ad_id"])))

        synced = await service.get_order(int(user2["id"]), int(shared["id"]))
        assert synced["status"] == "deleted"
        user2_row = await store.get_portal_user(int(user2["id"]))
        assert user2_row is not None
        assert user2_row["balance_ton"] == "0"
        transactions = await store.list_portal_transactions(
            int(user2["id"])
        )
        assert not [
            item for item in transactions if item["kind"] == "refund"
        ]
    finally:
        await store.close()


async def test_portal_create_cooldown(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_create_cooldown_seconds=300
    )
    try:
        await _create_portal_order(service, user, link)
        with pytest.raises(ToolError) as error:
            await _create_portal_order(service, user, link)
        assert error.value.code == "PORTAL_RATE_LIMITED"
        assert "该推广链接" in error.value.message
        assert "秒" in error.value.message
        assert error.value.wait_seconds is not None
        assert error.value.wait_seconds > 0
    finally:
        await store.close()


async def test_portal_create_cooldown_is_per_link(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_create_cooldown_seconds=300
    )
    try:
        other_link = await store.create_portal_link(
            title="第二个频道",
            url="https://t.me/second_channel",
            kind="channel",
            entity_id=5552,
            username="second_channel",
            source="test",
        )
        await store.assign_portal_link(
            int(user["id"]), int(other_link["id"])
        )
        await _create_portal_order(service, user, link)
        await _create_portal_order(service, user, other_link)
        with pytest.raises(ToolError) as error:
            await _create_portal_order(service, user, link)
        assert error.value.code == "PORTAL_RATE_LIMITED"
        other_user = await store.upsert_portal_user(
            tg_user_id=77, username="user77", first_name="Bob"
        )
        await store.adjust_portal_balance(
            int(other_user["id"]), 100, kind="recharge", description="seed"
        )
        await store.assign_portal_link(
            int(other_user["id"]), int(link["id"])
        )
        await _create_portal_order(service, other_user, link)
    finally:
        await store.close()


async def test_portal_edit_cooldown(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_edit_cooldown_seconds=300
    )
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        await service.update_order(
            int(user["id"]), order_id, title="新标题"
        )
        with pytest.raises(ToolError) as error:
            await service.update_order(
                int(user["id"]), order_id, title="再次修改"
            )
        assert error.value.code == "PORTAL_RATE_LIMITED"
    finally:
        await store.close()


async def test_portal_submit_cooldown_counts_create(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_submit_cooldown_seconds=300
    )
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        with pytest.raises(ToolError) as error:
            await service.order_action(
                int(user["id"]), order_id, "submit_review"
            )
        assert error.value.code == "PORTAL_RATE_LIMITED"
        assert error.value.wait_seconds is not None
        assert error.value.wait_seconds > 0
    finally:
        await store.close()


async def test_portal_review_limit_24h(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_review_limit_24h=1
    )
    try:
        await _create_portal_order(service, user, link)
        with pytest.raises(ToolError) as error:
            await _create_portal_order(service, user, link)
        assert error.value.code == "PORTAL_REVIEW_LIMIT"
        assert "该推广链接" in error.value.message
        assert "1 次" in error.value.message
        assert error.value.wait_seconds is not None
        assert error.value.wait_seconds > 0
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "90"
    finally:
        await store.close()


async def test_portal_review_limit_24h_is_per_link(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_review_limit_24h=1
    )
    try:
        other_link = await store.create_portal_link(
            title="第二个频道",
            url="https://t.me/second_channel",
            kind="channel",
            entity_id=5552,
            username="second_channel",
            source="test",
        )
        await store.assign_portal_link(
            int(user["id"]), int(other_link["id"])
        )
        await _create_portal_order(service, user, link)
        await _create_portal_order(service, user, other_link)
        with pytest.raises(ToolError) as error:
            await _create_portal_order(service, user, other_link)
        assert error.value.code == "PORTAL_REVIEW_LIMIT"
    finally:
        await store.close()


async def test_portal_review_limit_not_shared_across_users_same_link(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_review_limit_24h=1
    )
    try:
        other_user = await store.upsert_portal_user(
            tg_user_id=77, username="user77", first_name="Bob"
        )
        await store.adjust_portal_balance(
            int(other_user["id"]), 100, kind="recharge", description="seed"
        )
        await store.assign_portal_link(
            int(other_user["id"]), int(link["id"])
        )
        await _create_portal_order(service, user, link)
        # Different users promoting the same link do not share the quota.
        await _create_portal_order(service, other_user, link)
        with pytest.raises(ToolError) as error:
            await _create_portal_order(service, user, link)
        assert error.value.code == "PORTAL_REVIEW_LIMIT"
    finally:
        await store.close()


async def test_portal_link_ad_limit_blocks_until_deleted(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_max_ads_per_link=2
    )
    try:
        first = await _create_portal_order(service, user, link, budget="1")
        await _create_portal_order(service, user, link, budget="1")
        with pytest.raises(ToolError) as error:
            await _create_portal_order(service, user, link, budget="1")
        assert error.value.code == "PORTAL_LINK_AD_LIMIT"
        assert "测试频道" in error.value.message
        assert "2 条" in error.value.message
        assert "删除" in error.value.message
        await service.order_action(
            int(user["id"]), int(first["order"]["id"]), "delete"
        )
        created = await _create_portal_order(service, user, link, budget="1")
        assert int(created["order"]["id"]) > int(first["order"]["id"])
    finally:
        await store.close()


async def test_portal_link_ad_limit_is_per_user_and_link(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_max_ads_per_link=1
    )
    try:
        other_link = await store.create_portal_link(
            title="第二个频道",
            url="https://t.me/second_channel",
            kind="channel",
            entity_id=5552,
            username="second_channel",
            source="test",
        )
        await store.assign_portal_link(
            int(user["id"]), int(other_link["id"])
        )
        other_user = await store.upsert_portal_user(
            tg_user_id=77, username="user77", first_name="Bob"
        )
        await store.adjust_portal_balance(
            int(other_user["id"]), 100, kind="recharge", description="seed"
        )
        await store.assign_portal_link(
            int(other_user["id"]), int(link["id"])
        )
        await _create_portal_order(service, user, link, budget="1")
        # Same user on another link has its own capacity.
        await _create_portal_order(service, user, other_link, budget="1")
        # Another user on the same link has their own capacity.
        await _create_portal_order(service, other_user, link, budget="1")
        with pytest.raises(ToolError) as error:
            await _create_portal_order(service, other_user, link, budget="1")
        assert error.value.code == "PORTAL_LINK_AD_LIMIT"
        links = await service.list_links(int(other_user["id"]))
        assert links[0]["ad_count"] == 1
    finally:
        await store.close()


async def test_portal_action_events_migration_backfills_link_id(
    tmp_path: Any,
) -> None:
    db_path = tmp_path / "channel_tool.db"
    store = ChannelStore(str(db_path))
    await store.init()
    await store.close()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DROP TABLE portal_action_events")
        conn.execute(
            "CREATE TABLE portal_action_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id INTEGER NOT NULL, order_id INTEGER, "
            "action TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO portal_orders "
            "(id, user_id, link_id, created_at, updated_at) "
            "VALUES (7, 1, 3, '2026-01-01T00:00:00+00:00', "
            "'2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO portal_action_events "
            "(user_id, order_id, action, created_at) "
            "VALUES (1, 7, 'create', '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()
    finally:
        conn.close()
    store = ChannelStore(str(db_path))
    await store.init()
    try:
        row = store._conn.execute(
            "SELECT link_id FROM portal_action_events"
        ).fetchone()
        assert row is not None
        assert int(row["link_id"]) == 3
    finally:
        await store.close()


async def test_portal_review_limit_counts_submit(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path,
        portal_review_limit_24h=2,
        portal_submit_cooldown_seconds=0,
    )
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        await service.order_action(
            int(user["id"]), order_id, "submit_review"
        )
        with pytest.raises(ToolError) as error:
            await service.order_action(
                int(user["id"]), order_id, "submit_review"
            )
        assert error.value.code == "PORTAL_REVIEW_LIMIT"
        assert "2 次" in error.value.message
    finally:
        await store.close()


@pytest.mark.parametrize("code", ["ADS_API_ERROR", "ADS_PHOTO_UPLOAD_FAILED", "ADS_NETWORK_ERROR"])
async def test_create_failure_releases_quota_and_reuses_request_key(
    tmp_path: Any, code: str,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_create_cooldown_seconds=300, portal_review_limit_24h=1,
    )
    user_id = int(user["id"])
    params = {
        "link_id": int(link["id"]), "title": "测试广告", "text": "测试文案",
        "cpm": "2", "budget": "10", "target_channels": "@target_one",
        "request_key": "same-client-key-on-retry",
    }
    try:
        if code == "ADS_NETWORK_ERROR":
            ads.create_ad_error = ToolError("ADS_NETWORK_ERROR", "timeout", status=502)
            pending = await service.create_order(user_id, **params)
            old_id = pending["order"]["id"]
            await service.admin_reconcile_order(
                old_id, action="refund_creation", actor="telegram:100", note="上游确认未创建",
            )
        else:
            ads.create_ad_error = ToolError(
                code, "create preparation failed", status=502,
                details={"api_code": "INVALID_TARGET"} if code == "ADS_API_ERROR" else None,
            )
            with pytest.raises(ToolError) as error:
                await service.create_order(user_id, **params)
            assert error.value.code == code
            (old,) = await store.list_portal_orders(user_id=user_id)
            old_id = old["id"]

        old = await store.get_portal_order(old_id)
        assert old and old["status"] == "failed" and old["request_key"] is None
        balance = await store.get_portal_user(user_id)
        assert balance and balance["balance_ton"] == "100"
        ads.create_ad_error = None
        retry = await service.create_order(user_id, **params)
        assert retry["order"]["id"] != old_id
        assert retry["order"]["status"] == "active"
        assert retry["balance_ton"] == "90"
    finally:
        await store.close()


async def test_portal_edit_failure_does_not_consume_cooldown(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_edit_cooldown_seconds=300
    )
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        ads.edit_ad_error = ToolError(
            "ADS_API_ERROR", "boom", status=502
        )
        with pytest.raises(ToolError):
            await service.update_order(
                int(user["id"]), order_id, title="失败修改"
            )
        ads.edit_ad_error = None
        updated = await service.update_order(
            int(user["id"]), order_id, title="成功修改"
        )
        assert updated["order"]["title"] == "成功修改"
    finally:
        await store.close()


async def test_portal_submit_failure_does_not_consume_quota(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path,
        portal_review_limit_24h=2,
        portal_submit_cooldown_seconds=0,
    )
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        ads.ad_action_error = ToolError(
            "ADS_API_ERROR", "boom", status=502
        )
        with pytest.raises(ToolError):
            await service.order_action(
                int(user["id"]), order_id, "submit_review"
            )
        ads.ad_action_error = None
        updated = await service.order_action(
            int(user["id"]), order_id, "submit_review"
        )
        assert updated["order"]["status"] == "in_review"
    finally:
        await store.close()


async def test_portal_transactions_can_be_limited_by_time(
    tmp_path: Any,
) -> None:
    store = ChannelStore(str(tmp_path / "portal.db"))
    await store.init()
    try:
        user = await store.upsert_portal_user(
            tg_user_id=99, username="since_user", first_name="Since"
        )
        await store.adjust_portal_balance(
            int(user["id"]), 10, kind="recharge", description="seed"
        )
        uid = int(user["id"])
        assert await store.list_portal_transactions(uid)
        future = (
            datetime.now(UTC) + timedelta(days=1)
        ).isoformat(timespec="seconds")
        assert await store.list_portal_transactions(uid, since=future) == []
        past = (
            datetime.now(UTC) - timedelta(days=1)
        ).isoformat(timespec="seconds")
        assert len(await store.list_portal_transactions(uid, since=past)) == 1
    finally:
        await store.close()


async def test_portal_user_delete_refund_records_order_id(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        result = await service.order_action(
            int(user["id"]), order_id, "delete"
        )
        assert result["refund_ton"] == "8"
        assert result["balance_ton"] == "98"
        transactions = await store.list_portal_transactions(int(user["id"]))
        refunds = [item for item in transactions if item["kind"] == "refund"]
        assert len(refunds) == 1
        assert int(refunds[0]["order_id"]) == order_id
    finally:
        await store.close()


async def test_portal_shared_order_is_read_only_and_removable(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        ads.ads[("acc-a", 9001)] = _shared_ad()
        shared = await service.admin_share_ad(
            account_id="acc-a",
            ad_id=9001,
            user_id=int(user["id"]),
        )
        shared_id = int(shared["id"])
        assert shared["shared"] is True
        assert shared["read_only"] is True
        assert shared["can_copy"] is True
        assert shared["can_remove_share"] is True
        assert shared["can_add_budget"] is False
        assert shared["can_delete"] is False

        for action in ("pause", "resume", "submit_review"):
            with pytest.raises(ToolError) as error:
                await service.order_action(
                    int(user["id"]), shared_id, action
                )
            assert error.value.code == "PORTAL_ORDER_READ_ONLY"
        with pytest.raises(ToolError) as error:
            await service.update_order(
                int(user["id"]), shared_id, title="不能改"
            )
        assert error.value.code == "PORTAL_ORDER_READ_ONLY"
        with pytest.raises(ToolError) as error:
            await service.add_order_budget(
                int(user["id"]), shared_id, "20"
            )
        assert error.value.code == "PORTAL_ORDER_READ_ONLY"

        removed = await service.order_action(
            int(user["id"]), shared_id, "remove_share"
        )
        assert removed["removed"] is True
        assert removed["order"]["status"] == "revoked"
        assert ("acc-a", 9001) in ads.ads
        row = await store.get_portal_order(shared_id)
        assert row is not None
        assert row["status"] == "revoked"
        assert row["revoked_at"] is not None
        assert str(row["remaining_budget"]) == "0.1"
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "100"
        orders = await store.list_portal_orders(user_id=int(user["id"]))
        assert all(int(item["id"]) != shared_id for item in orders)
        transactions = await store.list_portal_transactions(int(user["id"]))
        assert not [
            item for item in transactions if item["kind"] == "refund"
        ]

        again = await service.admin_share_ad(
            account_id="acc-a",
            ad_id=9001,
            user_id=int(user["id"]),
        )
        assert int(again["id"]) != shared_id
        removed_by_delete = await service.order_action(
            int(user["id"]), int(again["id"]), "delete"
        )
        assert removed_by_delete["removed"] is True
        assert ("acc-a", 9001) in ads.ads
    finally:
        await store.close()


async def test_portal_copy_shared_order_locks_text_and_image(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        ads.ads[("acc-a", 9001)] = _shared_ad()
        shared = await service.admin_share_ad(
            account_id="acc-a",
            ad_id=9001,
            user_id=int(user["id"]),
        )
        copied = await service.create_order_from_shared(
            int(user["id"]),
            int(shared["id"]),
            link_id=int(link["id"]),
            title="我的复制投放",
            cpm="2",
            budget="10",
            target_channels="@target_one",
        )
        order = copied["order"]
        order_id = int(order["id"])
        assert order["locked_content"] is True
        assert order["shared"] is False
        assert order["can_add_budget"] is True
        assert order["text"] == "这是一条官方样板文案"
        assert order["title"] == "我的复制投放"
        assert copied["balance_ton"] == "90"
        row = await store.get_portal_order(order_id)
        assert row is not None
        assert int(row["copy_of_order_id"]) == int(shared["id"])
        assert row["photo_asset_id"] is not None
        assert str(row["text"]) == "这是一条官方样板文案"

        updated = await service.update_order(
            int(user["id"]), order_id, title="改订单名", cpm="3"
        )
        assert updated["order"]["title"] == "改订单名"
        assert updated["order"]["cpm_input"] == "3"
        with pytest.raises(ToolError) as error:
            await service.update_order(
                int(user["id"]), order_id, text="尝试改文案"
            )
        assert error.value.code == "PORTAL_ORDER_TEXT_LOCKED"

        added = await service.add_order_budget(
            int(user["id"]), order_id, "20"
        )
        assert added["order"]["budget_input"] == "20"
        assert added["balance_ton"] == "80"
    finally:
        await store.close()


async def test_portal_add_budget_without_review(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path,
        portal_create_cooldown_seconds=300,
        portal_edit_cooldown_seconds=300,
        portal_review_limit_24h=1,
    )
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        ad = ads.ads[(str(row["ads_account_id"]), int(row["ad_id"]))]
        ad["status"] = "stopped"
        ad["is_paused"] = False
        await store.update_portal_order(
            order_id, status="stopped", upstream_status="stopped"
        )

        result = await service.add_order_budget(
            int(user["id"]), order_id, "20"
        )
        assert result["added_ton"] == "10"
        assert result["balance_ton"] == "80"
        assert result["order"]["budget_input"] == "20"
        assert result["order"]["budget_ordered"] == "16"
        assert result["order"]["remaining_budget"] == "20"
        assert result["order"]["status"] == "active"
        calls = [
            call for call in ads.calls if call[0] == "increase_ad_budget"
        ]
        assert len(calls) == 1
        assert calls[0][1] == "acc-a"
        assert calls[0][2] == int(row["ad_id"])
        assert calls[0][3] == 8.0
        assert calls[0][4].startswith("portal-budget-")
    finally:
        await store.close()


async def test_portal_add_budget_validates_and_refunds_on_failure(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        with pytest.raises(ToolError) as error:
            await service.add_order_budget(
                int(user["id"]), order_id, "5"
            )
        assert error.value.code == "PORTAL_BUDGET_NOT_INCREASE"
        assert not [
            call for call in ads.calls if call[0] == "increase_ad_budget"
        ]

        ads.increase_ad_budget_error = ToolError(
            "ADS_API_ERROR", "invalid amount", status=502, details={"api_code": "INVALID_AMOUNT"}
        )
        with pytest.raises(ToolError) as error:
            await service.add_order_budget(
                int(user["id"]), order_id, "20"
            )
        assert error.value.code == "ADS_API_ERROR"
        assert await store.get_portal_budget_change(order_id) is None
        ads.increase_ad_budget_error = None
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "90"
        row = await store.get_portal_order(order_id)
        assert row is not None
        assert str(row["budget_input"]) == "10"
        assert str(row["budget_ordered"]) == "8"
    finally:
        await store.close()


async def test_portal_add_budget_requires_balance(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(
            service, user, link, budget="99"
        )
        order_id = int(created["order"]["id"])
        with pytest.raises(ToolError) as error:
            await service.add_order_budget(
                int(user["id"]), order_id, "109"
            )
        assert error.value.code == "PORTAL_BALANCE_LOW"
        assert not [
            call for call in ads.calls if call[0] == "increase_ad_budget"
        ]
        row = await store.get_portal_order(order_id)
        assert row is not None
        assert str(row["budget_input"]) == "99"
    finally:
        await store.close()


async def test_admin_transfer_charges_only_remaining_budget(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        ads.ads[("acc-a", 9101)] = {
            **_shared_ad(9101),
            "status": "paused",
            "is_paused": True,
            "spent_budget": 1.2,
            "remaining_budget": 0.4,
        }
        quote = await service.admin_transfer_quote(
            "acc-a", 9101, int(user["id"])
        )
        assert quote["factor"] == "0.8"
        assert quote["spent_user"] == "1.5"
        assert quote["remaining_user"] == "0.5"
        assert quote["budget_user"] == "2"
        assert quote["transfer_price"] == "0.5"
        assert quote["platform_subsidy"] == "1.5"

        transferred = await service.admin_transfer_ad(
            account_id="acc-a",
            ad_id=9101,
            user_id=int(user["id"]),
            note="客户接手",
        )
        order_id = int(transferred["id"])
        assert transferred["source"] == "admin_transfer"
        assert transferred["transferred"] is True
        assert transferred["read_only"] is False
        assert transferred["can_delete"] is True
        assert transferred["can_add_budget"] is True
        assert transferred["budget_input"] == "2"
        assert transferred["spent_budget"] == "1.2"
        assert transferred["remaining_budget"] == "0.4"
        assert transferred["transfer_price_ton"] == "0.5"
        assert transferred["platform_subsidy_ton"] == "1.5"
        assert transferred["pricing_factor"] == "0.8"
        assert transferred["target_channels"] == ["@target_one"]

        user_links = await service.list_links(int(user["id"]))
        by_url = {str(item["url"]): item for item in user_links}
        assert "https://t.me/official_channel" in by_url
        assert by_url["https://t.me/official_channel"]["title"] == "官方频道"
        assert transferred["link_id"] == by_url["https://t.me/official_channel"]["id"]
        transferred_row = await store.get_portal_order(order_id)
        assert transferred_row is not None
        assert transferred_row["link_id"] == by_url["https://t.me/official_channel"]["id"]

        user_view = await service.get_order(int(user["id"]), order_id)
        assert user_view["transferred"] is True
        assert user_view["budget_input"] == "2"
        assert user_view["spent_budget"] == "1.5"
        assert user_view["remaining_budget"] == "0.5"

        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "99.5"
        transactions = await store.list_portal_transactions(int(user["id"]))
        orders = [
            item for item in transactions if item["kind"] == "order"
        ]
        assert orders[-1]["amount_ton"] == "-0.5"

        deleted = await service.order_action(
            int(user["id"]), order_id, "delete"
        )
        assert deleted["refund_ton"] == "0.4"
        assert deleted["balance_ton"] == "99.9"
        row = await store.get_portal_order(order_id)
        assert row is not None
        assert row["status"] == "deleted"
    finally:
        await store.close()


async def test_admin_transfer_assigns_website_link_without_resolving(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        ads.ads[("acc-a", 9105)] = {
            **_shared_ad(9105),
            "promote_url": "https://shop.example.com/offer",
            "status": "paused",
            "is_paused": True,
            "spent_budget": 0.4,
            "remaining_budget": 0.4,
        }
        transferred = await service.admin_transfer_ad(
            account_id="acc-a",
            ad_id=9105,
            user_id=int(user["id"]),
        )
        user_links = await service.list_links(int(user["id"]))
        by_url = {str(item["url"]): item for item in user_links}
        assert "https://shop.example.com/offer" in by_url
        assert by_url["https://shop.example.com/offer"]["title"] == (
            "shop.example.com"
        )
        assert transferred["link_id"] == by_url[
            "https://shop.example.com/offer"
        ]["id"]
    finally:
        await store.close()


async def test_admin_transfer_rejects_active_ad(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        ads.ads[("acc-a", 9102)] = {
            **_shared_ad(9102),
            "status": "active",
            "is_paused": False,
        }
        with pytest.raises(ToolError) as error:
            await service.admin_transfer_quote(
                "acc-a", 9102, int(user["id"])
            )
        assert error.value.code == "PORTAL_AD_ACTIVE"
    finally:
        await store.close()


async def test_admin_transfer_allows_negative_balance(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        await store.adjust_portal_balance(
            int(user["id"]),
            "-99.9",
            kind="adjust",
            description="drain",
        )
        ads.ads[("acc-a", 9103)] = {
            **_shared_ad(9103),
            "status": "paused",
            "is_paused": True,
            "spent_budget": 1.2,
            "remaining_budget": 0.4,
        }
        transferred = await service.admin_transfer_ad(
            account_id="acc-a",
            ad_id=9103,
            user_id=int(user["id"]),
        )
        assert transferred["transferred"] is True
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "-0.4"
    finally:
        await store.close()


async def test_admin_revoke_transfer_refunds_remaining(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        ads.ads[("acc-a", 9104)] = {
            **_shared_ad(9104),
            "status": "paused",
            "is_paused": True,
            "spent_budget": 1.2,
            "remaining_budget": 0.4,
        }
        transferred = await service.admin_transfer_ad(
            account_id="acc-a",
            ad_id=9104,
            user_id=int(user["id"]),
        )
        order_id = int(transferred["id"])
        revoked = await service.admin_revoke_share(order_id)
        assert revoked["status"] == "revoked"
        assert revoked["transferred"] is True
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "99.9"
        row = await store.get_portal_order(order_id)
        assert row is not None
        assert row["revoked_at"] is not None
    finally:
        await store.close()


async def test_portal_order_can_be_created_on_hold(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(
            service, user, link, is_paused=True
        )
        assert created["order"]["status"] == "paused"
        assert created["order"]["hold_after_review"] is True
        create_calls = [call for call in ads.calls if call[0] == "create_ad"]
        assert create_calls
        kwargs = create_calls[-1][2]
        assert kwargs["is_paused"] is True
        assert kwargs["submit_for_review"] is False
        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "90"
    finally:
        await store.close()


async def test_on_hold_order_is_paused_after_approval(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(
            service, user, link, is_paused=True
        )
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        account_id = str(row["ads_account_id"])
        ad_id = int(row["ad_id"])
        ad = ads.ads[(account_id, ad_id)]
        # Simulate Telegram approving and activating the ad after review.
        ad["status"] = "active"
        ad["is_paused"] = False

        synced = await service.get_order(int(user["id"]), order_id)
        assert synced["status"] == "paused"
        assert synced["hold_after_review"] is True
        assert ("ad_action", account_id, ad_id, "pause") in ads.calls

        resumed = await service.order_action(
            int(user["id"]), order_id, "resume"
        )
        assert resumed["order"]["hold_after_review"] is False
        row = await store.get_portal_order(order_id)
        assert row is not None
        assert int(row["hold_after_review"]) == 0
    finally:
        await store.close()


async def test_portal_create_validates_link_and_newlines(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        bad_link = await store.create_portal_link(
            title="坏链接",
            url="ftp://example.test/ad",
            kind="channel",
            entity_id=9999,
            username="bad_link",
            source="test",
        )
        await store.assign_portal_link(int(user["id"]), int(bad_link["id"]))
        with pytest.raises(ToolError) as error:
            await service.create_order(
                int(user["id"]),
                link_id=int(bad_link["id"]),
                title="测试广告",
                text="这是一条测试广告文案",
                cpm="2",
                budget="10",
                target_channels="@target_one",
                show_userpic=False,
            )
        assert error.value.code == "ADS_URL_INVALID"

        with pytest.raises(ToolError) as error:
            await service.create_order(
                int(user["id"]),
                link_id=int(link["id"]),
                title="测试广告",
                text="第一行\n第二行",
                cpm="2",
                budget="10",
                target_channels="@target_one",
                show_userpic=False,
            )
        assert error.value.code == "ADS_TEXT_NEWLINES"

        user_row = await store.get_portal_user(int(user["id"]))
        assert user_row is not None
        assert user_row["balance_ton"] == "100"
    finally:
        await store.close()


def test_admin_transfer_api(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    ads = _FakeAds()
    ai = _FakeAI()

    async def setup() -> dict[str, Any]:
        await store.init()
        user = await store.upsert_portal_user(
            tg_user_id=77, username="transfer77", first_name="T"
        )
        await store.adjust_portal_balance(
            int(user["id"]), 10, kind="recharge", description="seed"
        )
        return user

    user = asyncio.run(setup())
    app = _app(settings, store, ads, ai)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            ads.ads[("acc-a", 9201)] = {
                **_shared_ad(9201),
                "status": "paused",
                "is_paused": True,
                "spent_budget": 1.2,
                "remaining_budget": 0.4,
            }
            assert client.post(
                "/api/auth/login", json={"password": "test-password"}
            ).status_code == 200
            quote = client.get(
                "/api/admin/portal/orders/transfer-quote",
                params={
                    "account_id": "acc-a",
                    "ad_id": 9201,
                    "user_id": int(user["id"]),
                },
            )
            assert quote.status_code == 200
            data = quote.json()["data"]
            assert data["transfer_price"] == "0.5"
            assert data["platform_subsidy"] == "1.5"
            transferred = client.post(
                "/api/admin/portal/orders/transfer",
                json={
                    "account_id": "acc-a",
                    "ad_id": 9201,
                    "user_id": int(user["id"]),
                },
            )
            assert transferred.status_code == 200
            order = transferred.json()["data"]
            assert order["source"] == "admin_transfer"
            assert order["transferred"] is True
            assert order["transfer_price_ton"] == "0.5"
            overview = client.get("/api/admin/portal/overview")
            assert overview.status_code == 200
            assert any(
                item["id"] == order["id"]
                for item in overview.json()["data"]["recent_orders"]
            )
    finally:
        asyncio.run(store.close())


async def test_approved_order_can_edit_only_allowed_fields(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        account_id = str(row["ads_account_id"])
        ad_id = int(row["ad_id"])
        ads.ads[(account_id, ad_id)]["status"] = "active"
        ads.ads[(account_id, ad_id)]["is_paused"] = False
        await service.get_order(int(user["id"]), order_id)

        with pytest.raises(ToolError) as error:
            await service.update_order(
                int(user["id"]), order_id, text="审核后改文案"
            )
        assert error.value.code == "PORTAL_ORDER_TEXT_LOCKED"

        edited = await service.update_order(
            int(user["id"]),
            order_id,
            title="新标题",
            cpm="3",
            impression_frequency=3,
        )
        assert edited["order"]["title"] == "新标题"
        assert edited["order"]["cpm_input"] == "3"
        assert edited["order"]["impression_frequency"] == 3
    finally:
        await store.close()


async def test_in_review_order_can_add_budget_but_not_edit(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        account_id = str(row["ads_account_id"])
        ad_id = int(row["ad_id"])
        ads.ads[(account_id, ad_id)]["status"] = "in_review"
        ads.ads[(account_id, ad_id)]["is_paused"] = True
        synced = await service.get_order(int(user["id"]), order_id)
        assert synced["status"] == "in_review"

        with pytest.raises(ToolError) as error:
            await service.update_order(
                int(user["id"]), order_id, title="审核中改名"
            )
        assert error.value.code == "PORTAL_ORDER_IN_REVIEW"

        added = await service.add_order_budget(int(user["id"]), order_id, "20")
        assert added["added_ton"] == "10"
        assert added["order"]["budget_input"] == "20"
        assert added["order"]["status"] == "in_review"
        assert added["balance_ton"] == "80"
        calls = [
            call for call in ads.calls if call[0] == "increase_ad_budget"
        ]
        assert len(calls) == 1
    finally:
        await store.close()


async def test_declined_order_can_edit_text(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        account_id = str(row["ads_account_id"])
        ad_id = int(row["ad_id"])
        ads.ads[(account_id, ad_id)]["status"] = "declined"
        ads.ads[(account_id, ad_id)]["is_paused"] = False
        synced = await service.get_order(int(user["id"]), order_id)
        assert synced["status"] == "declined"

        edited = await service.update_order(
            int(user["id"]),
            order_id,
            title="修改后的标题",
            text="修改后的文案",
            cpm="2.5",
        )
        assert edited["order"]["title"] == "修改后的标题"
        assert edited["order"]["text"] == "修改后的文案"
        assert edited["order"]["cpm_input"] == "2.5"
    finally:
        await store.close()


async def test_declined_order_can_change_link(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        other = await store.create_portal_link(
            title="另一个频道",
            url="https://t.me/other_channel",
            kind="channel",
            entity_id=7777,
            username="other_channel",
            source="test",
        )
        await store.assign_portal_link(int(user["id"]), int(other["id"]))
        created = await _create_portal_order(service, user, link)
        order_id = int(created["order"]["id"])
        row = await store.get_portal_order(order_id)
        assert row is not None
        account_id = str(row["ads_account_id"])
        ad_id = int(row["ad_id"])
        ads.ads[(account_id, ad_id)]["status"] = "declined"
        ads.ads[(account_id, ad_id)]["is_paused"] = False
        await service.get_order(int(user["id"]), order_id)

        edited = await service.update_order(
            int(user["id"]), order_id, link_id=int(other["id"])
        )
        assert edited["order"]["link_title"] == "另一个频道"
        assert edited["order"]["promote_url"] == "https://t.me/other_channel"
        edit_calls = [call for call in ads.calls if call[0] == "edit_ad"]
        assert edit_calls
        assert edit_calls[-1][3]["promote_url"] == "https://t.me/other_channel"
    finally:
        await store.close()


async def test_creation_replay_reuses_order_and_preserves_ad_after_review_error(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    original_create = ads.create_ad

    async def create_draft(account_id: str, **kwargs: Any) -> dict[str, Any]:
        ad = await original_create(account_id, **kwargs)
        ads.ads[(account_id, int(ad["ad_id"]))]["status"] = "ready_for_review"
        return ad | {"status": "ready_for_review"}

    ads.create_ad = create_draft  # type: ignore[method-assign]
    ads.ad_action_error = ToolError("ADS_NETWORK_ERROR", "timeout", status=502)
    params = {
        "link_id": int(link["id"]), "title": "测试广告", "text": "测试文案",
        "cpm": "2", "budget": "10", "target_channels": "@target_one",
        "request_key": "create-test-request-key",
    }
    try:
        created = await service.create_order(int(user["id"]), **params)
        repeated = await service.create_order(int(user["id"]), **params)
        row = await store.get_portal_order(created["order"]["id"])
        assert row is not None and row["ad_id"]
        assert created["order"]["status"] == "ready_for_review"
        assert repeated["order"]["id"] == created["order"]["id"]
        assert repeated["balance_ton"] == "90"
        assert len(ads.ads) == 1
    finally:
        await store.close()


async def test_creation_timeout_keeps_funds_in_reconciliation(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    original_create = ads.create_ad

    async def lose_response(account_id: str, **kwargs: Any) -> dict[str, Any]:
        await original_create(account_id, **kwargs)
        raise ToolError("ADS_NETWORK_ERROR", "timeout", status=502)

    ads.create_ad = lose_response  # type: ignore[method-assign]
    try:
        result = await _create_portal_order(service, user, link)
        assert result["order"]["status"] == "reconciling"
        assert result["balance_ton"] == "90"
        assert len(ads.ads) == 1
        (_, ad_id), = ads.ads
        resolved = await service.admin_reconcile_order(
            result["order"]["id"], action="attach_ad", ad_id=ad_id,
            actor="telegram:100", note="核对 Telegram Ads 后关联",
        )
        assert resolved["ad_id"] == ad_id
        assert resolved["status"] == "active"
    finally:
        await store.close()


async def test_concurrent_budget_requests_only_debit_once(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        created = await _create_portal_order(service, user, link)
        order_id = created["order"]["id"]
        results = await asyncio.gather(
            service.add_order_budget(int(user["id"]), order_id, "20"),
            service.add_order_budget(int(user["id"]), order_id, "20"),
            return_exceptions=True,
        )
        assert all(isinstance(result, dict) and result["balance_ton"] == "80" for result in results)
        assert sum(call[0] == "increase_ad_budget" for call in ads.calls) == 1
        row = await store.get_portal_order(order_id)
        account = await store.get_portal_user(int(user["id"]))
        assert row is not None and row["budget_input"] == "20"
        assert account is not None and account["balance_ton"] == "80"
    finally:
        await store.close()


async def test_budget_timeout_retry_reuses_key_and_debit(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    original_increase = ads.increase_ad_budget
    upstream_results: dict[str, dict[str, Any]] = {}

    async def lose_response_once(account_id: str, ad_id: int, amount: float, **kwargs: Any) -> dict:
        key = kwargs["idempotency_key"]
        if key in upstream_results:
            return upstream_results[key]
        upstream_results[key] = await original_increase(account_id, ad_id, amount, **kwargs)
        raise ToolError("ADS_NETWORK_ERROR", "timeout", status=502)

    ads.increase_ad_budget = lose_response_once  # type: ignore[method-assign]
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        with pytest.raises(ToolError) as first:
            await service.add_order_budget(int(user["id"]), order_id, "20")
        assert first.value.code == "PORTAL_BUDGET_PENDING"
        result = await service.add_order_budget(int(user["id"]), order_id, "20")
        assert len(upstream_results) == 1
        assert result["balance_ton"] == "80"
        assert result["order"]["budget_input"] == "20"
    finally:
        await store.close()


async def test_delete_retry_uses_durably_recorded_withdrawal(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    original_delete = ads.delete_ad

    async def fail_after_withdrawal(account_id: str, ad_id: int, **kwargs: Any) -> dict[str, Any]:
        ad = ads.ads[(account_id, ad_id)]
        if kwargs["returned_budget"] is None:
            await kwargs["before_withdrawal"](ad["remaining_budget"])
            await kwargs["after_withdrawal"](ad["remaining_budget"])
            ad["remaining_budget"] = 0
            raise ToolError("ADS_DELETE_FAILED", "timeout", status=502)
        return await original_delete(account_id, ad_id, **kwargs)

    ads.delete_ad = fail_after_withdrawal  # type: ignore[method-assign]
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        with pytest.raises(ToolError):
            await service.order_action(int(user["id"]), order_id, "delete")
        result = await service.order_action(int(user["id"]), order_id, "delete")
        assert result["refund_ton"] == "8"
        assert result["balance_ton"] == "98"
    finally:
        await store.close()


async def test_stopped_order_resumes_in_background_and_stale_write_cannot_restore_deleted(
    tmp_path: Any,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        row = await store.get_portal_order(order_id)
        assert row is not None
        ads.ads[(row["ads_account_id"], row["ad_id"])]["status"] = "stopped"
        await service.admin_sync_all()
        stopped = await store.get_portal_order(order_id)
        assert stopped is not None and stopped["status"] == "stopped"
        ads.ads[(row["ads_account_id"], row["ad_id"])]["status"] = "active"
        assert await service.admin_sync_all() == 1
        resumed = await store.get_portal_order(order_id)
        assert resumed is not None and resumed["status"] == "active"
        await service.order_action(int(user["id"]), order_id, "delete")
        await store.update_portal_order(
            order_id, expected_version=resumed["version"], status="active"
        )
        closed = await store.get_portal_order(order_id)
        assert closed is not None and closed["status"] == "deleted"
    finally:
        await store.close()


@pytest.mark.parametrize(("factor", "refund"), [("0.8", "0.8"), ("0.6", "0.6")])
async def test_order_refund_uses_actual_budget_sent_upstream(
    tmp_path: Any, factor: str, refund: str,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(
        tmp_path, portal_order_factor=factor,
    )
    try:
        created = await _create_portal_order(service, user, link, budget="1")
        order = created["order"]
        assert order["budget_input"] == "1"
        assert order["budget_ordered"] == refund
        assert order["estimated_refund_ton"] == refund
        assert created["balance_ton"] == "99"
        # The configured factor may change after the ad has been funded.
        service._settings = service._settings.model_copy(update={"portal_order_factor": "0.5"})
        result = await service.order_action(int(user["id"]), order["id"], "delete")
        assert result["refund_ton"] == refund
        assert result["balance_ton"] == str(Decimal("99") + Decimal(refund))
    finally:
        await store.close()


async def test_partly_spent_ad_refunds_only_upstream_remainder(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        order_id = (await _create_portal_order(service, user, link, budget="1"))["order"]["id"]
        (_, ad), = ads.ads.items()
        ad.update(spent_budget=0.5, remaining_budget=0.3)
        refreshed = await service.order_action(int(user["id"]), order_id, "refresh")
        assert refreshed["order"]["estimated_refund_ton"] == "0.3"
        result = await service.order_action(int(user["id"]), order_id, "delete")
        assert result["refund_ton"] == "0.3"
        assert result["balance_ton"] == "99.3"
    finally:
        await store.close()


@pytest.mark.parametrize("code, status", [("ADS_API_ERROR", 502), ("ADS_RATE_LIMITED", 429)])
async def test_definite_withdrawal_rejection_allows_safe_retry(
    tmp_path: Any, code: str, status: int,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    original_delete = ads.delete_ad
    attempts = 0

    async def reject_first(account_id: str, ad_id: int, **kwargs: Any) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await kwargs["before_withdrawal"](8)
            raise ToolError(
                code, "rejected", status=status, details={"api_code": "DECREASE_REJECTED"}
            )
        return await original_delete(account_id, ad_id, **kwargs)

    ads.delete_ad = reject_first  # type: ignore[method-assign]
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        with pytest.raises(ToolError) as failure:
            await service.order_action(user["id"], order_id, "delete")
        assert failure.value.code == code
        row = await store.get_portal_order(order_id)
        assert row and row["delete_state"] == ""
        result = await service.order_action(user["id"], order_id, "delete")
        assert result["refund_ton"] == "8"
        assert attempts == 2
    finally:
        await store.close()


@pytest.mark.parametrize("withdrawal_applied", [False, True])
async def test_admin_can_recover_uncertain_withdrawal_without_double_debit(
    tmp_path: Any, withdrawal_applied: bool,
) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    original_delete = ads.delete_ad
    withdraw_calls = 0

    async def lose_first_response(account_id: str, ad_id: int, **kwargs: Any) -> dict[str, Any]:
        nonlocal withdraw_calls
        ad = ads.ads[(account_id, ad_id)]
        if withdraw_calls == 0:
            withdraw_calls += 1
            await kwargs["before_withdrawal"](ad["remaining_budget"])
            if withdrawal_applied:
                ad["remaining_budget"] = 0
            raise ToolError("ADS_NETWORK_ERROR", "timeout", status=502)
        if kwargs["returned_budget"] is None:
            withdraw_calls += 1
        return await original_delete(account_id, ad_id, **kwargs)

    ads.delete_ad = lose_first_response  # type: ignore[method-assign]
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        with pytest.raises(ToolError):
            await service.order_action(user["id"], order_id, "delete")
        with pytest.raises(ToolError) as unsafe:
            await service.admin_reconcile_order(
                order_id, action="close_deleted", actor="telegram:100",
                note="核对广告删除", returned_budget="8",
            )
        assert unsafe.value.code == "PORTAL_AD_STILL_EXISTS"
        result = await service.admin_reconcile_order(
            order_id, action="resume_deletion" if withdrawal_applied else "retry_withdrawal",
            actor="telegram:100", note="核对退回记录",
            returned_budget="8" if withdrawal_applied else None,
        )
        assert result["status"] == "deleted"
        assert withdraw_calls == (1 if withdrawal_applied else 2)
        balance = await store.get_portal_user(user["id"])
        assert balance and balance["balance_ton"] == "98"
    finally:
        await store.close()


async def test_budget_rejection_on_replay_preserves_unconfirmed_first_debit(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        for exc in (
            ToolError("ADS_NETWORK_ERROR", "timeout", status=502),
            ToolError("ADS_FORBIDDEN", "forbidden", status=403),
        ):
            ads.increase_ad_budget_error = exc
            with pytest.raises(ToolError) as error:
                await service.add_order_budget(user["id"], order_id, "20")
            assert error.value.code == "PORTAL_BUDGET_PENDING"
        assert await store.get_portal_budget_change(order_id)
        balance = await store.get_portal_user(user["id"])
        assert balance and balance["balance_ton"] == "80"
    finally:
        await store.close()


async def test_unknown_order_cannot_reserve_budget(tmp_path: Any) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        await store.update_portal_order(order_id, status="unknown")
        with pytest.raises(ToolError) as error:
            await service.add_order_budget(user["id"], order_id, "20")
        assert error.value.code == "PORTAL_ORDER_NOT_READY"
        assert not await store.begin_portal_budget_change(
            order_id,
            operation_key="direct-reservation",
            target=Decimal("20"),
            factor=Decimal("0.8"),
        )
        assert not any(call[0] == "increase_ad_budget" for call in ads.calls)
    finally:
        await store.close()


def test_production_finance_requires_https_and_named_admin_session(tmp_path: Any) -> None:
    settings = _settings(
        tmp_path,
        channel_tool_require_secure_transport=True,
        channel_tool_password_login_always=True,
    )
    store = ChannelStore(settings.channel_tool_db_path)
    app = _app(settings, store, _FakeAds(), _FakeAI())
    legacy = "existing-admin-session"

    async def seed() -> int:
        await store.init()
        await store.set_web_secret(LOGIN_TOKEN_SETTING, BOT_TOKEN)
        await store.set_web_setting(LOGIN_ALLOWED_SETTING, "100")
        await store.create_web_session(
            hashlib.sha256(legacy.encode()).hexdigest(), int(time.time()) + 60
        )
        user = await store.upsert_portal_user(tg_user_id=42)
        return int(user["id"])

    try:
        user = asyncio.run(seed())
        with TestClient(app, base_url="https://testserver") as client:
            insecure = client.post(
                "http://testserver/api/auth/login", json={"password": "test-password"},
            )
            assert insecure.status_code == 403
            url = f"/api/admin/portal/users/{user}/balance"
            adjustment = {"amount": "5", "note": "test"}
            assert (
                client.post("/api/auth/login", json={"password": "test-password"}).status_code
                == 200
            )
            response = client.post(url, json=adjustment)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "ADMIN_IDENTITY_REQUIRED"
            response = client.post(
                url, json=adjustment, headers={"Cookie": f"channel_tool_session={legacy}"}
            )
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "ADMIN_IDENTITY_REQUIRED"
            start = client.get("/api/auth/telegram/start", follow_redirects=False)
            callback = parse_qs(urlsplit(start.headers["location"]).query)["return_to"][0]
            state = parse_qs(urlsplit(callback).query)["state"][0]
            logged_in = client.get(
                "/api/auth/telegram/callback", params={**_signed_query(tg_id=100), "state": state},
                follow_redirects=False,
            )
            assert logged_in.headers["location"] == "/tgadmin"
            response = client.post(url, json=adjustment)
            assert response.status_code == 200
            assert response.json()["data"]["transaction"]["actor"] == "telegram:100"
            assert response.json()["data"]["user"]["balance_ton"] == "5"
    finally:
        asyncio.run(store.close())


def test_portal_user_purchases_promotion_link(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    ads = _FakeAds()
    ai = _FakeAI()

    async def setup() -> None:
        await store.init()
        await store.set_web_secret(LOGIN_TOKEN_SETTING, BOT_TOKEN)
        await store.set_web_setting(LOGIN_USERNAME_SETTING, BOT_USERNAME)
        user = await store.upsert_portal_user(tg_user_id=42)
        await store.adjust_portal_balance(
            int(user["id"]), 50, kind="recharge", description="seed"
        )

    asyncio.run(setup())
    app = _app(settings, store, ads, ai)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            dashboard = _login_as(client, 42)
            assert dashboard["config"]["link_price_ton"] == "20"

            for url in (
                "https://t.me/buyer_channel/123",
                "https://t.me/+privateInvite",
                "https://t.me/joinchat/abc",
                "https://t.me/c/12345/6",
            ):
                rejected = client.post(
                    "/portal/api/links/parse", json={"url": url}
                )
                assert rejected.status_code == 400
                assert rejected.json()["error"]["code"] == "PORTAL_LINK_INVALID"

            parsed = client.post(
                "/portal/api/links/parse",
                json={"url": "https://t.me/buyer_channel"},
            )
            assert parsed.status_code == 200
            preview = parsed.json()["data"]
            assert preview["title"] == "buyer_channel"
            assert preview["kind"] == "channel"
            assert preview["username"] == "buyer_channel"
            assert preview["exists"] is False
            assert preview["already_assigned"] is False
            assert preview["price_ton"] == "20"
            assert preview["balance_ton"] == "50"
            assert preview["can_afford"] is True
            assert (
                client.get("/portal/api/links").json()["data"]["links"] == []
            )

            purchased = client.post(
                "/portal/api/links/purchase",
                json={"url": "https://t.me/buyer_channel"},
            )
            assert purchased.status_code == 200
            purchase = purchased.json()["data"]
            link = purchase["link"]
            assert purchase["purchased"] is True
            assert purchase["price_ton"] == "20"
            assert purchase["balance_ton"] == "30"
            assert purchase["transaction"]["kind"] == "link_purchase"
            assert purchase["transaction"]["amount_ton"] == "-20"
            assert "开通推广链接" in purchase["transaction"]["description"]
            assert link["username"] == "buyer_channel"

            links = client.get("/portal/api/links").json()["data"]["links"]
            assert [item["id"] for item in links] == [link["id"]]

            # Re-parsing and buying an already-owned link never charges again.
            again_parse = client.post(
                "/portal/api/links/parse",
                json={"url": "@buyer_channel"},
            ).json()["data"]
            assert again_parse["already_assigned"] is True
            assert again_parse["link_id"] == link["id"]
            again = client.post(
                "/portal/api/links/purchase",
                json={"url": "@buyer_channel"},
            ).json()["data"]
            assert again["purchased"] is False
            assert again["price_ton"] == "0"
            assert again["balance_ton"] == "30"
            transactions = client.get("/portal/api/transactions").json()[
                "data"
            ]["transactions"]
            link_txs = [
                tx for tx in transactions if tx["kind"] == "link_purchase"
            ]
            assert len(link_txs) == 1

            # The activated link can immediately be used to place an order.
            created = client.post(
                "/portal/api/orders",
                data={
                    "link_id": str(link["id"]),
                    "title": "自开通链接投流",
                    "text": "测试广告文案",
                    "cpm": "2",
                    "budget": "1",
                    "target_channels": "@target_one",
                },
            )
            assert created.status_code == 200
            assert created.json()["data"]["order"]["link_id"] == link["id"]
    finally:
        asyncio.run(store.close())


def test_portal_user_link_purchase_fee_config_and_balance(tmp_path: Any) -> None:
    settings = _settings(tmp_path, portal_link_price_ton="7.5")
    store = ChannelStore(settings.channel_tool_db_path)
    ads = _FakeAds()
    ai = _FakeAI()

    async def setup() -> int:
        await store.init()
        await store.set_web_secret(LOGIN_TOKEN_SETTING, BOT_TOKEN)
        await store.set_web_setting(LOGIN_USERNAME_SETTING, BOT_USERNAME)
        user = await store.upsert_portal_user(tg_user_id=42)
        await store.adjust_portal_balance(
            int(user["id"]), 3, kind="recharge", description="seed"
        )
        return int(user["id"])

    user_id = asyncio.run(setup())
    app = _app(settings, store, ads, ai)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            dashboard = _login_as(client, 42)
            assert dashboard["config"]["link_price_ton"] == "7.5"
            blocked = client.post(
                "/portal/api/links/parse",
                json={"url": "https://t.me/custom_fee_channel"},
            )
            assert blocked.status_code == 400
            assert blocked.json()["error"]["code"] == "PORTAL_BALANCE_LOW"
            assert "余额不足" in blocked.json()["error"]["message"]
            assert "7.5 TON" in blocked.json()["error"]["message"]

            rejected = client.post(
                "/portal/api/links/purchase",
                json={"url": "https://t.me/custom_fee_channel"},
            )
            assert rejected.status_code == 400
            assert rejected.json()["error"]["code"] == "PORTAL_BALANCE_LOW"
            assert (
                client.get("/portal/api/links").json()["data"]["links"] == []
            )

            async def top_up() -> None:
                await store.adjust_portal_balance(
                    user_id, "4.5", kind="recharge", description="top up"
                )

            asyncio.run(top_up())
            preview = client.post(
                "/portal/api/links/parse",
                json={"url": "https://t.me/custom_fee_channel"},
            ).json()["data"]
            assert preview["price_ton"] == "7.5"
            assert preview["balance_ton"] == "7.5"
            assert preview["can_afford"] is True
            purchased = client.post(
                "/portal/api/links/purchase",
                json={"url": "https://t.me/custom_fee_channel"},
            )
            assert purchased.status_code == 200
            data = purchased.json()["data"]
            assert data["purchased"] is True
            assert data["price_ton"] == "7.5"
            assert data["balance_ton"] == "0"
            assert data["transaction"]["amount_ton"] == "-7.5"
    finally:
        asyncio.run(store.close())


async def test_portal_user_link_rejects_personal_and_group_profiles(
    tmp_path: Any,
) -> None:
    class _ProfileOnlyAds(_FakeAds):
        async def resolve_channels(
            self,
            account_id: str,
            *,
            promote_url: str = "",
            channel_links: str = "",
            for_excluding: bool = False,
            max_channels: int = 20,
        ) -> dict[str, Any]:
            return {
                "promote": None,
                "promote_error": None,
                "targets": [],
                "target_errors": [],
                "resolved_at": "2026-01-01T00:00:00+00:00",
            }

        async def resolve_profile(
            self, ref: str
        ) -> dict[str, Any] | None:
            name = ref.strip().lstrip("@")
            if name == "service_group":
                raise ToolError(
                    "PROMOTE_NOT_CHANNEL_OR_BOT",
                    "推广链接仅支持公开频道或机器人，不支持群组链接",
                    status=400,
                )
            kinds = {"personal_account": "user", "group_chat": "group"}
            kind = kinds.get(name)
            if kind is None:
                return None
            return {
                "id": 910000 + len(name),
                "kind": kind,
                "title": name,
                "username": name,
                "photo_url": "",
            }

    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)
    await store.init()
    service = PortalService(settings, store, _ProfileOnlyAds())
    try:
        user = await store.upsert_portal_user(tg_user_id=42)
        await store.adjust_portal_balance(
            int(user["id"]), 100, kind="recharge", description="seed"
        )
        for url in (
            "https://t.me/personal_account",
            "https://t.me/group_chat",
            "https://t.me/service_group",
        ):
            with pytest.raises(ToolError) as error:
                await service.parse_user_link(int(user["id"]), url)
            assert error.value.code == "PORTAL_LINK_UNSUPPORTED"
            with pytest.raises(ToolError) as error:
                await service.purchase_user_link(int(user["id"]), url)
            assert error.value.code == "PORTAL_LINK_UNSUPPORTED"
    finally:
        await store.close()


@pytest.mark.parametrize("action", ["resume_deletion", "close_deleted"])
async def test_admin_refund_must_match_recorded_withdrawal(tmp_path: Any, action: str) -> None:
    store, ads, service, user, link = await _seed_portal_service(tmp_path)
    try:
        order_id = (await _create_portal_order(service, user, link))["order"]["id"]
        await store.update_portal_order(
            order_id, delete_state="withdrawing", delete_attempt_budget="8",
        )
        if action == "close_deleted":
            ads.ads.clear()
        else:
            ad = next(iter(ads.ads.values()))
            ad["remaining_budget"] = 0
        args = {"action": action, "actor": "telegram:100", "note": "核对上游退款"}
        for wrong_amount in ("0.8", "10"):
            with pytest.raises(ToolError) as error:
                await service.admin_reconcile_order(order_id, returned_budget=wrong_amount, **args)
            assert error.value.code == "PORTAL_REFUND_INVALID"
            account = await store.get_portal_user(user["id"])
            assert account and account["balance_ton"] == "90"
        result = await service.admin_reconcile_order(order_id, returned_budget="8.0", **args)
        assert result["status"] == "deleted"
        account = await store.get_portal_user(user["id"])
        assert account and account["balance_ton"] == "98"
    finally:
        await store.close()
