from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag

from app.channel_tool.secrets import PREFIX, SecretBox
from app.channel_tool.store import ChannelStore


def test_secret_box_roundtrip_is_deterministic(tmp_path: Path) -> None:
    box = SecretBox("x" * 32)
    first = box.encrypt("123456789:bot-token")
    second = box.encrypt("123456789:bot-token")
    assert first == second
    assert first.startswith(PREFIX)
    assert box.decrypt(first) == "123456789:bot-token"
    assert box.encrypt("") == ""
    assert box.decrypt("plain") == "plain"

    with pytest.raises(InvalidTag):
        SecretBox("y" * 32).decrypt(first)

    migrated = SecretBox("y" * 32, fallback_key="x" * 32)
    assert migrated.decrypt(first) == "123456789:bot-token"
    assert migrated.encrypt("new").startswith(PREFIX)


async def test_store_encrypts_credentials_at_rest(tmp_path: Any) -> None:
    path = tmp_path / "encrypted.db"
    store = ChannelStore(str(path), cipher=SecretBox("k" * 32))
    await store.init()
    try:
        await store.upsert_login_account(
            "acc1",
            phone_number="+8613800000000",
            api_id=123,
            api_hash="a" * 32,
        )
        await store.save_session_string("acc1", "session-secret")
        bot = await store.save_managed_bot(
            bot_id=111,
            username="demo_bot",
            name="Demo",
            token="111:bot-secret",
            owner_session="acc1",
        )
        ads = await store.save_ads_token(
            token="ads-secret",
            label="main",
            account_id="1",
            account_title="Main",
            currency="TON",
        )
        await store.save_ai_config(
            provider="zhipu", token="ai-secret", model="cogview-4"
        )
        site = await store.create_traffic_site(
            name="panel",
            base_url="https://panel.example",
            token="traffic-secret",
            api_path="/api/v2",
        )
        await store.create_traffic_service(
            site_id=site["id"],
            title="Views",
            service_id="1",
            min_quantity=10,
        )
        await store.set_web_secret("telegram_login_bot_token", "web-secret")

        assert (await store.get_account("acc1"))["api_hash"] == "a" * 32
        assert await store.get_session_string("acc1") == "session-secret"
        assert (await store.get_managed_bot(bot["id"]))["token"] == "111:bot-secret"
        assert (await store.get_ads_token(ads["id"]))["token"] == "ads-secret"
        assert (await store.get_ai_config("zhipu"))["token"] == "ai-secret"
        assert (await store.list_traffic_sites())[0]["token"] == "traffic-secret"
        service = (await store.list_traffic_services())[0]
        assert service["site_token"] == "traffic-secret"
        assert (
            await store.get_web_secret("telegram_login_bot_token")
            == "web-secret"
        )
    finally:
        await store.close()

    conn = sqlite3.connect(str(path))
    try:
        values = [
            conn.execute("SELECT api_hash FROM accounts").fetchone()[0],
            conn.execute("SELECT session_string FROM telegram_sessions").fetchone()[0],
            conn.execute("SELECT token FROM managed_bots").fetchone()[0],
            conn.execute("SELECT token FROM ads_tokens").fetchone()[0],
            conn.execute("SELECT token FROM ai_config").fetchone()[0],
            conn.execute("SELECT token FROM traffic_sites").fetchone()[0],
            conn.execute(
                "SELECT value FROM web_settings "
                "WHERE key = 'telegram_login_bot_token'"
            ).fetchone()[0],
        ]
    finally:
        conn.close()
    assert all(value.startswith(PREFIX) for value in values)


async def test_store_migrates_plaintext_and_survives_wrong_key(tmp_path: Any) -> None:
    path = tmp_path / "migrate.db"
    plain = ChannelStore(str(path))
    await plain.init()
    try:
        await plain.save_session_string("acc1", "session-secret")
        await plain.save_managed_bot(
            bot_id=111,
            username="demo_bot",
            name="Demo",
            token="111:bot-secret",
            owner_session="acc1",
        )
    finally:
        await plain.close()

    encrypted = ChannelStore(str(path), cipher=SecretBox("k" * 32))
    await encrypted.init()
    try:
        assert await encrypted.get_session_string("acc1") == "session-secret"
        bot = (await encrypted.list_managed_bots())[0]
        assert bot["token"] == "111:bot-secret"
    finally:
        await encrypted.close()

    wrong = ChannelStore(str(path), cipher=SecretBox("other-key" * 4))
    await wrong.init()
    try:
        assert await wrong.get_session_string("acc1") == ""
        assert (await wrong.list_managed_bots())[0]["token"] == ""
    finally:
        await wrong.close()
