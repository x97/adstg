from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.channel_tool.service import ToolError
from app.channel_tool.store import ChannelStore
from app.channel_tool.traffic import (
    TrafficService,
    normalize_post_link_key,
    normalize_target_key,
)
from app.channel_tool.traffic_web import register_traffic_routes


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


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://t.me/Example_Channel", "example_channel"),
        ("http://t.me/Example_Channel/", "example_channel"),
        ("t.me/Example_Channel", "example_channel"),
        ("@Example_Channel", "example_channel"),
        ("Example_Channel", "example_channel"),
        ("https://telegram.me/example_channel/123?foo=1", "example_channel"),
        ("tg://resolve?domain=Example_Channel", "example_channel"),
        ("https://t.me/+invite", ""),
        ("https://t.me/c/12345", ""),
        ("-1001234567890", "-1001234567890"),
    ],
)
def test_normalize_target_key(value: str, expected: str) -> None:
    assert normalize_target_key(value) == expected


async def test_traffic_orders_matching_channel_and_bot_targets(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "traffic.db"))
    await store.init()
    service = TrafficService(store, transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"order": 1})
    ))
    try:
        site = await service.create_site(
            name="SMM", base_url="https://smm.example", token="token",
            api_path="/api/v2",
        )
        offering = await service.create_service(
            site_id=site["id"], title="频道成员", service_id="svc-1", min_quantity=1,
        )

        async def create(link: str) -> dict[str, Any]:
            return await service.create_order(
                service_row_id=offering["id"], target_link=link, quantity=5,
                kind="recurring", days=1, daily_time="10:00",
            )

        direct = await create("https://t.me/Example_Channel")
        handle = await create("@example_channel")
        post = await create("https://t.me/Example_Channel/123?foo=1")
        other = await create("https://t.me/example_channel_2")
        numeric = await create("-1001234567890")
        bot_order = await create("https://t.me/Example_Bot?start=abc")

        matched = await service.list_orders_for_target(
            ["Example_Channel", "-1001234567890"]
        )
        assert {row["id"] for row in matched} == {
            direct["id"], handle["id"], post["id"], numeric["id"],
        }
        bot_matched = await service.list_orders_for_target(["Example_Bot"])
        assert [row["id"] for row in bot_matched] == [bot_order["id"]]
        assert await service.list_orders_for_target(["missing_target"]) == []
        assert other["id"] not in {row["id"] for row in matched}

        await store.cache_channel(
            channel_id=-1001234567890, title="Example Channel",
            username="Example_Channel",
        )
        bot = await store.save_managed_bot(
            bot_id=900001, username="Example_Bot", name="Example Bot",
            token="123456:abcdefghijklmnopqrstuvwxyzABCDEFGHIJ", owner_session="owner",
        )
        app = FastAPI()
        app.state.manager = SimpleNamespace(store=store)
        app.state.traffic_service = service
        register_traffic_routes(app)
        @app.exception_handler(ToolError)
        async def handle_tool_error(_: Any, exc: ToolError) -> Any:
            return JSONResponse(
                status_code=exc.status,
                content={"ok": False, "error": exc.to_dict()},
            )

        with TestClient(app) as client:
            channel_response = client.get("/api/channels/-1001234567890/traffic")
            assert channel_response.status_code == 200
            assert {
                row["id"] for row in channel_response.json()["data"]["orders"]
            } == {direct["id"], handle["id"], post["id"], numeric["id"]}
            bot_response = client.get(f"/api/bots/{bot['id']}/traffic")
            assert bot_response.status_code == 200
            assert [
                row["id"] for row in bot_response.json()["data"]["orders"]
            ] == [bot_order["id"]]
            assert client.get("/api/channels/123/traffic").status_code == 404
            assert client.get("/api/bots/999/traffic").status_code == 404
    finally:
        await service.close()
        await store.close()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://t.me/Example_Channel/123", "example_channel/123"),
        ("https://t.me/Example_Channel/123?single", "example_channel/123"),
        ("http://telegram.me/Example_Channel/123/", "example_channel/123"),
        ("https://t.me/s/Example_Channel/123", "example_channel/123"),
        ("t.me/Example_Channel/123", "example_channel/123"),
        ("https://t.me/c/123456/789", "c123456/789"),
        ("tg://resolve?domain=Example_Channel&post=123", "example_channel/123"),
        ("https://t.me/Example_Channel", ""),
        ("https://t.me/+invite", ""),
        ("https://example.com/Example_Channel/123", ""),
    ],
)
def test_normalize_post_link_key(value: str, expected: str) -> None:
    assert normalize_post_link_key(value) == expected


