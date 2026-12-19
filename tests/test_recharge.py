from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from fastapi.testclient import TestClient

from app.channel_tool.portal_bot import PortalBotRuntime
from app.channel_tool.recharge import (
    RechargeService,
    is_valid_tron_address,
    parse_wallet_addresses,
)
from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.channel_tool.web import create_app
from app.config import Settings

WALLET = "TVFzfuqziBcnYQu4zSJh5JicfEgfhXPrCJ"
WALLET_2 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"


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
        "recharge_wallet_address": WALLET,
    }
    values.update(overrides)
    return Settings(**values)


async def _seed_rate(
    store: ChannelStore,
    *,
    rate: str = "1.99",
    price: str = "0.5",
    fetched_at: str | None = None,
) -> None:
    await store.save_portal_recharge_rate(
        price_usdt=price,
        rate_ton_per_usdt=rate,
        markup_percent="0.5",
        source="test",
        fetched_at=fetched_at,
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def test_tron_address_validation_and_wallet_parsing() -> None:
    assert is_valid_tron_address(WALLET)
    assert not is_valid_tron_address("ТVFzfuqziВcnYQu4zSJh5JicfEgfhХPrCJ")
    assert not is_valid_tron_address("not-an-address")
    assert parse_wallet_addresses(f"{WALLET}, bad, {WALLET}") == [WALLET]


def test_rate_refresh_applies_markup_only_to_display(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        service = RechargeService(settings, store)

        async def fake_price() -> tuple[Decimal, str]:
            # 1 TON = 0.5 USDT -> market 1 USDT = 2 TON -> display 1.99.
            return Decimal("0.5"), "test"

        service._fetch_market_price = fake_price  # type: ignore[method-assign]
        rate = await service.refresh_rate()
        assert rate is not None
        assert rate["rate_ton_per_usdt"] == "1.99"
        assert rate["price_usdt"] == "0.5"
        config = await service.public_config()
        assert config["enabled"] is True
        assert config["rate_ton_per_usdt"] == "1.99"
        assert config["presets"] == ["10", "20", "50", "100", "300"]
        assert config["ttl_minutes"] == 15
        assert "markup" not in str(config).lower()

        user = await store.upsert_portal_user(tg_user_id=1, first_name="A")
        quote = await service.quote_order("10")
        assert quote["base_amount_usdt"] == "10"
        assert quote["rate_ton_per_usdt"] == "1.99"
        assert quote["ton_amount"] == "19.9"
        assert quote["ttl_minutes"] == 15
        assert await store.list_portal_recharge_orders(int(user["id"])) == []
        order = await service.create_order(int(user["id"]), "10")
        assert order["id"] == 10001
        assert order["pay_amount_usdt"].startswith("10.")
        assert order["ton_amount"] == "19.9"
        assert order["rate_ton_per_usdt"] == "1.99"
        assert "market_price_usdt" not in order
        assert "markup_percent" not in order
        raw = await store.get_portal_recharge_order(int(order["id"]))
        assert raw is not None
        assert raw["market_price_usdt"] == "0.5"
        assert raw["markup_percent"] == "0.5"
        await service.close()

    asyncio.run(run())


def test_recharge_order_ids_start_at_10001_and_keep_increasing(
    tmp_path: Any,
) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def first() -> None:
        await store.init()
        await _seed_rate(store)
        service = RechargeService(settings, store)
        user = await store.upsert_portal_user(tg_user_id=11)
        order = await service.create_order(int(user["id"]), "10")
        assert order["id"] == 10001
        await service.close()
        await store.close()

    asyncio.run(first())
    second_store = ChannelStore(settings.channel_tool_db_path)

    async def second() -> None:
        await second_store.init()
        service = RechargeService(settings, second_store)
        user = await second_store.upsert_portal_user(tg_user_id=11)
        order = await service.create_order(int(user["id"]), "20")
        assert order["id"] == 10002
        await service.close()
        await second_store.close()

    asyncio.run(second())


def test_legacy_recharge_order_ids_are_renumbered(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    db_path = settings.channel_tool_db_path
    store = ChannelStore(db_path)
    asyncio.run(store.init())
    asyncio.run(store.close())

    now = "2026-12-15T00:00:00+00:00"
    conn = sqlite3.connect(db_path)
    try:
        for old_id in (1, 2):
            conn.execute(
                "INSERT INTO portal_recharge_orders ("
                "id, user_id, wallet_address, base_amount_usdt, "
                "pay_amount_usdt, rate_ton_per_usdt, ton_amount, status, "
                "expires_at, created_at, updated_at"
                ") VALUES (?, 1, ?, '10', ?, '2', '20', 'expired', ?, ?, ?)",
                (
                    old_id,
                    WALLET,
                    f"10.{old_id}",
                    "2026-12-15T00:15:00+00:00",
                    now,
                    now,
                ),
            )
        conn.execute(
            "UPDATE sqlite_sequence SET seq = 2 "
            "WHERE name = 'portal_recharge_orders'"
        )
        conn.execute(
            "INSERT INTO portal_transactions ("
            "user_id, kind, amount_ton, balance_after_ton, description, "
            "created_at, actor"
            ") VALUES (1, 'recharge', '20', '20', ?, ?, '')",
            ("USDT 充值 10 USDT（订单 #1）", now),
        )
        conn.commit()
    finally:
        conn.close()

    migrated = ChannelStore(db_path)

    async def verify() -> None:
        await migrated.init()
        assert await migrated.get_portal_recharge_order(1) is None
        first = await migrated.get_portal_recharge_order(10001)
        second = await migrated.get_portal_recharge_order(10002)
        assert first is not None and second is not None
        assert first["created_at"] == now
        transactions = await migrated.list_portal_transactions(1, limit=10)
        assert any(
            "订单 #10001" in tx["description"] for tx in transactions
        )
        await migrated.close()

    asyncio.run(verify())
    conn = sqlite3.connect(db_path)
    try:
        seq = conn.execute(
            "SELECT seq FROM sqlite_sequence "
            "WHERE name = 'portal_recharge_orders'"
        ).fetchone()
        assert seq is not None and int(seq[0]) == 10002
    finally:
        conn.close()


def test_rate_source_fallback_and_stale_rate_blocks_orders(
    tmp_path: Any,
) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        service = RechargeService(settings, store)

        async def fail() -> Decimal:
            raise RuntimeError("down")

        async def ok() -> Decimal:
            return Decimal("0.714")

        service._fetch_tonapi_price = fail  # type: ignore[method-assign]
        service._fetch_coingecko_price = ok  # type: ignore[method-assign]
        price, source = await service._fetch_market_price()
        assert price == Decimal("0.714")
        assert source == "coingecko"

        user = await store.upsert_portal_user(tg_user_id=2)
        with pytest.raises(ToolError) as missing:
            await service.create_order(int(user["id"]), "10")
        assert missing.value.code == "RECHARGE_RATE_UNAVAILABLE"

        old = _iso(_utc_now() - timedelta(hours=2))
        await _seed_rate(store, fetched_at=old)
        with pytest.raises(ToolError) as stale:
            await service.create_order(int(user["id"]), "10")
        assert stale.value.code == "RECHARGE_RATE_UNAVAILABLE"
        await service.close()

    asyncio.run(run())


def test_create_order_unique_amounts_reuse_rotation_and_limits(
    tmp_path: Any,
) -> None:
    settings = _settings(tmp_path, recharge_max_usdt=500)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        await _seed_rate(store)
        service = RechargeService(settings, store)
        user1 = await store.upsert_portal_user(tg_user_id=11)
        user2 = await store.upsert_portal_user(tg_user_id=12)

        first = await service.create_order(int(user1["id"]), "10")
        assert first["base_amount_usdt"] == "10"
        assert first["status"] == "pending"
        assert first["wallet_address"] == WALLET
        assert Decimal(first["pay_amount_usdt"]) > Decimal("10")
        assert Decimal(first["pay_amount_usdt"]) < Decimal("11")

        reused = await service.create_order(int(user1["id"]), "10.00")
        assert reused["id"] == first["id"]
        assert reused["pay_amount_usdt"] == first["pay_amount_usdt"]
        assert reused["expires_at"] == first["expires_at"]

        second = await service.create_order(int(user2["id"]), "10")
        assert second["id"] != first["id"]
        assert second["pay_amount_usdt"] != first["pay_amount_usdt"]

        custom = await service.create_order(int(user1["id"]), "12")
        assert custom["base_amount_usdt"] == "12"

        for bad in ("0", "-1", "abc", "10.123", "12.5", "0.5", "501"):
            with pytest.raises(ToolError) as exc:
                await service.create_order(int(user1["id"]), bad)
            assert exc.value.code == "RECHARGE_AMOUNT_INVALID"

        await store.expire_portal_recharge_orders(
            _iso(_utc_now() + timedelta(hours=2))
        )
        renewed = await service.create_order(int(user1["id"]), "10")
        assert renewed["id"] > first["id"]
        old_row = await store.get_portal_recharge_order(int(first["id"]))
        assert old_row is not None and old_row["status"] == "expired"
        await service.close()

    asyncio.run(run())


def test_reusing_pending_order_refreshes_expiry(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        user = await store.upsert_portal_user(tg_user_id=19)
        common = {
            "user_id": int(user["id"]),
            "base_amount_usdt": "100",
            "rate_ton_per_usdt": "1.99",
            "market_price_usdt": "0.5",
            "markup_percent": "0.5",
            "ton_amount": "199",
            "wallets": [WALLET],
            "ttl_minutes": 15,
        }
        order = await store.create_portal_recharge_order(
            **common, now="2026-12-15T00:00:00+00:00"
        )
        assert order["expires_at"] == "2026-12-15T00:15:00+00:00"
        reused = await store.create_portal_recharge_order(
            **common, now="2026-12-15T00:10:00+00:00"
        )
        assert reused["id"] == order["id"]
        assert reused["pay_amount_usdt"] == order["pay_amount_usdt"]
        assert reused["wallet_address"] == order["wallet_address"]
        assert reused["expires_at"] == "2026-12-15T00:25:00+00:00"
        assert reused["created_at"] == "2026-12-15T00:00:00+00:00"

    asyncio.run(run())


def test_wallet_rotation_across_multiple_addresses(tmp_path: Any) -> None:
    settings = _settings(
        tmp_path, recharge_wallet_address=f"{WALLET}, {WALLET_2}"
    )
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        await _seed_rate(store)
        service = RechargeService(settings, store)
        user = await store.upsert_portal_user(tg_user_id=13)
        first = await service.create_order(int(user["id"]), "10")
        second = await service.create_order(int(user["id"]), "20")
        assert first["wallet_address"] == WALLET
        assert second["wallet_address"] == WALLET_2
        await service.close()

    asyncio.run(run())


def test_poll_payments_matches_credits_once_and_notifies(
    tmp_path: Any,
) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        await _seed_rate(store)
        service = RechargeService(settings, store)
        user = await store.upsert_portal_user(
            tg_user_id=42, username="u42", first_name="Ada"
        )
        await store.mark_portal_user_bot_started(42)
        order = await service.create_order(int(user["id"]), "10")
        created_dt = datetime.fromisoformat(order["created_at"])
        if created_dt.tzinfo is None:
            created_dt = created_dt.replace(tzinfo=UTC)
        amount_value = int(
            Decimal(order["pay_amount_usdt"]) * Decimal(1_000_000)
        )
        valid_ts = int((created_dt + timedelta(seconds=5)).timestamp() * 1000)
        early_ts = int((created_dt - timedelta(seconds=5)).timestamp() * 1000)
        token = {"address": USDT_CONTRACT, "decimals": 6, "symbol": "USDT"}
        transactions = [
            {
                "transaction_id": "tx-approval",
                "type": "Approval",
                "to": WALLET,
                "from": "TPayer0",
                "token_info": token,
                "value": str(amount_value),
                "block_timestamp": early_ts,
            },
            {
                "transaction_id": "tx-wrong-contract",
                "type": "Transfer",
                "to": WALLET,
                "from": "TPayer1",
                "token_info": {
                    "address": "TWrongContract111111111111111111",
                    "decimals": 6,
                },
                "value": str(amount_value),
                "block_timestamp": valid_ts,
            },
            {
                "transaction_id": "tx-wrong-amount",
                "type": "Transfer",
                "to": WALLET,
                "from": "TPayer2",
                "token_info": token,
                "value": str(amount_value + 10_000),
                "block_timestamp": valid_ts,
            },
            {
                "transaction_id": "tx-early",
                "type": "Transfer",
                "to": WALLET,
                "from": "TPayer3",
                "token_info": token,
                "value": str(amount_value),
                "block_timestamp": early_ts,
            },
            {
                "transaction_id": "tx-wrong-to",
                "type": "Transfer",
                "to": WALLET_2,
                "from": "TPayer4",
                "token_info": token,
                "value": str(amount_value),
                "block_timestamp": valid_ts,
            },
            {
                "transaction_id": "tx-ok",
                "event_index": 0,
                "type": "Transfer",
                "to": WALLET,
                "from": "TPayer5",
                "token_info": token,
                "value": str(amount_value),
                "block_timestamp": valid_ts,
            },
        ]
        calls: list[tuple[str, int]] = []

        async def fake_fetch(wallet: str, min_ts: int) -> list[dict[str, Any]]:
            calls.append((wallet, min_ts))
            return transactions

        service._fetch_wallet_transactions = fake_fetch  # type: ignore[method-assign]
        notices: list[tuple[int, str]] = []

        async def notifier(tg_id: int, text: str) -> None:
            notices.append((tg_id, text))

        service.set_notifier(notifier)
        settled = await service.poll_payments()
        assert len(settled) == 1
        assert settled[0]["order"]["id"] == order["id"]
        assert calls and calls[0][0] == WALLET
        assert calls[0][1] <= int((created_dt - timedelta(seconds=30)).timestamp() * 1000)
        assert notices == [
            (
                42,
                "充值到账\n充值金额：10 USDT\n到账：19.9 TON\n当前余额：19.9 TON",
            )
        ]

        updated = await service.get_order(int(user["id"]), int(order["id"]))
        assert updated["status"] == "paid"
        assert updated["txid"] == "tx-ok"
        refreshed_user = await store.get_portal_user(int(user["id"]))
        assert refreshed_user is not None
        assert refreshed_user["balance_ton"] == "19.9"
        txs = await store.list_portal_transactions(int(user["id"]))
        assert len(txs) == 1
        assert txs[0]["kind"] == "recharge"
        assert txs[0]["amount_ton"] == "19.9"

        again = await service.poll_payments()
        assert again == []
        refreshed_user = await store.get_portal_user(int(user["id"]))
        assert refreshed_user is not None
        assert refreshed_user["balance_ton"] == "19.9"
        assert len(notices) == 1
        await service.close()

    asyncio.run(run())


def test_settlement_is_idempotent_and_rejects_duplicate_txid(
    tmp_path: Any,
) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        await _seed_rate(store)
        service = RechargeService(settings, store)
        user1 = await store.upsert_portal_user(tg_user_id=21)
        user2 = await store.upsert_portal_user(tg_user_id=22)
        order1 = await service.create_order(int(user1["id"]), "10")
        order2 = await service.create_order(int(user2["id"]), "10")

        first = await store.settle_portal_recharge_order(
            int(order1["id"]), txid="same-tx", from_address="TPayer"
        )
        assert first[0] is not None
        second = await store.settle_portal_recharge_order(
            int(order1["id"]), txid="same-tx", from_address="TPayer"
        )
        assert second == (None, None, None)
        duplicate = await store.settle_portal_recharge_order(
            int(order2["id"]), txid="same-tx", from_address="TPayer"
        )
        assert duplicate == (None, None, None)
        user2_row = await store.get_portal_user(int(user2["id"]))
        assert user2_row is not None and user2_row["balance_ton"] == "0"
        await service.close()

    asyncio.run(run())


def _make_message(user: User, text: str, chat_id: int) -> Message:
    return Message(
        message_id=1,
        date=_utc_now(),
        chat=Chat(id=chat_id, type=ChatType.PRIVATE),
        from_user=user,
        text=text,
    )


def _make_callback(
    user: User, data: str, chat_id: int
) -> CallbackQuery:
    message = _make_message(user, "", chat_id)
    return CallbackQuery(
        id="cb",
        from_user=user,
        chat_instance="test",
        message=message,
        data=data,
    )


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.answered: list[str] = []

    async def send_message(self, **kwargs: Any) -> None:
        self.sent.append(kwargs)

    async def answer_callback_query(self, callback_id: str) -> None:
        self.answered.append(callback_id)


def test_bot_start_marks_interaction_and_recharge_flow(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        await _seed_rate(store)
        service = RechargeService(settings, store)
        runtime = PortalBotRuntime(
            telegram_login=SimpleNamespace(),
            store=store,
            settings=SimpleNamespace(
                portal_miniapp_url="https://t.me/adstgorgbot/miniapp",
                portal_website_url="https://www.adstg.org",
                support_username="adstgkf",
            ),
            recharge=service,
        )
        bot = _FakeBot()
        user = User(id=77, is_bot=False, first_name="小明")

        await runtime._handle_update(
            bot, Update(update_id=1, message=_make_message(user, "/start", 77))
        )
        row = await store.get_portal_user_by_tg_id(77)
        assert row is not None
        assert row["bot_started_at"]
        buttons = [
            button
            for row_buttons in bot.sent[-1]["reply_markup"].inline_keyboard
            for button in row_buttons
        ]
        assert any(button.callback_data == "recharge:menu" for button in buttons)

        await runtime._handle_update(
            bot,
            Update(
                update_id=2,
                callback_query=_make_callback(user, "recharge:menu", 77),
            ),
        )
        menu_text = bot.sent[-1]["text"]
        assert "请选择充值金额" in menu_text
        assert "联系客服充值" in menu_text
        assert "虚拟货币、微信、支付宝" in menu_text
        assert "@adstgkf" in menu_text
        menu_buttons = [
            button
            for row_buttons in bot.sent[-1]["reply_markup"].inline_keyboard
            for button in row_buttons
        ]
        assert "10 USDT" in [button.text for button in menu_buttons]
        assert any(
            button.callback_data == "recharge:amount:10"
            for button in menu_buttons
        )

        await runtime._handle_update(
            bot,
            Update(
                update_id=3,
                callback_query=_make_callback(
                    user, "recharge:amount:10", 77
                ),
            ),
        )
        confirm_text = bot.sent[-1]["text"]
        assert "确认充值" in confirm_text
        assert "充值金额：10 USDT" in confirm_text
        assert "到账金额：19.9 TON" in confirm_text
        assert "有效期：15 分钟" in confirm_text
        confirm_buttons = [
            button
            for row_buttons in bot.sent[-1]["reply_markup"].inline_keyboard
            for button in row_buttons
        ]
        assert any(
            button.callback_data == "recharge:confirm:10"
            for button in confirm_buttons
        )
        assert any(
            button.callback_data == "recharge:cancel"
            for button in confirm_buttons
        )
        assert await store.list_portal_recharge_orders(int(row["id"])) == []

        await runtime._handle_update(
            bot,
            Update(
                update_id=4,
                callback_query=_make_callback(
                    user, "recharge:confirm:10", 77
                ),
            ),
        )
        order_text = bot.sent[-1]["text"]
        assert "支付金额" in order_text
        assert WALLET in order_text
        assert "19.9 TON" in order_text

        await runtime._handle_update(
            bot,
            Update(
                update_id=5,
                callback_query=_make_callback(user, "recharge:custom", 77),
            ),
        )
        assert "请输入自定义充值金额" in bot.sent[-1]["text"]
        await runtime._handle_update(
            bot,
            Update(
                update_id=6,
                message=_make_message(user, "abc", 77),
            ),
        )
        assert "充值金额格式不正确" in bot.sent[-1]["text"]
        await runtime._handle_update(
            bot,
            Update(
                update_id=7,
                message=_make_message(user, "10.5", 77),
            ),
        )
        assert "充值金额只能输入整数" in bot.sent[-1]["text"]
        await runtime._handle_update(
            bot,
            Update(
                update_id=8,
                message=_make_message(user, "20", 77),
            ),
        )
        custom_confirm = bot.sent[-1]["text"]
        assert "充值金额：20 USDT" in custom_confirm
        assert "到账金额：39.8 TON" in custom_confirm
        custom_buttons = [
            button
            for row_buttons in bot.sent[-1]["reply_markup"].inline_keyboard
            for button in row_buttons
        ]
        assert any(
            button.callback_data == "recharge:confirm:20"
            for button in custom_buttons
        )
        await runtime._handle_update(
            bot,
            Update(
                update_id=9,
                callback_query=_make_callback(
                    user, "recharge:confirm:20", 77
                ),
            ),
        )
        assert "支付金额" in bot.sent[-1]["text"]
        assert "39.8 TON" in bot.sent[-1]["text"]

        runtime._bot = bot  # type: ignore[assignment]
        await runtime.send_notice(77, "充值到账")
        assert bot.sent[-1]["chat_id"] == 77
        assert bot.sent[-1]["text"] == "充值到账"
        await service.close()

    asyncio.run(run())


class _Manager:
    def __init__(self, store: ChannelStore) -> None:
        self.store = store

    async def initialize(self) -> None:
        await self.store.init()

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None


def test_portal_web_recharge_api(tmp_path: Any) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def setup() -> tuple[dict[str, Any], dict[str, Any]]:
        await store.init()
        await _seed_rate(store)
        user = await store.upsert_portal_user(tg_user_id=42, first_name="Ada")
        other = await store.upsert_portal_user(tg_user_id=43, first_name="Bob")
        return user, other

    user, other = asyncio.run(setup())
    app = create_app(
        settings,
        manager=_Manager(store),
        access_password="test-password",
        enable_automation=False,
    )
    try:
        with TestClient(app, base_url="https://testserver") as client:
            assert client.get("/portal/api/recharge").status_code == 401
            token = "session-token-user"
            asyncio.run(
                store.create_portal_session(
                    hashlib.sha256(token.encode()).hexdigest(),
                    int(user["id"]),
                    int(time.time()) + 3600,
                )
            )
            client.cookies.set("tg_portal_session", token)
            overview = client.get("/portal/api/recharge")
            assert overview.status_code == 200
            data = overview.json()["data"]
            assert data["config"]["enabled"] is True
            assert data["config"]["rate_ton_per_usdt"] == "1.99"
            assert data["orders"] == []

            created = client.post(
                "/portal/api/recharge/orders",
                json={"amount_usdt": "10"},
            )
            assert created.status_code == 200
            order = created.json()["data"]["order"]
            assert order["ton_amount"] == "19.9"
            assert "market_price_usdt" not in order
            assert "markup_percent" not in order

            fetched = client.get(
                f"/portal/api/recharge/orders/{order['id']}"
            )
            assert fetched.status_code == 200
            assert fetched.json()["data"]["order"]["id"] == order["id"]

            invalid = client.post(
                "/portal/api/recharge/orders",
                json={"amount_usdt": "0"},
            )
            assert invalid.status_code == 400

            asyncio.run(
                store.settle_portal_recharge_order(
                    int(order["id"]), txid="web-tx"
                )
            )
            paid = client.get(f"/portal/api/recharge/orders/{order['id']}")
            assert paid.json()["data"]["order"]["status"] == "paid"
            dashboard = client.get("/portal/api/dashboard").json()["data"]
            assert dashboard["user"]["balance_ton"] == "19.9"
            assert dashboard["config"]["recharge"]["enabled"] is True

            second_token = "session-token-other"
            asyncio.run(
                store.create_portal_session(
                    hashlib.sha256(second_token.encode()).hexdigest(),
                    int(other["id"]),
                    int(time.time()) + 3600,
                )
            )
            client.cookies.set("tg_portal_session", second_token)
            forbidden = client.get(
                f"/portal/api/recharge/orders/{order['id']}"
            )
            assert forbidden.status_code == 404
    finally:
        asyncio.run(store.close())


def test_expired_orders_credit_confirmed_on_time_transfers_and_distinct_events(
    tmp_path: Any,
) -> None:
    settings = _settings(tmp_path)
    store = ChannelStore(settings.channel_tool_db_path)

    async def run() -> None:
        await store.init()
        try:
            user = await store.upsert_portal_user(tg_user_id=123)
            opened = _iso(_utc_now() - timedelta(minutes=20))
            kwargs = {
                "user_id": int(user["id"]),
                "wallets": [WALLET],
                "rate_ton_per_usdt": "2",
                "market_price_usdt": "0.5",
                "markup_percent": "0",
                "ttl_minutes": 15,
                "now": opened,
            }
            first = await store.create_portal_recharge_order(
                base_amount_usdt="10", ton_amount="20", **kwargs,
            )
            second = await store.create_portal_recharge_order(
                base_amount_usdt="20", ton_amount="40", **kwargs,
            )
            assert await store.expire_portal_recharge_orders() == 2
            paid_at = _iso(_utc_now() - timedelta(minutes=6))
            late = await store.settle_portal_recharge_order(
                first["id"], txid="transaction", event_index=1, paid_at=_iso(_utc_now()),
            )
            assert late[0] is None
            first_paid = await store.settle_portal_recharge_order(
                first["id"], txid="transaction", event_index=1, paid_at=paid_at,
            )
            duplicate = await store.settle_portal_recharge_order(
                second["id"], txid="transaction", event_index=1, paid_at=paid_at,
            )
            second_paid = await store.settle_portal_recharge_order(
                second["id"], txid="transaction", event_index=2, paid_at=paid_at,
            )
            assert first_paid[0] and first_paid[0]["status"] == "paid"
            assert duplicate[0] is None
            assert second_paid[0] and second_paid[0]["status"] == "paid"
            refreshed = await store.get_portal_user(user["id"])
            assert refreshed and refreshed["balance_ton"] == "60"
        finally:
            await store.close()

    asyncio.run(run())


async def test_rescan_uses_real_trongrid_receipt_when_history_omits_event_index(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Public mainnet response from TronGrid's walletsolidity/gettransactioninfobyid.
    txid = "2d206f59b9254e77bf6d648cefc33bc742b6252b9141ef3d53ffb3bb19f02605"
    destination = "TC7DH1nBZsaiVuJ8LuaRbwQsgn9cP99tYW"
    sender = "TDZiHNjB3gDu8Zu23i7HE4M5sPkBcsvPTJ"
    timestamp = 1748195223000
    transfer = {
        "address": "a614f803b6fd780986a42c78ec9c7f77e6ded13c",
        "topics": [
            "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
            "000000000000000000000000276ef67e556a7f89bc7124fb18b2c679888806bf",
            "0000000000000000000000001773cf13cc50deba8d3ed54fb7923852a681b303",
        ],
        "data": "00000000000000000000000000000000000000000000000000000000a9905c3c",
    }
    receipt = {
        "id": txid, "blockNumber": 72513105, "blockTimeStamp": timestamp,
        "receipt": {"result": "SUCCESS"}, "log": [transfer],
    }
    history = {
        "transaction_id": txid, "block_timestamp": timestamp,
        "from": sender, "to": destination, "type": "Transfer", "value": "2844810300",
        "token_info": {"address": USDT_CONTRACT, "decimals": 6},
    }
    hits = 0

    def serve(request: httpx.Request) -> httpx.Response:
        nonlocal hits
        if request.method == "GET":
            assert request.url.path == f"/v1/accounts/{destination}/transactions/trc20"
            assert request.url.params["only_confirmed"] == "true"
            return httpx.Response(200, json={"data": [history], "success": True})
        hits += 1
        assert request.url.path == "/walletsolidity/gettransactioninfobyid"
        assert json.loads(request.content) == {"value": txid}
        return httpx.Response(200, json=receipt)

    settings = _settings(tmp_path, recharge_wallet_address=destination)
    store = ChannelStore(settings.channel_tool_db_path)
    service = RechargeService(settings, store)
    service._client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    try:
        await store.init()
        user = await store.upsert_portal_user(tg_user_id=40)
        # Allocate the exact amount from the public transaction in this fixture.
        monkeypatch.setattr("app.channel_tool.store.random.randint", lambda *_: 1)
        paid_at = datetime.fromtimestamp(timestamp / 1000, tz=UTC)
        order = await store.create_portal_recharge_order(
            user_id=user["id"], base_amount_usdt="2844.810299", rate_ton_per_usdt="1",
            market_price_usdt="1", markup_percent="0", ton_amount="2844.81",
            wallets=[destination], ttl_minutes=15, amount_decimals=6,
            now=_iso(paid_at - timedelta(minutes=1)),
        )
        await store.expire_portal_recharge_orders()

        receipt["receipt"] = {"result": "REVERT"}
        assert (await service.rescan_order(order["id"]))["status"] == "expired"
        receipt["receipt"] = {"result": "SUCCESS"}
        receipt["log"] = [transfer | {"address": "00" * 20}]
        assert (await service.rescan_order(order["id"]))["status"] == "expired"
        receipt["log"] = [transfer]
        paid = await service.rescan_order(order["id"])
        assert paid["status"] == "paid"
        assert paid["txid"] == txid
        stored = await store.get_portal_recharge_order(order["id"])
        assert stored and stored["txid"] == f"{txid}:0"
        assert hits == 3
    finally:
        await service.close()
        await store.close()
