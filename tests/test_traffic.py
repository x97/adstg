from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.channel_tool.store import ChannelStore
from app.channel_tool.traffic import TrafficService


async def test_traffic_one_time_order_and_config_mask(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "traffic.db"))
    await store.init()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if b"action=balance" in request.content:
            return httpx.Response(
                200, json={"balance": "12.34", "currency": "USD"}
            )
        return httpx.Response(200, json={"order": 12345})

    service = TrafficService(
        store, transport=httpx.MockTransport(handler), timeout=5
    )
    try:
        site = await service.create_site(
            name="SMM",
            base_url="https://smm.example",
            token="secret-token",
            api_path="/api/v2",
        )
        assert "token" not in site
        config = await service.config()
        assert config["sites"][0]["token_set"] is True
        assert config["sites"][0]["balance"] == "12.34"
        assert config["sites"][0]["balance_currency"] == "USD"
        assert config["sites"][0]["balance_error"] is None
        assert "secret-token" not in str(config)

        offering = await service.create_service(
            site_id=site["id"],
            title="频道成员",
            service_id="svc-1",
            min_quantity=10,
        )
        order = await service.create_order(
            service_row_id=offering["id"],
            target_link="https://t.me/example",
            quantity=10,
            kind="once",
            days=1,
            daily_time="10:00",
        )
        assert order["status"] == "submitted"
        assert order["external_order_id"] == "12345"
        order_request = next(
            request
            for request in requests
            if b"action=add" in request.content
        )
        assert str(order_request.url) == "https://smm.example/api/v2"
        body = order_request.content.decode()
        assert "key=secret-token" in body
        assert "service=svc-1" in body
        assert "quantity=10" in body
    finally:
        await service.close()
        await store.close()


async def test_traffic_recurring_due_order_completes(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "traffic.db"))
    await store.init()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"order": 777})

    service = TrafficService(
        store, transport=httpx.MockTransport(handler), timeout=5
    )
    try:
        site = await service.create_site(
            name="SMM",
            base_url="https://smm.example",
            token="token",
            api_path="/api/v2",
        )
        offering = await service.create_service(
            site_id=site["id"],
            title="周期服务",
            service_id="svc-2",
            min_quantity=1,
        )
        order = await service.create_order(
            service_row_id=offering["id"],
            target_link="https://t.me/example",
            quantity=5,
            kind="recurring",
            days=1,
            daily_time="10:00",
        )
        assert order["status"] == "scheduled"
        assert order["remaining_days"] == 1
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(
            timespec="seconds"
        )
        await store.update_traffic_order(order["id"], next_run_at=past)
        assert await service.run_due() == 1
        rows = await service.list_orders()
        assert rows[0]["status"] == "completed"
        assert rows[0]["external_order_id"] == "777"
    finally:
        await service.close()
        await store.close()