async def test_traffic_post_orders_count_multi_image_once(
    tmp_path: Any,
) -> None:
    store = ChannelStore(str(tmp_path / "traffic.db"))
    await store.init()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"order": len(requests)})

    service = TrafficService(
        store, transport=httpx.MockTransport(handler), timeout=5
    )
    try:
        site = await service.create_site(
            name="SMM", base_url="https://smm.example", token="token",
            api_path="/api/v2",
        )
        offering = await service.create_service(
            site_id=site["id"], title="帖子浏览", service_id="svc-post",
            min_quantity=10,
        )
        posts = [
            {
                "id": 100,
                "url": "https://t.me/chan/100",
                "order_links": [
                    "https://t.me/chan/100",
                    "https://t.me/chan/102",
                ],
            },
            {
                "id": 200,
                "url": "https://t.me/chan/200",
                "order_links": ["https://t.me/chan/200"],
            },
        ]
        created = await service.create_post_orders(
            service_row_id=offering["id"],
            quantity=50,
            channel_id=123,
            post_id=100,
            links=posts[0]["order_links"],
        )
        assert len(created) == 2
        assert len(requests) == 2
        assert [order["target_link"] for order in created] == posts[0]["order_links"]
        assert {order["kind"] for order in created} == {"once"}
        assert {order["post_key"] for order in created} == {"123:100"}
        assert created[0]["post_batch"] == created[1]["post_batch"]

        totals = await service.post_quantities(
            channel_id=123, username="chan", posts=posts
        )
        assert totals == {100: 50, 200: 0}

        await service.create_post_orders(
            service_row_id=offering["id"],
            quantity=25,
            channel_id=123,
            post_id=100,
            links=list(reversed(posts[0]["order_links"])),
        )
        await service.create_post_orders(
            service_row_id=offering["id"],
            quantity=30,
            channel_id=123,
            post_id=200,
            links=posts[1]["order_links"],
        )
        totals = await service.post_quantities(
            channel_id=123, username="chan", posts=posts
        )
        assert totals == {100: 75, 200: 30}
    finally:
        await service.close()
        await store.close()


async def test_traffic_post_quantities_manual_orders_and_failures(
    tmp_path: Any,
) -> None:
    store = ChannelStore(str(tmp_path / "traffic.db"))
    await store.init()
    payload: dict[str, Any] = {"order": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    service = TrafficService(
        store, transport=httpx.MockTransport(handler), timeout=5
    )
    try:
        site = await service.create_site(
            name="SMM", base_url="https://smm.example", token="token",
            api_path="/api/v2",
        )
        offering = await service.create_service(
            site_id=site["id"], title="服务", service_id="svc-1",
            min_quantity=1,
        )
        posts = [{
            "id": 100,
            "url": "https://t.me/chan/100",
            "order_links": [
                "https://t.me/chan/100",
                "https://t.me/chan/102",
            ],
        }]

        async def manual(link: str, quantity: int) -> dict[str, Any]:
            return await service.create_order(
                service_row_id=offering["id"], target_link=link,
                quantity=quantity, kind="once", days=1, daily_time=None,
            )

        await manual("https://t.me/chan/100?single", 40)
        await manual("https://t.me/chan/102", 40)
        await manual("https://t.me/chan/100", 10)
        payload = {"error": "upstream rejected"}
        await manual("https://t.me/chan/100", 999)
        payload = {"order": 2}

        totals = await service.post_quantities(
            channel_id=123, username="chan", posts=posts
        )
        assert totals == {100: 50}
    finally:
        await service.close()
        await store.close()


async def test_traffic_post_order_route(tmp_path: Any) -> None:
    store = ChannelStore(str(tmp_path / "traffic.db"))
    await store.init()
    service = TrafficService(
        store,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"order": 9})
        ),
    )
    try:
        site = await service.create_site(
            name="SMM", base_url="https://smm.example", token="token",
            api_path="/api/v2",
        )
        offering = await service.create_service(
            site_id=site["id"], title="服务", service_id="svc-1",
            min_quantity=1,
        )
        app = FastAPI()
        app.state.manager = SimpleNamespace(store=store)
        app.state.traffic_service = service
        register_traffic_routes(app)

        @app.exception_handler(ToolError)
        async def handle_tool_error(_: Any, exc: ToolError) -> Any:
            return JSONResponse(
                status_code=exc.status,
                content={"ok": False, "error": exc.to_dict()},
            )

        with TestClient(app) as client:
            response = client.post(
                "/api/traffic/post-orders",
                json={
                    "service_row_id": offering["id"],
                    "quantity": 20,
                    "channel_id": 123,
                    "post_id": 100,
                    "links": [
                        "https://t.me/chan/100",
                        "https://t.me/chan/102",
                    ],
                },
            )
            assert response.status_code == 200
            orders = response.json()["data"]["orders"]
            assert len(orders) == 2
            assert orders[0]["post_batch"] == orders[1]["post_batch"]
            assert orders[0]["post_key"] == "123:100"
            assert client.post(
                "/api/traffic/post-orders",
                json={
                    "service_row_id": offering["id"],
                    "quantity": 20,
                    "channel_id": 123,
                    "post_id": 100,
                    "links": [],
                },
            ).status_code == 422
    finally:
        await service.close()
        await store.close()
