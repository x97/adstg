"""Content, campaign and delivery APIs for the channel tool."""

from __future__ import annotations

import html
import mimetypes
from datetime import UTC, datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.channel_tool.bridge import to_pg_chat_id, to_tool_channel_id
from app.channel_tool.content_stack import ContentStack
from app.channel_tool.service import ToolError
from app.db.models import (
    Campaign,
    CampaignState,
    Channel,
    Delivery,
    ImageAsset,
    PostItemImage,
    Topic,
)
from app.domain.enums import CampaignStatus, FrequencyType
from app.domain.errors import NotFound, ValidationError
from app.services.campaigns import CampaignConfig

router = APIRouter(prefix="/api/tool", tags=["channel-tool-content"])


class CampaignCreateBody(BaseModel):
    tool_channel_id: int = Field(gt=0)
    topic_id: int = Field(gt=0)
    version_id: int | None = Field(default=None, gt=0)
    frequency_type: Literal["interval_days", "weekly", "monthly"]
    frequency_value: int = Field(ge=1, le=365)
    jitter_days: int = Field(default=1, ge=0, le=3)
    strict_mode: bool = False
    strict_time: time = time(10, 0)
    window_start: time = time(9, 0)
    window_end: time = time(21, 0)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    catchup_hours: int = Field(default=2, ge=0, le=24)
    min_gap_minutes: int = Field(default=720, ge=0)
    max_per_day: int = Field(default=1, ge=1, le=5)


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _stack(request: Request) -> ContentStack:
    stack = getattr(request.app.state, "content_stack", None)
    if stack is None:
        raise ToolError(
            "AUTOMATION_UNAVAILABLE",
            "定时内容不可用：请检查数据库配置并先运行 scripts/apply_migrations.py",
            status=503,
        )
    return stack


async def _get_campaign(session: Any, campaign_id: int) -> Campaign:
    campaign = await session.get(Campaign, campaign_id)
    if campaign is None:
        raise NotFound("定时内容计划不存在")
    return campaign


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _channel_payload(channel: Channel, tool_channel_id: int) -> dict[str, Any]:
    return {
        "tool_channel_id": tool_channel_id,
        "channel_id": channel.id,
        "tg_chat_id": channel.tg_chat_id,
        "title": channel.title,
        "status": channel.status.value,
        "timezone": channel.timezone,
    }


def _campaign_payload(
    campaign: Campaign,
    state: CampaignState | None,
) -> dict[str, Any]:
    return {
        "id": campaign.id,
        "channel_id": campaign.channel_id,
        "topic_id": campaign.topic_id,
        "version_id": campaign.version_id,
        "frequency_type": campaign.frequency_type.value,
        "frequency_value": campaign.frequency_value,
        "jitter_days": campaign.jitter_days,
        "strict_mode": campaign.strict_mode,
        "strict_time": campaign.strict_time.isoformat(timespec="minutes"),
        "window_start": campaign.time_window_start.isoformat(timespec="minutes"),
        "window_end": campaign.time_window_end.isoformat(timespec="minutes"),
        "timezone": campaign.timezone,
        "catchup_hours": campaign.catchup_hours,
        "min_gap_minutes": campaign.min_gap_minutes,
        "max_per_day": campaign.max_per_day,
        "status": campaign.status.value,
        "blocked_reason": campaign.blocked_reason,
        "next_run_at": _iso(campaign.next_run_at),
        "created_at": _iso(campaign.created_at),
        "state": (
            {
                "cursor_seq": state.cursor_seq,
                "cycle_no": state.cycle_no,
                "last_sent_at": _iso(state.last_sent_at),
                "period_key": state.period_key,
                "sent_in_period": state.sent_in_period,
            }
            if state is not None
            else None
        ),
    }


