from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Campaign,
    CampaignState,
    Channel,
    Delivery,
    Topic,
    Version,
)
from app.domain.enums import CampaignStatus, FrequencyType
from app.domain.errors import NotFound, ValidationError
from app.services.scheduling import ScheduleService


@dataclass(frozen=True, slots=True)
class CampaignConfig:
    frequency_type: FrequencyType
    frequency_value: int
    jitter_days: int = 1
    strict_mode: bool = False
    strict_time: time = time(10, 0)
    time_window_start: time = time(9, 0)
    time_window_end: time = time(21, 0)
    catchup_hours: int = 2
    min_gap_minutes: int = 720
    max_per_day: int = 1
    timezone: str | None = None


class CampaignService:
    def __init__(self, schedule: ScheduleService) -> None:
        self.schedule = schedule

    async def get_for_channel(
        self,
        session: AsyncSession,
        channel_id: int,
    ) -> Campaign | None:
        stmt = (
            select(Campaign)
            .where(
                Campaign.channel_id == channel_id,
                Campaign.status != CampaignStatus.ARCHIVED,
            )
            .order_by(Campaign.created_at.desc())
            .limit(1)
        )
        return await session.scalar(stmt)

    async def get_state(
        self,
        session: AsyncSession,
        campaign_id: int,
    ) -> CampaignState | None:
        return await session.get(CampaignState, campaign_id)

    async def create(
        self,
        session: AsyncSession,
        *,
        channel: Channel,
        topic_id: int,
        version_id: int,
        created_by_user_id: int | None,
        config: CampaignConfig,
    ) -> tuple[Campaign, CampaignState]:
        self._validate_config(config)

        existing = await self.get_for_channel(session, channel.id)
        if existing is not None:
            raise ValidationError("这个频道已经有一个定时内容计划")

        topic = await session.get(Topic, topic_id)
        if topic is None or (topic.channel_id is not None and topic.channel_id != channel.id):
            raise NotFound("主题不存在或不属于该频道")
        version = await session.get(Version, version_id)
        if version is None or version.topic_id != topic.id:
            raise NotFound("版本不存在或不属于该主题")

        campaign = Campaign(
            channel_id=channel.id,
            topic_id=topic.id,
            version_id=version.id,
            frequency_type=config.frequency_type,
            frequency_value=config.frequency_value,
            jitter_days=config.jitter_days,
            strict_mode=config.strict_mode,
            strict_time=config.strict_time,
            time_window_start=config.time_window_start,
            time_window_end=config.time_window_end,
            timezone=config.timezone or channel.timezone,
            catchup_hours=config.catchup_hours,
            min_gap_minutes=config.min_gap_minutes,
            max_per_day=config.max_per_day,
            status=CampaignStatus.DRAFT,
            created_by_user_id=created_by_user_id,
        )
        session.add(campaign)
        await session.flush()

        state = CampaignState(
            campaign_id=campaign.id,
            cursor_seq=0,
            cycle_no=0,
            anchor_at=datetime.now(UTC),
            interval_index=0,
            sent_in_period=0,
        )
        session.add(state)
        await session.flush()
        return campaign, state

    async def activate(
        self,
        session: AsyncSession,
        campaign: Campaign,
        state: CampaignState,
        now: datetime | None = None,
    ) -> None:
        now = now or datetime.now(UTC)
        other = await session.scalar(
            select(Campaign.id).where(
                Campaign.channel_id == campaign.channel_id,
                Campaign.status == CampaignStatus.ACTIVE,
                Campaign.id != campaign.id,
            )
        )
        if other is not None:
            raise ValidationError("这个频道已经有启用中的定时内容计划")

        campaign.status = CampaignStatus.ACTIVE
        campaign.blocked_reason = None
        state.anchor_at = now
        await self.schedule.ensure_campaign(session, campaign, state, now)

    async def pause(
        self,
        session: AsyncSession,
        campaign: Campaign,
        *,
        now: datetime | None = None,
    ) -> None:
        now = now or datetime.now(UTC)
        campaign.status = CampaignStatus.PAUSED
        await self.schedule.delete_future_planned(session, campaign.id, now)
        await self.schedule.refresh_next_run(session, campaign)

    async def resume(
        self,
        session: AsyncSession,
        campaign: Campaign,
        state: CampaignState,
        *,
        now: datetime | None = None,
    ) -> None:
        now = now or datetime.now(UTC)
        other = await session.scalar(
            select(Campaign.id).where(
                Campaign.channel_id == campaign.channel_id,
                Campaign.status == CampaignStatus.ACTIVE,
                Campaign.id != campaign.id,
            )
        )
        if other is not None:
            raise ValidationError("这个频道已经有启用中的定时内容计划")
        campaign.status = CampaignStatus.ACTIVE
        campaign.blocked_reason = None
        await self.schedule.ensure_campaign(session, campaign, state, now)

    async def archive(
        self,
        session: AsyncSession,
        campaign: Campaign,
        *,
        now: datetime | None = None,
    ) -> None:
        """Remove a campaign from active use while keeping delivery history."""
        now = now or datetime.now(UTC)
        campaign.status = CampaignStatus.ARCHIVED
        campaign.next_run_at = None
        campaign.blocked_reason = None
        await self.schedule.delete_future_planned(session, campaign.id, now)

    async def recent_deliveries(
        self,
        session: AsyncSession,
        channel_id: int,
        *,
        limit: int = 10,
    ) -> list[Delivery]:
        stmt = (
            select(Delivery)
            .where(Delivery.channel_id == channel_id)
            .order_by(Delivery.created_at.desc())
            .limit(limit)
        )
        return list((await session.scalars(stmt)).all())

    @staticmethod
    def _validate_config(config: CampaignConfig) -> None:
        if not 0 <= config.jitter_days <= 3:
            raise ValidationError("抖动天数必须在 0–3 天之间")
        if config.catchup_hours < 0 or config.catchup_hours > 24:
            raise ValidationError("补发窗口必须在 0–24 小时之间")
        if config.min_gap_minutes < 0:
            raise ValidationError("最小发送间隔不能为负数")
        if not 1 <= config.max_per_day <= 5:
            raise ValidationError("每日发送上限必须在 1–5 之间")
        if config.time_window_end <= config.time_window_start:
            raise ValidationError("发送时间窗结束时间必须晚于开始时间")
        if config.timezone is not None:
            try:
                ZoneInfo(config.timezone)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValidationError("时区无效") from exc

        if config.frequency_type == FrequencyType.WEEKLY and not 1 <= config.frequency_value <= 7:
            raise ValidationError("每周发送次数必须在 1–7 之间")
        if config.frequency_type == FrequencyType.MONTHLY and not 1 <= config.frequency_value <= 28:
            raise ValidationError("每月发送次数必须在 1–28 之间")
        if (
            config.frequency_type == FrequencyType.INTERVAL_DAYS
            and not 1 <= config.frequency_value <= 365
        ):
            raise ValidationError("间隔天数必须在 1–365 之间")
