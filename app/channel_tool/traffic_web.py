from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field

from app.channel_tool.service import ToolError
from app.channel_tool.traffic import TrafficService


class TrafficSiteBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    base_url: str = Field(min_length=4, max_length=500)
    token: str = Field(min_length=1, max_length=1000)
    api_path: str = Field(default="/api/v2", max_length=200)


class TrafficServiceBody(BaseModel):
    site_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=120)
    service_id: str = Field(min_length=1, max_length=120)
    min_quantity: int = Field(default=1, ge=1, le=10_000_000)


class TrafficOrderBody(BaseModel):
    service_row_id: int = Field(gt=0)
    target_link: str = Field(min_length=1, max_length=1000)
    quantity: int = Field(ge=1, le=10_000_000)
    kind: Literal["once", "recurring"] = "once"
    days: int = Field(default=1, ge=1, le=365)
    daily_time: str = Field(default="10:00", max_length=5)


class TrafficPostOrderBody(BaseModel):
    service_row_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=10_000_000)
    channel_id: int
    post_id: int = Field(gt=0)
    links: list[str] = Field(min_length=1, max_length=2)


def _store(request: Request) -> Any:
    store = getattr(getattr(request.app.state, "manager", None), "store", None)
    if store is None:
        raise ToolError(
            "STORE_UNAVAILABLE", "数据库暂不可用", status=503
        )
    return store


def _service(request: Request) -> TrafficService:
    service = getattr(request.app.state, "traffic_service", None)
    if service is None:
        raise ToolError(
            "TRAFFIC_UNAVAILABLE",
            "引流下单服务不可用，请确认 SQLite 数据库已初始化",
            status=503,
        )
    return service


def register_traffic_routes(app: FastAPI) -> None:
    @app.get("/api/traffic")
    async def traffic_overview(request: Request) -> dict[str, Any]:
        service = _service(request)
        config = await service.config()
        orders = await service.list_orders()
        return {"ok": True, "data": {**config, "orders": orders}}

    @app.get("/api/channels/{channel_id}/traffic")
    async def channel_traffic(request: Request, channel_id: int) -> dict[str, Any]:
        channel = await _store(request).get_channel(channel_id)
        if channel is None:
            raise ToolError("CHANNEL_NOT_FOUND", "频道不存在", status=404)
        orders = await _service(request).list_orders_for_target(
            [str(channel.get("username") or ""), str(channel.get("id") or channel_id)]
        )
        return {"ok": True, "data": {"orders": orders}}

    @app.get("/api/bots/{bot_id}/traffic")
    async def bot_traffic(request: Request, bot_id: int) -> dict[str, Any]:
        bot = await _store(request).get_managed_bot(bot_id)
        if bot is None:
            raise ToolError("BOT_NOT_FOUND", "机器人记录不存在", status=404)
        orders = await _service(request).list_orders_for_target(
            [str(bot.get("username") or ""), str(bot.get("bot_id") or "")]
        )
        return {"ok": True, "data": {"orders": orders}}

    @app.post("/api/traffic/sites")
    async def traffic_create_site(
        request: Request, body: TrafficSiteBody
    ) -> dict[str, Any]:
        site = await _service(request).create_site(
            name=body.name,
            base_url=body.base_url,
            token=body.token,
            api_path=body.api_path,
        )
        return {"ok": True, "data": site}

    @app.delete("/api/traffic/sites/{site_id}")
    async def traffic_delete_site(
        request: Request, site_id: int
    ) -> dict[str, Any]:
        deleted = await _service(request).delete_site(site_id)
        if not deleted:
            raise ToolError("TRAFFIC_SITE_NOT_FOUND", "下单网站不存在", status=404)
        return {"ok": True, "data": {"deleted": True, "id": site_id}}

    @app.post("/api/traffic/services")
    async def traffic_create_service(
        request: Request, body: TrafficServiceBody
    ) -> dict[str, Any]:
        row = await _service(request).create_service(
            site_id=body.site_id,
            title=body.title,
            service_id=body.service_id,
            min_quantity=body.min_quantity,
        )
        return {"ok": True, "data": row}

    @app.delete("/api/traffic/services/{service_row_id}")
    async def traffic_delete_service(
        request: Request, service_row_id: int
    ) -> dict[str, Any]:
        deleted = await _service(request).delete_service(service_row_id)
        if not deleted:
            raise ToolError(
                "TRAFFIC_SERVICE_NOT_FOUND", "服务不存在", status=404
            )
        return {
            "ok": True,
            "data": {"deleted": True, "id": service_row_id},
        }

    @app.post("/api/traffic/orders")
    async def traffic_create_order(
        request: Request, body: TrafficOrderBody
    ) -> dict[str, Any]:
        order = await _service(request).create_order(
            service_row_id=body.service_row_id,
            target_link=body.target_link,
            quantity=body.quantity,
            kind=body.kind,
            days=body.days if body.kind == "recurring" else 1,
            daily_time=body.daily_time,
        )
        return {"ok": True, "data": order}

    @app.post("/api/traffic/post-orders")
    async def traffic_create_post_orders(
        request: Request, body: TrafficPostOrderBody
    ) -> dict[str, Any]:
        orders = await _service(request).create_post_orders(
            service_row_id=body.service_row_id,
            quantity=body.quantity,
            channel_id=body.channel_id,
            post_id=body.post_id,
            links=body.links,
        )
        return {"ok": True, "data": {"orders": orders}}

    @app.delete("/api/traffic/orders/{order_id}")
    async def traffic_cancel_order(
        request: Request, order_id: int
    ) -> dict[str, Any]:
        cancelled = await _service(request).cancel_order(order_id)
        if not cancelled:
            raise ToolError(
                "TRAFFIC_ORDER_NOT_CANCELLABLE",
                "任务不存在或已经结束",
                status=409,
            )
        return {"ok": True, "data": {"cancelled": True, "id": order_id}}
