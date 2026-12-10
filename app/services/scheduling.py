from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Campaign, CampaignState, Plan
from app.domain.enums import CampaignStatus, FrequencyType, PlanStatus

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class PlanDraft:
    planned_at_utc: datetime
    period_key: str


def period_bounds(
    now: datetime, timezone: ZoneInfo, frequency: FrequencyType
) -> tuple[datetime, datetime]:
    local = now.astimezone(timezone)
    if frequency == FrequencyType.WEEKLY:
        start_date = local.date() - timedelta(days=local.weekday())
        start = datetime.combine(start_date, time.min, tzinfo=timezone)
        return start, start + timedelta(days=7)

    start = datetime(local.year, local.month, 1, tzinfo=timezone)
    if local.month == 12:
        end = datetime(local.year + 1, 1, 1, tzinfo=timezone)
    else:
        end = datetime(local.year, local.month + 1, 1, tzinfo=timezone)
    return start, end


def period_key(period_start: datetime, frequency: FrequencyType) -> str:
    if frequency == FrequencyType.WEEKLY:
        iso = period_start.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    return f"{period_start.year}-{period_start.month:02d}"


def quota_for_period(
    campaign: Campaign,
    state: CampaignState,
    period_start: datetime,
    period_end: datetime,
) -> int:
    total_days = (period_end.date() - period_start.date()).days
    if total_days <= 0:
        return 0
    base = campaign.frequency_value
    anchor_local = state.anchor_at.astimezone(period_start.tzinfo)
    if anchor_local >= period_end:
        return 0
    if anchor_local <= period_start:
        return min(base, total_days)

    start_day = max(period_start.date(), anchor_local.date())
    remaining = (period_end.date() - start_day).days
    if remaining <= 0:
        return 0
    prorated = round(base * remaining / total_days)
    return max(1, min(base, remaining, prorated))


def build_period_dates(
    period_start: date,
    total_days: int,
    quota: int,
    jitter_days: int,
    *,
    strict: bool,
    rng: random.Random,
) -> list[date]:
    if quota <= 0 or total_days <= 0:
        return []
    quota = min(quota, total_days)
    if quota >= total_days:
        return [period_start + timedelta(days=i) for i in range(total_days)]

    dates: list[date] = []
    previous: date | None = None
    for index in range(quota):
        base_index = int(index * total_days / quota)
        base_date = period_start + timedelta(days=base_index)
        remaining_after = quota - index - 1
        latest = period_start + timedelta(days=total_days - 1 - remaining_after)

        if strict:
            candidate = base_date
        else:
            candidate = base_date + timedelta(days=rng.randint(-jitter_days, jitter_days))
            candidate = max(period_start, min(candidate, latest))

        if previous is not None and candidate <= previous:
            candidate = previous + timedelta(days=1)
        if candidate > latest:
            candidate = latest
        if previous is not None and candidate <= previous:
            candidate = previous + timedelta(days=1)

        dates.append(candidate)
        previous = candidate
    return dates


