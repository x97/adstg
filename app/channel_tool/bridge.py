"""Bridge the channel tool's SQLite channel registry into PostgreSQL.

SQLite remains authoritative for accounts and channel membership.  PostgreSQL
only stores the channel row needed by themes, campaigns, plans and deliveries.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.channel_tool.service import ToolError
from app.config import Settings
from app.db.models import Campaign, Channel, Plan
from app.domain.enums import CampaignStatus, ChannelStatus, PlanStatus

if TYPE_CHECKING:
    from app.channel_tool.accounts import AccountManager

logger = structlog.get_logger(__name__)

_CHANNEL_ID_LIMIT = 9_999_999_999
_CHANNEL_PREFIX = 10**12


def to_pg_chat_id(tool_channel_id: int) -> int:
    """Convert a Telethon channel id to the Bot API marked id (-100...)."""
    value = int(tool_channel_id)
    if not 1 <= value <= _CHANNEL_ID_LIMIT:
        raise ValueError("invalid Telegram channel id")
    return -(_CHANNEL_PREFIX + value)


def to_tool_channel_id(tg_chat_id: int) -> int | None:
    """Reverse :func:`to_pg_chat_id`; return None for non-channel ids."""
    if tg_chat_id > -_CHANNEL_PREFIX:
        return None
    value = -tg_chat_id - _CHANNEL_PREFIX
    if not 1 <= value <= _CHANNEL_ID_LIMIT:
        return None
    return value


class ChannelBridge:
    def __init__(self, settings: Settings, manager: AccountManager) -> None:
        self._settings = settings
        self._manager = manager

    async def ensure_channel(
        self,
        session: AsyncSession,
        tool_channel_id: int,
        *,
        timezone: str | None = None,
    ) -> Channel:
        """Create or adopt the PostgreSQL row for a tool-managed channel."""
        detail = await self._manager.channel_detail(tool_channel_id)
        tg_chat_id = to_pg_chat_id(int(detail["id"]))
        now = datetime.now(UTC)
        channel = await session.scalar(
            select(Channel).where(Channel.tg_chat_id == tg_chat_id)
        )
        if channel is None:
            channel = Channel(
                tg_chat_id=tg_chat_id,
                title=str(detail.get("title") or ""),
                username=detail.get("username"),
                status=ChannelStatus.CONNECTED,
                bot_is_admin=False,
                can_post=True,
                posting_transport="telethon",
                timezone=timezone or self._settings.default_timezone,
                added_by_user_id=None,
                last_verified_at=now,
                terms_accepted_at=now,
                terms_version=self._settings.terms_version,
            )
            session.add(channel)
            await session.flush()
            return channel

        was_bot = (channel.posting_transport or "bot") == "bot"
        channel.title = str(detail.get("title") or channel.title)
        channel.username = detail.get("username")
        channel.status = ChannelStatus.CONNECTED
        channel.bot_is_admin = False
        channel.can_post = True
        channel.posting_transport = "telethon"
        channel.removed_at = None
        channel.purge_after = None
        channel.blocked_reason = None
        channel.last_verified_at = now
        if was_bot:
            await self._pause_bot_campaigns(session, channel.id, now)
        await session.flush()
        return channel

    async def _pause_bot_campaigns(
        self,
        session: AsyncSession,
        channel_id: int,
        now: datetime,
    ) -> None:
        campaign_ids = list(
            (
                await session.scalars(
                    select(Campaign.id).where(
                        Campaign.channel_id == channel_id,
                        Campaign.status == CampaignStatus.ACTIVE,
                    )
                )
            ).all()
        )
        if not campaign_ids:
            return
        await session.execute(
            update(Campaign)
            .where(Campaign.id.in_(campaign_ids))
            .values(
                status=CampaignStatus.PAUSED,
                blocked_reason="migration_review_required",
                next_run_at=None,
            )
        )
        await session.execute(
            delete(Plan).where(
                Plan.campaign_id.in_(campaign_ids),
                Plan.status == PlanStatus.PLANNED,
                Plan.planned_at_utc >= now,
            )
        )
        logger.warning(
            "channel_bridge_paused_bot_campaigns",
            channel_id=channel_id,
            campaigns=len(campaign_ids),
        )

    async def sync_active_channels(
        self,
        session: AsyncSession,
        now: datetime,
    ) -> None:
        """Block campaigns whose tool channel disappeared from the registry."""
        try:
            tool_channels = await self._manager.list_channels()
        except Exception as exc:
            logger.warning(
                "channel_bridge_list_failed",
                error_type=type(exc).__name__,
            )
            return
        managed = {int(item["id"]) for item in tool_channels}
        rows = (
            await session.execute(
                select(Channel, Campaign)
                .join(Campaign, Campaign.channel_id == Channel.id)
                .where(
                    Channel.posting_transport == "telethon",
                    Campaign.status != CampaignStatus.ARCHIVED,
                )
            )
        ).all()
        archived = 0
        blocked = 0
        changed = False
        archived_ids: list[int] = []
        for channel, campaign in rows:
            tool_id = to_tool_channel_id(channel.tg_chat_id)
            if tool_id is not None and tool_id in managed:
                continue
            # A registered channel with no currently connected account is
            # temporarily unavailable, not deleted. Only archive when the
            # channel record itself is gone (e.g. removed from the tool).
            record_exists = False
            if tool_id is not None:
                try:
                    await self._manager.channel_detail(tool_id)
                    record_exists = True
                except ToolError as exc:
                    if exc.code != "CHANNEL_NOT_FOUND":
                        logger.warning(
                            "channel_bridge_channel_check_failed",
                            tool_channel_id=tool_id,
                            code=exc.code,
                        )
                        continue
            if (
                channel.status != ChannelStatus.PERMISSION_MISSING
                or channel.can_post
            ):
                channel.status = ChannelStatus.PERMISSION_MISSING
                channel.can_post = False
                changed = True
            if record_exists:
                if campaign.status != CampaignStatus.BLOCKED:
                    campaign.status = CampaignStatus.BLOCKED
                    campaign.blocked_reason = "channel_not_available"
                    campaign.next_run_at = None
                    blocked += 1
                    changed = True
                continue
            if campaign.status != CampaignStatus.ARCHIVED:
                campaign.status = CampaignStatus.ARCHIVED
                campaign.blocked_reason = None
                campaign.next_run_at = None
                archived_ids.append(campaign.id)
                archived += 1
                changed = True
        if archived_ids:
            await session.execute(
                delete(Plan).where(
                    Plan.campaign_id.in_(archived_ids),
                    Plan.status == PlanStatus.PLANNED,
                    Plan.planned_at_utc >= now,
                )
            )
        if changed:
            await session.commit()
            logger.warning(
                "channel_bridge_synced_unmanaged",
                archived=archived,
                blocked=blocked,
            )