def _delivery_payload(delivery: Delivery) -> dict[str, Any]:
    return {
        "id": delivery.id,
        "status": delivery.status.value,
        "message_id": delivery.message_id,
        "error_code": delivery.error_code,
        "error_description": delivery.error_description,
        "latency_ms": delivery.latency_ms,
        "created_at": _iso(delivery.created_at),
        "post_item_id": delivery.post_item_id,
    }


@router.get("/themes")
async def list_themes(request: Request, tool_channel_id: int) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        channel = await stack.bridge.ensure_channel(session, tool_channel_id)
        await session.commit()
        topics = await stack.topics.list_available(session, channel.id)
        options = await stack.content.list_theme_options(session, topics)
        themes: list[dict[str, Any]] = []
        for option in options:
            versions = await stack.versions.list_for_topic(session, option.topic.id)
            themes.append(
                {
                    "topic_id": option.topic.id,
                    "name": option.topic.name,
                    "description": option.topic.description,
                    "scope": "global" if option.topic.channel_id is None else "channel",
                    "approved_count": option.approved_count,
                    "version_id": option.version.id if option.version else None,
                    "version_name": option.version.name if option.version else None,
                    "versions": [
                        {
                            "id": version.id,
                            "name": version.name,
                            "status": version.status.value,
                            "approved_count": version.approved_count,
                        }
                        for version in versions
                    ],
                }
            )
        return _ok(
            {
                "channel": _channel_payload(channel, tool_channel_id),
                "themes": themes,
            }
        )


@router.get("/versions/{version_id}/items")
async def list_version_items(
    request: Request,
    version_id: int,
    limit: int = 20,
) -> dict[str, Any]:
    stack = _stack(request)
    limit = max(1, min(int(limit), 100))
    async with stack.session_factory() as session:
        version = await stack.versions.get(session, version_id)
        if version is None:
            raise NotFound("版本不存在")
        items = await stack.content.list_items(session, version_id, limit=limit)
        result: list[dict[str, Any]] = []
        for item in items:
            asset_ids = list(
                (
                    await session.scalars(
                        select(PostItemImage.image_asset_id)
                        .where(PostItemImage.post_item_id == item.id)
                        .order_by(PostItemImage.position)
                    )
                ).all()
            )
            if not asset_ids and item.image_asset_id is not None:
                asset_ids = [item.image_asset_id]
            result.append(
                {
                    "id": item.id,
                    "seq": item.seq,
                    "text": item.text,
                    "status": item.status.value,
                    "asset_ids": asset_ids,
                    "button": item.button,
                }
            )
        return _ok(
            {
                "version": {
                    "id": version.id,
                    "topic_id": version.topic_id,
                    "name": version.name,
                    "status": version.status.value,
                    "approved_count": version.approved_count,
                },
                "items": result,
            }
        )


@router.get("/campaigns")
async def get_campaign(
    request: Request,
    tool_channel_id: int,
) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        channel = await stack.bridge.ensure_channel(session, tool_channel_id)
        await session.commit()
        campaign = await stack.campaigns.get_for_channel(session, channel.id)
        state = (
            await stack.campaigns.get_state(session, campaign.id)
            if campaign is not None
            else None
        )
        return _ok(
            {
                "channel": _channel_payload(channel, tool_channel_id),
                "campaign": (
                    _campaign_payload(campaign, state)
                    if campaign is not None
                    else None
                ),
            }
        )


async def sync_active_campaigns(stack: ContentStack) -> None:
    async with stack.session_factory() as session:
        await stack.bridge.sync_active_channels(session, datetime.now(UTC))


async def archive_campaign_for_tool_channel(
    stack: ContentStack, tool_channel_id: int
) -> bool:
    """Archive the campaign for a channel that left the tool registry."""
    tg_chat_id = to_pg_chat_id(int(tool_channel_id))
    async with stack.session_factory() as session:
        channel = await session.scalar(
            select(Channel).where(Channel.tg_chat_id == tg_chat_id)
        )
        if channel is None:
            return False
        campaign = await stack.campaigns.get_for_channel(session, channel.id)
        if campaign is None:
            return False
        await stack.campaigns.archive(session, campaign)
        await session.commit()
    return True


