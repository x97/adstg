"""PostgreSQL integration tests for the channel bridge and sender.

Run with a disposable database, for example:

    TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/autotg_test \
        .venv/bin/pytest -q tests/test_admin_postgres.py

The fixture drops and recreates the public schema, so never point this at a
database you care about.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from sqlalchemy import select

from app.channel_tool.bridge import ChannelBridge
from app.channel_tool.service import ToolError
from app.config import Settings
from app.db.models import (
    Campaign,
    CampaignState,
    Channel,
    Delivery,
    Plan,
    PostItem,
    Topic,
    Version,
)
from app.db.session import build_engine, build_session_factory
from app.domain.enums import (
    CampaignStatus,
    ChannelStatus,
    DeliveryStatus,
    FrequencyType,
    ItemStatus,
    PlanStatus,
    ReviewMode,
    VersionStatus,
)
from app.services.campaigns import CampaignConfig, CampaignService
from app.services.content import ContentService
from app.services.image_storage import ImageStorage
from app.services.posting import (
    ChannelRef,
    OutgoingPost,
    PostingAuthExpired,
    PostingPermissionDenied,
    PostResult,
)
from app.services.scheduling import ScheduleService
from app.services.sender import SenderService
from app.services.versions import VersionService

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "docs" / "schema.sql"

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL is not set",
)


class _Manager:
    def __init__(self, detail: dict[str, Any]) -> None:
        self.detail = detail
        self.channels: list[dict[str, Any]] = [detail]

    async def channel_detail(self, channel_id: int) -> dict[str, Any]:
        if not self.channels:
            raise ToolError("CHANNEL_NOT_FOUND", "channel gone", status=404)
        return self.detail

    async def list_channels(self, account: str | None = None) -> list[dict[str, Any]]:
        return self.channels


class _FakeTransport:
    def __init__(self) -> None:
        self.sent: list[tuple[ChannelRef, OutgoingPost]] = []

    async def send(self, channel: ChannelRef, post: OutgoingPost) -> PostResult:
        self.sent.append((channel, post))
        return PostResult(message_ids=[555])

    async def send_to_chat(self, chat_id: int, post: OutgoingPost) -> PostResult:
        raise AssertionError("not used")


@pytest.fixture
async def session_factory(tmp_path: Path) -> Any:
    assert TEST_DATABASE_URL is not None
    dsn = TEST_DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        await connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        await connection.close()
    engine = build_engine(TEST_DATABASE_URL)
    factory = build_session_factory(engine)
    try:
        yield factory
    finally:
        await engine.dispose()


def _settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=database_url,
        default_timezone="Asia/Shanghai",
        image_storage_dir=str(tmp_path / "images"),
    )


def _topic(name: str = "Theme") -> Topic:
    return Topic(
        channel_id=None,
        name=name,
        description="",
        hashtags=[],
        banned_words=[],
        image_config={},
    )


def _version(topic_id: int, name: str = "V1") -> Version:
    return Version(
        topic_id=topic_id,
        name=name,
        target_count=10,
        status=VersionStatus.READY,
        review_mode=ReviewMode.AUTO,
        generation_config={},
    )


def _campaign(channel_id: int, topic_id: int, version_id: int) -> Campaign:
    return Campaign(
        channel_id=channel_id,
        topic_id=topic_id,
        version_id=version_id,
        frequency_type=FrequencyType.INTERVAL_DAYS,
        frequency_value=1,
        jitter_days=1,
        strict_mode=False,
        strict_time=time(10, 0),
        time_window_start=time(9, 0),
        time_window_end=time(21, 0),
        timezone="Asia/Shanghai",
        catchup_hours=2,
        min_gap_minutes=720,
        max_per_day=1,
        status=CampaignStatus.ACTIVE,
    )


async def test_bridge_creates_channel_without_bot_user(
    session_factory: Any, tmp_path: Path
) -> None:
    assert TEST_DATABASE_URL is not None
    bridge = ChannelBridge(
        _settings(TEST_DATABASE_URL, tmp_path),
        _Manager({"id": 1001, "title": "Test", "username": "test"}),
    )
    async with session_factory() as session:
        channel = await bridge.ensure_channel(session, 1001)
        await session.commit()
        assert channel.tg_chat_id == -(10**12 + 1001)
        assert channel.posting_transport == "telethon"
        assert channel.status == ChannelStatus.CONNECTED
        assert channel.added_by_user_id is None


async def test_bridge_adopts_bot_channel_and_pauses_plans(
    session_factory: Any, tmp_path: Path
) -> None:
    assert TEST_DATABASE_URL is not None
    now = datetime.now(UTC)
    async with session_factory() as session:
        channel = Channel(
            tg_chat_id=-(10**12 + 1001),
            title="Old Bot Channel",
            status=ChannelStatus.CONNECTED,
            posting_transport="bot",
            can_post=True,
        )
        session.add(channel)
        await session.flush()
        topic = _topic()
        session.add(topic)
        await session.flush()
        version = _version(topic.id)
        session.add(version)
        await session.flush()
        campaign = _campaign(channel.id, topic.id, version.id)
        session.add(campaign)
        await session.flush()
        plan = Plan(
            campaign_id=campaign.id,
            planned_at_utc=now + timedelta(hours=1),
            next_attempt_at=now + timedelta(hours=1),
            period_key="test",
            status=PlanStatus.PLANNED,
        )
        session.add(plan)
        await session.commit()

        bridge = ChannelBridge(
            _settings(TEST_DATABASE_URL, tmp_path),
            _Manager({"id": 1001, "title": "New Title", "username": "new"}),
        )
        channel_id = channel.id
        campaign_id = campaign.id
        plan_id = plan.id
        await bridge.ensure_channel(session, 1001)
        await session.commit()

    async with session_factory() as verify:
        adopted = await verify.get(Channel, channel_id)
        assert adopted is not None
        assert adopted.posting_transport == "telethon"
        assert adopted.title == "New Title"
        assert adopted.blocked_reason is None

        refreshed = await verify.get(Campaign, campaign_id)
        assert refreshed is not None
        assert refreshed.status == CampaignStatus.PAUSED
        assert refreshed.blocked_reason == "migration_review_required"
        remaining = await verify.scalar(select(Plan).where(Plan.id == plan_id))
        assert remaining is None


async def test_sender_sends_due_plan_and_advances_cursor(
    session_factory: Any, tmp_path: Path
) -> None:
    assert TEST_DATABASE_URL is not None
    now = datetime.now(UTC)
    settings = _settings(TEST_DATABASE_URL, tmp_path)
    bridge = ChannelBridge(
        settings,
        _Manager({"id": 2002, "title": "Sender Test", "username": None}),
    )
    storage = ImageStorage(settings.image_storage_dir)
    versions = VersionService()
    content = ContentService(storage, versions)
    schedule = ScheduleService()
    transport = _FakeTransport()
    sender = SenderService(
        content=content,
        storage=storage,
        schedule=schedule,
        transport=transport,
        transport_kind="telethon",
    )
    campaigns = CampaignService(schedule)

    async with session_factory() as session:
        channel = await bridge.ensure_channel(session, 2002)
        topic = _topic()
        session.add(topic)
        await session.flush()
        version = _version(topic.id)
        session.add(version)
        await session.flush()
        item = PostItem(
            version_id=version.id,
            seq=1,
            text="Hello from PostgreSQL",
            hashtags=[],
            status=ItemStatus.APPROVED,
            content_hash="test-hash",
        )
        session.add(item)
        campaign, state = await campaigns.create(
            session,
            channel=channel,
            topic_id=topic.id,
            version_id=version.id,
            created_by_user_id=None,
            config=CampaignConfig(
                frequency_type=FrequencyType.INTERVAL_DAYS,
                frequency_value=1,
                timezone="Asia/Shanghai",
            ),
        )
        await campaigns.activate(session, campaign, state, now=now)
        plan = Plan(
            campaign_id=campaign.id,
            planned_at_utc=now - timedelta(minutes=1),
            next_attempt_at=now,
            period_key="manual",
            status=PlanStatus.PLANNED,
        )
        session.add(plan)
        await session.commit()
        campaign_id = campaign.id
        plan_id = plan.id

        processed = await sender.run_once(session, now)
        assert processed >= 1
        sent_plan = await session.get(Plan, plan_id)
        assert sent_plan is not None
        assert sent_plan.status == PlanStatus.SENT
        delivery = await session.scalar(
            select(Delivery).where(Delivery.plan_id == plan_id)
        )
        assert delivery is not None
        assert delivery.status == DeliveryStatus.SENT
        refreshed_state = await session.get(CampaignState, campaign_id)
        assert refreshed_state is not None
        assert refreshed_state.cursor_seq == 1
        assert len(transport.sent) == 1
        assert transport.sent[0][1].text == "Hello from PostgreSQL"


async def test_bridge_blocks_campaign_when_channel_disappears(
    session_factory: Any, tmp_path: Path
) -> None:
    assert TEST_DATABASE_URL is not None
    now = datetime.now(UTC)
    detail = {"id": 3003, "title": "Managed", "username": None}
    manager = _Manager(detail)
    manager.channels = [detail]
    bridge = ChannelBridge(_settings(TEST_DATABASE_URL, tmp_path), manager)

    async with session_factory() as session:
        channel = await bridge.ensure_channel(session, 3003)
        topic = _topic()
        session.add(topic)
        await session.flush()
        version = _version(topic.id)
        session.add(version)
        await session.flush()
        campaign = _campaign(channel.id, topic.id, version.id)
        session.add(campaign)
        await session.commit()
        channel_id = channel.id
        campaign_id = campaign.id

        manager.channels = []
        await bridge.sync_active_channels(session, now)
        await session.commit()

    async with session_factory() as verify:
        channel = await verify.get(Channel, channel_id)
        assert channel is not None
        assert channel.status == ChannelStatus.PERMISSION_MISSING
        campaign = await verify.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status == CampaignStatus.ARCHIVED
        assert campaign.blocked_reason is None


class _FailingTransport:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def send(self, channel: ChannelRef, post: OutgoingPost) -> PostResult:
        raise self.error

    async def send_to_chat(self, chat_id: int, post: OutgoingPost) -> PostResult:
        raise self.error


@pytest.mark.parametrize(
    ("error", "expected_channel_status", "expected_reason"),
    [
        (
            PostingPermissionDenied("not an admin"),
            ChannelStatus.PERMISSION_MISSING,
            "permission_missing",
        ),
        (
            PostingAuthExpired("session expired"),
            ChannelStatus.CONNECTED,
            "sender_auth_expired",
        ),
    ],
)
async def test_sender_blocks_campaign_on_transport_error(
    session_factory: Any,
    tmp_path: Path,
    error: Exception,
    expected_channel_status: ChannelStatus,
    expected_reason: str,
) -> None:
    assert TEST_DATABASE_URL is not None
    now = datetime.now(UTC)
    settings = _settings(TEST_DATABASE_URL, tmp_path)
    bridge = ChannelBridge(
        settings,
        _Manager({"id": 4004, "title": "Error Channel", "username": None}),
    )
    storage = ImageStorage(settings.image_storage_dir)
    versions = VersionService()
    content = ContentService(storage, versions)
    schedule = ScheduleService()
    sender = SenderService(
        content=content,
        storage=storage,
        schedule=schedule,
        transport=_FailingTransport(error),
        transport_kind="telethon",
    )
    campaigns = CampaignService(schedule)

    async with session_factory() as session:
        channel = await bridge.ensure_channel(session, 4004)
        topic = _topic()
        session.add(topic)
        await session.flush()
        version = _version(topic.id)
        session.add(version)
        await session.flush()
        item = PostItem(
            version_id=version.id,
            seq=1,
            text="Will fail",
            hashtags=[],
            status=ItemStatus.APPROVED,
            content_hash="fail-hash",
        )
        session.add(item)
        campaign, state = await campaigns.create(
            session,
            channel=channel,
            topic_id=topic.id,
            version_id=version.id,
            created_by_user_id=None,
            config=CampaignConfig(
                frequency_type=FrequencyType.INTERVAL_DAYS,
                frequency_value=1,
            ),
        )
        await campaigns.activate(session, campaign, state, now=now)
        plan = Plan(
            campaign_id=campaign.id,
            planned_at_utc=now - timedelta(minutes=1),
            next_attempt_at=now,
            period_key="manual",
            status=PlanStatus.PLANNED,
        )
        session.add(plan)
        await session.commit()
        channel_id = channel.id
        campaign_id = campaign.id
        plan_id = plan.id

        processed = await sender.run_once(session, now)
        assert processed >= 1

    async with session_factory() as verify:
        sent_plan = await verify.get(Plan, plan_id)
        assert sent_plan is not None
        assert sent_plan.status == PlanStatus.FAILED
        channel = await verify.get(Channel, channel_id)
        assert channel is not None
        assert channel.status == expected_channel_status
        campaign = await verify.get(Campaign, campaign_id)
        assert campaign is not None
        assert campaign.status == CampaignStatus.BLOCKED
        assert campaign.blocked_reason == expected_reason
        delivery = await verify.scalar(
            select(Delivery).where(Delivery.plan_id == plan_id)
        )
        assert delivery is not None
        assert delivery.status == DeliveryStatus.FAILED
