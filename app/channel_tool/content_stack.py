"""Build the PostgreSQL content stack used by the channel tool."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.channel_tool.accounts import AccountManager
from app.channel_tool.bridge import ChannelBridge
from app.channel_tool.poster import TelethonPoster
from app.config import Settings
from app.db.session import build_engine, build_session_factory
from app.services.campaigns import CampaignService
from app.services.content import ContentService
from app.services.image_storage import ImageStorage
from app.services.scheduler_runner import SchedulerRunner
from app.services.scheduling import ScheduleService
from app.services.sender import SenderService
from app.services.topics import TopicService
from app.services.versions import VersionService


class AutomationUnavailable(RuntimeError):
    """The PostgreSQL content stack could not be initialized."""


@dataclass
class ContentStack:
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    bridge: ChannelBridge
    topics: TopicService
    versions: VersionService
    content: ContentService
    storage: ImageStorage
    campaigns: CampaignService
    schedule: ScheduleService
    sender: SenderService
    scheduler: SchedulerRunner
    ready: bool = True


async def build_content_stack(
    settings: Settings,
    manager: AccountManager,
) -> ContentStack:
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
            await connection.execute(text("SELECT posting_transport FROM channels LIMIT 1"))

        storage = ImageStorage(settings.image_storage_dir)
        schedule = ScheduleService()
        versions = VersionService()
        content = ContentService(storage, versions)
        campaigns = CampaignService(schedule)
        bridge = ChannelBridge(settings, manager)
        sender = SenderService(
            content=content,
            storage=storage,
            schedule=schedule,
            transport=TelethonPoster(manager),
            transport_kind="telethon",
        )
        scheduler = SchedulerRunner(
            session_factory=session_factory,
            schedule=schedule,
            sender=sender,
            interval_seconds=settings.scheduler_interval_seconds,
            before_tick=bridge.sync_active_channels,
        )
        return ContentStack(
            engine=engine,
            session_factory=session_factory,
            bridge=bridge,
            topics=TopicService(),
            versions=versions,
            content=content,
            storage=storage,
            campaigns=campaigns,
            schedule=schedule,
            sender=sender,
            scheduler=scheduler,
        )
    except Exception as exc:
        await engine.dispose()
        raise AutomationUnavailable(
            "内容与投放不可用：请检查 DATABASE_URL，并先运行 "
            "python scripts/apply_migrations.py"
        ) from exc
