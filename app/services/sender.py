from __future__ import annotations

import asyncio
import time as time_module
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Campaign,
    CampaignState,
    Channel,
    Delivery,
    ImageAsset,
    Plan,
    PostItem,
    PostItemImage,
)
from app.domain.enums import (
    CampaignStatus,
    ChannelStatus,
    DeliveryStatus,
    ImageStatus,
    ItemStatus,
    PlanStatus,
)
from app.domain.errors import NotFound, ValidationError
from app.services.content import (
    ContentService,
    compose_html_text,
    validate_visible_length,
)
from app.services.image_storage import ImageStorage
from app.services.posting import (
    ChannelRef,
    OutgoingPost,
    PostingAuthExpired,
    PostingContentRejected,
    PostingError,
    PostingPermissionDenied,
    PostingRetryAfter,
    PostingTransient,
    PostingTransport,
    PostResult,
)
from app.services.scheduling import ScheduleService

logger = structlog.get_logger(__name__)


@dataclass(slots=True)
class Preview:
    caption: str
    media: list[Path]
    button: tuple[str, str] | None
    item: PostItem
    assets: list[ImageAsset]


class SenderService:
    def __init__(
        self,
        content: ContentService,
        storage: ImageStorage,
        schedule: ScheduleService,
        transport: PostingTransport,
        transport_kind: str = "bot",
        worker_id: str = "sender-1",
    ) -> None:
        self.content = content
        self.storage = storage
        self.schedule = schedule
        self.transport = transport
        self.transport_kind = transport_kind
        self.worker_id = worker_id
        self._send_locks: dict[int, asyncio.Lock] = {}

    async def run_once(self, session: AsyncSession, now: datetime, limit: int = 10) -> int:
        await self._mark_missed(session, now)
        stale = await self._expire_stale_sending(session, now)
        await session.commit()

        for channel in stale:
            logger.warning(
                "stale_sending_detected",
                channel_id=channel.id,
                transport=self.transport_kind,
            )

        plan_ids = await self._claim_due(session, now, limit)
        await session.commit()

        for plan_id in plan_ids:
            try:
                await self.process_plan(session, plan_id, now)
            except Exception:
                logger.exception("plan_processing_failed", plan_id=plan_id)
                await session.rollback()
        return len(plan_ids)

    async def _mark_missed(self, session: AsyncSession, now: datetime) -> None:
        rows = (
            await session.execute(
                select(Plan, Campaign.catchup_hours)
                .join(Campaign, Plan.campaign_id == Campaign.id)
                .join(Channel, Campaign.channel_id == Channel.id)
                .where(
                    Channel.posting_transport == self.transport_kind,
                    Plan.status == PlanStatus.PLANNED,
                    Plan.planned_at_utc < now,
                )
            )
        ).all()
        for plan, catchup_hours in rows:
            if now - plan.planned_at_utc > timedelta(hours=catchup_hours):
                plan.status = PlanStatus.MISSED
                plan.last_error = "catchup_window_exceeded"

    async def _expire_stale_sending(
        self,
        session: AsyncSession,
        now: datetime,
    ) -> list[Channel]:
        rows = (
            await session.execute(
                select(Plan, Campaign, Channel)
                .join(Campaign, Plan.campaign_id == Campaign.id)
                .join(Channel, Campaign.channel_id == Channel.id)
                .where(
                    Channel.posting_transport == self.transport_kind,
                    Plan.status == PlanStatus.SENDING,
                    Plan.claimed_at < now - timedelta(minutes=5),
                )
            )
        ).all()
        stale: list[Channel] = []
        for plan, campaign, channel in rows:
            plan.status = PlanStatus.UNKNOWN
            plan.last_error = "stale_sending"
            campaign.status = CampaignStatus.BLOCKED
            campaign.blocked_reason = "unknown_delivery"
            campaign.next_run_at = None
            stale.append(channel)
        return stale

    async def _claim_due(
        self,
        session: AsyncSession,
        now: datetime,
        limit: int,
    ) -> list[int]:
        plans = list(
            (
                await session.scalars(
                    select(Plan)
                    .join(Campaign, Plan.campaign_id == Campaign.id)
                    .join(Channel, Campaign.channel_id == Channel.id)
                    .where(
                        Channel.posting_transport == self.transport_kind,
                        Plan.status == PlanStatus.PLANNED,
                        Plan.next_attempt_at <= now,
                    )
                    .order_by(Plan.planned_at_utc)
                    .limit(limit)
                    .with_for_update(skip_locked=True, of=Plan)
                )
            ).all()
        )
        for plan in plans:
            plan.status = PlanStatus.SENDING
            plan.claimed_by = self.worker_id
            plan.claimed_at = now
            plan.attempts += 1
        return [plan.id for plan in plans]

    async def process_plan(
        self,
        session: AsyncSession,
        plan_id: int,
        now: datetime,
    ) -> None:
        plan = await session.get(Plan, plan_id)
        if plan is None or plan.status != PlanStatus.SENDING:
            return

        campaign = await session.get(Campaign, plan.campaign_id)
        if campaign is None:
            plan.status = PlanStatus.FAILED
            plan.last_error = "campaign_missing"
            await session.commit()
            return

        channel = await session.get(Channel, campaign.channel_id)
        if channel is None:
            plan.status = PlanStatus.FAILED
            plan.last_error = "channel_missing"
            await session.commit()
            return

        if channel.posting_transport != self.transport_kind:
            plan.status = PlanStatus.SKIPPED
            plan.last_error = "transport_mismatch"
            await session.commit()
            return

        if campaign.status != CampaignStatus.ACTIVE:
            plan.status = PlanStatus.SKIPPED
            plan.last_error = "campaign_not_active"
            await session.commit()
            return

        if channel.status != ChannelStatus.CONNECTED:
            plan.status = PlanStatus.PLANNED
            plan.next_attempt_at = now + timedelta(seconds=60)
            plan.attempts = max(0, plan.attempts - 1)
            plan.last_error = "channel_not_connected"
            await session.commit()
            return

        if now - plan.planned_at_utc > timedelta(hours=campaign.catchup_hours):
            plan.status = PlanStatus.MISSED
            plan.last_error = "catchup_window_exceeded"
            await session.commit()
            return

        state = await session.scalar(
            select(CampaignState).where(CampaignState.campaign_id == campaign.id).with_for_update()
        )
        if state is None:
            plan.status = PlanStatus.FAILED
            plan.last_error = "campaign_state_missing"
            await session.commit()
            return

        item = None
        if plan.post_item_id is not None:
            item = await session.get(PostItem, plan.post_item_id)
            if item is not None and item.status != ItemStatus.APPROVED:
                item = None
        if item is None:
            item = await self.content.next_approved_item(
                session,
                campaign.version_id,
                state.cursor_seq,
            )
        if item is None:
            campaign.status = CampaignStatus.BLOCKED
            campaign.blocked_reason = "no_content"
            campaign.next_run_at = None
            plan.status = PlanStatus.SKIPPED
            plan.last_error = "no_available_content"
            await session.commit()
            logger.warning(
                "no_available_content",
                channel_id=channel.id,
                campaign_id=campaign.id,
                transport=self.transport_kind,
            )
            return

        plan.post_item_id = item.id
        await session.flush()

        try:
            preview = await self.build_preview_for_item(session, item)
        except ValidationError as exc:
            item.status = ItemStatus.QUARANTINED
            item.disabled_reason = str(exc)
            plan.status = PlanStatus.FAILED
            plan.last_error = str(exc)
            await session.commit()
            logger.warning(
                "preview_invalid",
                channel_id=channel.id,
                item_id=item.id,
                reason=str(exc),
            )
            return

        started = time_module.monotonic()
        try:
            result = await self._deliver(channel, preview)
        except PostingRetryAfter as exc:
            await self._retry_later(
                session,
                plan,
                channel,
                item,
                now,
                timedelta(seconds=exc.seconds),
                exc,
            )
            return
        except PostingPermissionDenied as exc:
            channel.status = ChannelStatus.PERMISSION_MISSING
            channel.bot_is_admin = False
            channel.can_post = False
            campaign.status = CampaignStatus.BLOCKED
            campaign.blocked_reason = "permission_missing"
            campaign.next_run_at = None
            plan.status = PlanStatus.FAILED
            plan.last_error = str(exc)
            await self._record_delivery(
                session, plan, channel, item, DeliveryStatus.FAILED, exc, None
            )
            await session.commit()
            logger.warning(
                "posting_permission_denied",
                channel_id=channel.id,
                campaign_id=campaign.id,
            )
            return
        except PostingAuthExpired as exc:
            campaign.status = CampaignStatus.BLOCKED
            campaign.blocked_reason = "sender_auth_expired"
            campaign.next_run_at = None
            plan.status = PlanStatus.FAILED
            plan.last_error = str(exc)
            await self._record_delivery(
                session, plan, channel, item, DeliveryStatus.FAILED, exc, None
            )
            await session.commit()
            logger.warning(
                "posting_auth_expired",
                channel_id=channel.id,
                campaign_id=campaign.id,
            )
            return
        except PostingContentRejected as exc:
            item.status = ItemStatus.FAILED
            item.disabled_reason = str(exc)
            plan.status = PlanStatus.FAILED
            plan.last_error = str(exc)
            await self._record_delivery(
                session, plan, channel, item, DeliveryStatus.FAILED, exc, None
            )
            await session.commit()
            logger.warning(
                "posting_content_rejected",
                channel_id=channel.id,
                item_id=item.id,
                reason=str(exc),
            )
            return
        except PostingTransient as exc:
            if plan.attempts < 5:
                backoff = [2, 10, 60, 300][min(plan.attempts - 1, 3)]
                await self._retry_later(
                    session,
                    plan,
                    channel,
                    item,
                    now,
                    timedelta(seconds=backoff),
                    exc,
                )
                return
            plan.status = PlanStatus.FAILED
            plan.last_error = str(exc)
            await self._record_delivery(
                session, plan, channel, item, DeliveryStatus.FAILED, exc, None
            )
            await session.commit()
            return
        except PostingError as exc:
            plan.status = PlanStatus.FAILED
            plan.last_error = str(exc)
            await self._record_delivery(
                session, plan, channel, item, DeliveryStatus.FAILED, exc, None
            )
            await session.commit()
            logger.warning(
                "posting_failed",
                channel_id=channel.id,
                campaign_id=campaign.id,
                error_type=type(exc).__name__,
            )
            return

        latency_ms = int((time_module.monotonic() - started) * 1000)
        message_id = result.message_ids[0] if result.message_ids else None

        old_cursor = state.cursor_seq
        wrapped = old_cursor > 0 and item.seq <= old_cursor
        state.cursor_seq = item.seq
        if wrapped:
            state.cycle_no += 1
        state.last_sent_at = now
        state.period_key = plan.period_key
        state.sent_in_period += 1

        plan.status = PlanStatus.SENT
        plan.sent_at = now
        plan.last_error = None
        await self._record_delivery(
            session,
            plan,
            channel,
            item,
            DeliveryStatus.SENT,
            None,
            message_id,
            latency_ms=latency_ms,
        )
        await self.schedule.refresh_next_run(session, campaign, now)
        await session.commit()
        logger.info(
            "post_sent",
            channel_id=channel.id,
            campaign_id=campaign.id,
            plan_id=plan.id,
            item_id=item.id,
            message_id=message_id,
            transport=self.transport_kind,
        )

    async def _deliver(self, channel: Channel, preview: Preview) -> PostResult:
        return await self.transport.send(
            ChannelRef(
                id=channel.id,
                tg_chat_id=channel.tg_chat_id,
                title=channel.title,
            ),
            self._outgoing_post(preview),
        )

    def _outgoing_post(self, preview: Preview) -> OutgoingPost:
        button_label: str | None = None
        button_url: str | None = None
        if preview.button is not None:
            button_label, button_url = preview.button
        return OutgoingPost(
            text=preview.caption,
            media=list(preview.media),
            button_label=button_label,
            button_url=button_url,
        )

    async def send_preview(self, chat_id: int, preview: Preview) -> PostResult:
        """Send a preview to an arbitrary chat (legacy Bot DM previews)."""
        return await self.transport.send_to_chat(chat_id, self._outgoing_post(preview))

    async def _retry_later(
        self,
        session: AsyncSession,
        plan: Plan,
        channel: Channel,
        item: PostItem,
        now: datetime,
        delay: timedelta,
        exc: Exception,
    ) -> None:
        plan.status = PlanStatus.PLANNED
        plan.next_attempt_at = now + delay
        plan.last_error = str(exc)
        await self._record_delivery(session, plan, channel, item, DeliveryStatus.FAILED, exc, None)
        await session.commit()

    async def _record_delivery(
        self,
        session: AsyncSession,
        plan: Plan,
        channel: Channel,
        item: PostItem,
        status: DeliveryStatus,
        error: Exception | None,
        message_id: int | None,
        *,
        latency_ms: int | None = None,
    ) -> None:
        session.add(
            Delivery(
                channel_id=channel.id,
                campaign_id=plan.campaign_id,
                plan_id=plan.id,
                post_item_id=item.id,
                message_id=message_id,
                status=status,
                error_code=type(error).__name__ if error is not None else None,
                error_description=str(error) if error is not None else None,
                latency_ms=latency_ms,
            )
        )

    async def build_preview_for_item(
        self,
        session: AsyncSession,
        item: PostItem,
    ) -> Preview:
        assets = list(
            (
                await session.scalars(
                    select(ImageAsset)
                    .join(PostItemImage, PostItemImage.image_asset_id == ImageAsset.id)
                    .where(PostItemImage.post_item_id == item.id)
                    .order_by(PostItemImage.position)
                )
            ).all()
        )
        if not assets and item.image_asset_id is not None:
            legacy_asset = await session.get(ImageAsset, item.image_asset_id)
            if legacy_asset is not None:
                assets = [legacy_asset]

        caption = compose_html_text(item.text, item.hashtags)

        button: tuple[str, str] | None = None
        if isinstance(item.button, dict):
            label = item.button.get("label")
            url = item.button.get("url")
            if (
                isinstance(label, str)
                and isinstance(url, str)
                and url.startswith(("http://", "https://"))
            ):
                button = (label, url)

        if not assets:
            validate_visible_length(caption, has_photo=False)
            return Preview(
                caption=caption,
                media=[],
                button=button,
                item=item,
                assets=[],
            )

        if len(assets) > 1 and button is not None:
            raise ValidationError("多图相册帖子不支持按钮")
        validate_visible_length(caption, has_photo=True)

        media: list[Path] = []
        for asset in assets:
            if asset.status != ImageStatus.READY:
                raise ValidationError("内容没有可用图片")
            storage_key = asset.storage_key
            if storage_key is None:
                raise ValidationError(
                    "内容图片缺少本地文件；Bot API file_id 不能用于用户账号发送"
                )
            try:
                path = self.storage.path_for(storage_key)
            except ValueError as exc:
                raise ValidationError("内容图片路径不合法") from exc
            if not path.is_file():
                raise ValidationError(f"内容图片文件缺失：{storage_key}")
            media.append(path)
        return Preview(
            caption=caption,
            media=media,
            button=button,
            item=item,
            assets=assets,
        )

    async def preview_next(
        self,
        session: AsyncSession,
        campaign: Campaign,
    ) -> Preview:
        state = await session.get(CampaignState, campaign.id)
        if state is None:
            raise NotFound("定时内容计划状态不存在")
        item = await self.content.next_approved_item(
            session,
            campaign.version_id,
            state.cursor_seq,
        )
        if item is None:
            raise ValidationError("没有可用内容")
        return await self.build_preview_for_item(session, item)

    async def send_now(
        self,
        session: AsyncSession,
        campaign: Campaign,
        now: datetime,
    ) -> Plan:
        lock = self._send_locks.setdefault(campaign.id, asyncio.Lock())
        async with lock:
            fresh = await session.get(Campaign, campaign.id)
            if fresh is None or fresh.status != CampaignStatus.ACTIVE:
                raise ValidationError("定时内容计划未启用")
            plan = Plan(
                campaign_id=fresh.id,
                planned_at_utc=now,
                next_attempt_at=now,
                period_key="manual",
                status=PlanStatus.SENDING,
                claimed_by=self.worker_id,
                claimed_at=now,
                attempts=1,
            )
            session.add(plan)
            await session.flush()
            await self.process_plan(session, plan.id, now)
            return plan