@router.get("/campaigns/list")
async def list_campaigns(request: Request) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        rows = (
            await session.execute(
                select(Campaign, CampaignState, Channel, Topic)
                .join(Channel, Campaign.channel_id == Channel.id)
                .join(Topic, Campaign.topic_id == Topic.id)
                .outerjoin(
                    CampaignState,
                    CampaignState.campaign_id == Campaign.id,
                )
                .where(
                    Campaign.status != CampaignStatus.ARCHIVED,
                    Channel.posting_transport == "telethon",
                )
                .order_by(Campaign.created_at.desc(), Campaign.id.desc())
            )
        ).all()
    campaigns: list[dict[str, Any]] = []
    for campaign, state, channel, topic in rows:
        tool_channel_id = to_tool_channel_id(channel.tg_chat_id)
        if tool_channel_id is None:
            continue
        payload = _campaign_payload(campaign, state)
        payload.update(
            {
                "tool_channel_id": tool_channel_id,
                "channel_title": channel.title,
                "channel_username": channel.username,
                "channel_status": channel.status.value,
                "topic_name": topic.name,
            }
        )
        campaigns.append(payload)
    return _ok({"campaigns": campaigns})


@router.post("/campaigns")
async def create_campaign(
    request: Request,
    body: CampaignCreateBody,
) -> dict[str, Any]:
    stack = _stack(request)
    try:
        ZoneInfo(body.timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError("时区无效") from exc

    async with stack.session_factory() as session:
        channel = await stack.bridge.ensure_channel(
            session,
            body.tool_channel_id,
            timezone=body.timezone,
        )
        topic = await stack.topics.get(session, body.topic_id)
        if topic is None or not stack.topics.is_available(topic, channel.id):
            raise NotFound("主题不存在或不属于该频道")

        approved_count: int
        if body.version_id is not None:
            version = await stack.versions.get(session, body.version_id)
            if version is None or version.topic_id != topic.id:
                raise NotFound("版本不存在或不属于该主题")
            approved_count = await stack.content.count_approved(session, version.id)
            if approved_count < 1:
                raise ValidationError("至少需要一条可用内容才能创建发送计划")
        else:
            found = await stack.content.find_postable_version(session, topic.id)
            if found is None:
                raise ValidationError("该主题没有可用内容")
            version, approved_count = found

        config = CampaignConfig(
            frequency_type=FrequencyType(body.frequency_type),
            frequency_value=body.frequency_value,
            jitter_days=body.jitter_days,
            strict_mode=body.strict_mode,
            strict_time=body.strict_time,
            time_window_start=body.window_start,
            time_window_end=body.window_end,
            catchup_hours=body.catchup_hours,
            min_gap_minutes=body.min_gap_minutes,
            max_per_day=body.max_per_day,
            timezone=body.timezone,
        )
        campaign, state = await stack.campaigns.create(
            session,
            channel=channel,
            topic_id=topic.id,
            version_id=version.id,
            created_by_user_id=None,
            config=config,
        )
        await stack.campaigns.activate(session, campaign, state)
        await session.commit()
        return _ok(
            {
                "campaign": _campaign_payload(campaign, state),
                "approved_count": approved_count,
            }
        )


@router.delete("/campaigns/{campaign_id}")
async def delete_campaign(
    request: Request, campaign_id: int
) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        campaign = await _get_campaign(session, campaign_id)
        await stack.campaigns.archive(session, campaign)
        await session.commit()
        return _ok(
            {
                "campaign_id": campaign.id,
                "deleted": True,
            }
        )


@router.post("/campaigns/{campaign_id}/pause")
async def pause_campaign(request: Request, campaign_id: int) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        campaign = await _get_campaign(session, campaign_id)
        await stack.campaigns.pause(session, campaign)
        await session.commit()
        state = await stack.campaigns.get_state(session, campaign.id)
        return _ok({"campaign": _campaign_payload(campaign, state)})


@router.post("/campaigns/{campaign_id}/resume")
async def resume_campaign(request: Request, campaign_id: int) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        campaign = await _get_campaign(session, campaign_id)
        channel = await session.get(Channel, campaign.channel_id)
        if channel is None:
            raise NotFound("频道不存在")
        tool_channel_id = to_tool_channel_id(channel.tg_chat_id)
        if tool_channel_id is None:
            raise ToolError(
                "CHANNEL_NOT_MANAGED",
                "该频道不是频道工具管理的频道，无法恢复",
                status=409,
            )
        try:
            await stack.bridge.ensure_channel(session, tool_channel_id)
        except ToolError as exc:
            raise ToolError(
                "CHANNEL_NOT_MANAGED",
                "频道已不在频道工具中，请先同步频道后再恢复",
                status=409,
            ) from exc
        state = await stack.campaigns.get_state(session, campaign.id)
        if state is None:
            raise NotFound("定时内容计划状态不存在")
        await stack.campaigns.resume(session, campaign, state)
        await session.commit()
        return _ok({"campaign": _campaign_payload(campaign, state)})


@router.get("/campaigns/{campaign_id}/preview")
async def preview_campaign(request: Request, campaign_id: int) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        campaign = await _get_campaign(session, campaign_id)
        preview = await stack.sender.preview_next(session, campaign)
        return _ok(
            {
                "caption": html.unescape(preview.caption),
                "media": [
                    {
                        "asset_id": asset.id,
                        "url": f"/api/tool/assets/{asset.id}/image",
                    }
                    for asset in preview.assets
                ],
                "button": (
                    {"label": preview.button[0], "url": preview.button[1]}
                    if preview.button is not None
                    else None
                ),
                "item": {
                    "id": preview.item.id,
                    "seq": preview.item.seq,
                    "text": preview.item.text,
                },
            }
        )


@router.post("/campaigns/{campaign_id}/send-now")
async def send_now(request: Request, campaign_id: int) -> dict[str, Any]:
    stack = _stack(request)
    async with stack.session_factory() as session:
        campaign = await _get_campaign(session, campaign_id)
        plan = await stack.sender.send_now(session, campaign, datetime.now(UTC))
        return _ok(
            {
                "plan": {
                    "id": plan.id,
                    "status": plan.status.value,
                    "last_error": plan.last_error,
                    "attempts": plan.attempts,
                }
            }
        )


@router.get("/campaigns/{campaign_id}/deliveries")
async def campaign_deliveries(
    request: Request,
    campaign_id: int,
    limit: int = 20,
) -> dict[str, Any]:
    stack = _stack(request)
    limit = max(1, min(int(limit), 100))
    async with stack.session_factory() as session:
        campaign = await _get_campaign(session, campaign_id)
        deliveries = await stack.campaigns.recent_deliveries(
            session,
            campaign.channel_id,
            limit=limit,
        )
        return _ok(
            {"deliveries": [_delivery_payload(item) for item in deliveries]}
        )


@router.get("/assets/{asset_id}/image")
async def asset_image(request: Request, asset_id: int) -> FileResponse:
    stack = _stack(request)
    async with stack.session_factory() as session:
        asset = await session.get(ImageAsset, asset_id)
        if asset is None or not asset.storage_key:
            raise NotFound("图片不存在")
        try:
            path = stack.storage.path_for(asset.storage_key)
        except ValueError as exc:
            raise NotFound("图片路径不合法") from exc
        if not path.is_file():
            raise NotFound("图片文件不存在")
        media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        return FileResponse(
            path,
            media_type=media_type,
            content_disposition_type="inline",
        )