def _random_time(rng: random.Random, start: time, end: time) -> time:
    start_minutes = start.hour * 60 + start.minute
    end_minutes = end.hour * 60 + end.minute
    if end_minutes <= start_minutes:
        end_minutes = start_minutes + 1
    value = rng.randint(start_minutes, end_minutes)
    return time(hour=value // 60, minute=value % 60)


class ScheduleService:
    async def ensure_all_active(self, session: AsyncSession, now: datetime) -> int:
        campaigns = list(
            (
                await session.scalars(
                    select(Campaign).where(Campaign.status == CampaignStatus.ACTIVE)
                )
            ).all()
        )
        changed = 0
        for campaign in campaigns:
            try:
                state = await session.get(CampaignState, campaign.id)
                if state is None:
                    continue
                changed += await self.ensure_campaign(session, campaign, state, now)
            except Exception:
                logger.exception(
                    "ensure_campaign_failed",
                    campaign_id=campaign.id,
                )
        await session.commit()
        return changed

    async def ensure_campaign(
        self,
        session: AsyncSession,
        campaign: Campaign,
        state: CampaignState,
        now: datetime,
        *,
        horizon_days: int = 30,
    ) -> int:
        timezone = ZoneInfo(campaign.timezone)
        if campaign.frequency_type == FrequencyType.INTERVAL_DAYS:
            drafts = self._interval_drafts(campaign, state, now, timezone, horizon_days)
        else:
            drafts = self._period_drafts(campaign, state, now, timezone, horizon_days)

        if drafts:
            stmt = pg_insert(Plan).values(
                [
                    {
                        "campaign_id": campaign.id,
                        "planned_at_utc": draft.planned_at_utc,
                        "next_attempt_at": draft.planned_at_utc,
                        "period_key": draft.period_key,
                        "status": PlanStatus.PLANNED,
                    }
                    for draft in drafts
                ]
            )
            stmt = stmt.on_conflict_do_nothing(
                index_elements=[Plan.campaign_id, Plan.planned_at_utc]
            )
            await session.execute(stmt)

        next_run = await session.scalar(
            select(func.min(Plan.planned_at_utc)).where(
                Plan.campaign_id == campaign.id,
                Plan.status == PlanStatus.PLANNED,
                Plan.planned_at_utc >= now,
            )
        )
        campaign.next_run_at = next_run
        return len(drafts)

    def _period_drafts(
        self,
        campaign: Campaign,
        state: CampaignState,
        now: datetime,
        timezone: ZoneInfo,
        horizon_days: int,
    ) -> list[PlanDraft]:
        until = now + timedelta(days=horizon_days)
        local_now = now.astimezone(timezone)
        start, end = period_bounds(local_now, timezone, campaign.frequency_type)
        drafts: list[PlanDraft] = []

        for _ in range(12):
            if start.astimezone(UTC) > until:
                break
            quota = quota_for_period(campaign, state, start, end)
            key = period_key(start, campaign.frequency_type)
            rng = random.Random(f"{campaign.id}:{key}")
            dates = build_period_dates(
                start.date(),
                (end.date() - start.date()).days,
                quota,
                campaign.jitter_days,
                strict=campaign.strict_mode,
                rng=rng,
            )
            for day in dates:
                if campaign.strict_mode:
                    local_time = campaign.strict_time
                else:
                    local_time = _random_time(
                        rng,
                        campaign.time_window_start,
                        campaign.time_window_end,
                    )
                planned = datetime.combine(day, local_time, tzinfo=timezone).astimezone(UTC)
                if planned > now:
                    drafts.append(PlanDraft(planned_at_utc=planned, period_key=key))

            if campaign.frequency_type == FrequencyType.WEEKLY:
                start = end
                end = start + timedelta(days=7)
            else:
                start = end
                if start.month == 12:
                    end = datetime(start.year + 1, 1, 1, tzinfo=timezone)
                else:
                    end = datetime(start.year, start.month + 1, 1, tzinfo=timezone)

        return drafts

    def _interval_drafts(
        self,
        campaign: Campaign,
        state: CampaignState,
        now: datetime,
        timezone: ZoneInfo,
        horizon_days: int,
    ) -> list[PlanDraft]:
        until = now + timedelta(days=horizon_days)
        anchor_local = state.anchor_at.astimezone(timezone)
        interval = timedelta(days=campaign.frequency_value)
        min_gap = timedelta(minutes=campaign.min_gap_minutes)
        drafts: list[PlanDraft] = []
        index = state.interval_index
        last_at: datetime | None = state.last_sent_at
        last_date: date | None = last_at.astimezone(timezone).date() if last_at else None

        for _ in range(365):
            base_local = anchor_local + interval * index
            if base_local.astimezone(UTC) > until:
                break
            rng = random.Random(f"{campaign.id}:interval:{index}")
            if campaign.strict_mode:
                day = base_local.date()
                local_time = campaign.strict_time
            else:
                day = base_local.date() + timedelta(
                    days=rng.randint(-campaign.jitter_days, campaign.jitter_days)
                )
                local_time = _random_time(
                    rng,
                    campaign.time_window_start,
                    campaign.time_window_end,
                )
            planned = datetime.combine(day, local_time, tzinfo=timezone).astimezone(UTC)
            if planned <= now:
                index += 1
                continue
            if last_date is not None and day <= last_date:
                day = last_date + timedelta(days=1)
                planned = datetime.combine(
                    day,
                    campaign.time_window_start,
                    tzinfo=timezone,
                ).astimezone(UTC)
            if last_at is not None and planned < last_at + min_gap:
                day = last_at.astimezone(timezone).date() + timedelta(days=1)
                planned = datetime.combine(
                    day,
                    campaign.time_window_start,
                    tzinfo=timezone,
                ).astimezone(UTC)
            if planned > until:
                break
            drafts.append(PlanDraft(planned_at_utc=planned, period_key="interval"))
            last_at = planned
            last_date = planned.astimezone(timezone).date()
            index += 1

        state.interval_index = index
        state.period_key = "interval"
        return drafts

    async def delete_future_planned(
        self,
        session: AsyncSession,
        campaign_id: int,
        now: datetime,
    ) -> int:
        result = await session.execute(
            delete(Plan).where(
                Plan.campaign_id == campaign_id,
                Plan.status == PlanStatus.PLANNED,
                Plan.planned_at_utc > now,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def refresh_next_run(
        self,
        session: AsyncSession,
        campaign: Campaign,
        now: datetime | None = None,
    ) -> None:
        now = now or datetime.now(UTC)
        campaign.next_run_at = await session.scalar(
            select(func.min(Plan.planned_at_utc)).where(
                Plan.campaign_id == campaign.id,
                Plan.status == PlanStatus.PLANNED,
                Plan.planned_at_utc >= now,
            )
        )
