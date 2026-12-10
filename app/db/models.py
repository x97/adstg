from __future__ import annotations

from datetime import datetime, time
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy import (
    text as sql_text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.domain.enums import (
    AdminRole,
    CampaignStatus,
    ChannelStatus,
    CloneStatus,
    DeliveryStatus,
    FrequencyType,
    ImageSourceType,
    ImageStatus,
    ItemStatus,
    PlanStatus,
    ReviewMode,
    RiskLevel,
    TopicStatus,
    VersionStatus,
)

ChannelStatusEnum = SAEnum(
    ChannelStatus,
    name="channel_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
TopicStatusEnum = SAEnum(
    TopicStatus,
    name="topic_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
VersionStatusEnum = SAEnum(
    VersionStatus,
    name="version_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
ReviewModeEnum = SAEnum(
    ReviewMode,
    name="review_mode",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
ItemStatusEnum = SAEnum(
    ItemStatus,
    name="item_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
ImageSourceTypeEnum = SAEnum(
    ImageSourceType,
    name="image_source_type",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
ImageStatusEnum = SAEnum(
    ImageStatus,
    name="image_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
FrequencyTypeEnum = SAEnum(
    FrequencyType,
    name="frequency_type",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
CampaignStatusEnum = SAEnum(
    CampaignStatus,
    name="campaign_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
PlanStatusEnum = SAEnum(
    PlanStatus,
    name="plan_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
DeliveryStatusEnum = SAEnum(
    DeliveryStatus,
    name="delivery_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
RiskLevelEnum = SAEnum(
    RiskLevel,
    name="risk_level",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
AdminRoleEnum = SAEnum(
    AdminRole,
    name="admin_role",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)
CloneStatusEnum = SAEnum(
    CloneStatus,
    name="clone_status",
    native_enum=True,
    create_constraint=False,
    validate_strings=True,
    values_callable=lambda enum_cls: [item.value for item in enum_cls],
)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tg_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(255))
    first_name: Mapped[str | None] = mapped_column(String(255))
    language_code: Mapped[str | None] = mapped_column(String(16))
    dm_open: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sql_text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class Channel(Base):
    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tg_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    username: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[ChannelStatus] = mapped_column(
        ChannelStatusEnum,
        nullable=False,
        default=ChannelStatus.PERMISSION_MISSING,
        server_default=sql_text("'permission_missing'"),
    )
    bot_is_admin: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sql_text("false"),
    )
    can_post: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sql_text("false"),
    )
    posting_transport: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="bot",
        server_default=sql_text("'bot'"),
    )
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Asia/Shanghai",
        server_default=sql_text("'Asia/Shanghai'"),
    )
    added_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terms_version: Mapped[str | None] = mapped_column(String(32))
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ChannelAdminCache(Base):
    __tablename__ = "channel_admins_cache"

    channel_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("channels.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tg_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    is_anonymous: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sql_text("false"),
    )
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class OnboardingToken(Base):
    __tablename__ = "onboarding_tokens"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    channel_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("channels.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class TermsAcceptance(Base):
    __tablename__ = "terms_acceptances"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "channel_id",
            "terms_version",
            name="uq_terms_acceptances_user_channel_version",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    channel_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("channels.id", ondelete="CASCADE"),
        nullable=False,
    )
    terms_version: Mapped[str] = mapped_column(String(32), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    actor_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("channels.id", ondelete="SET NULL"),
    )
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(64))
    target_id: Mapped[str | None] = mapped_column(String(64))
    before_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    request_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class ProcessedUpdate(Base):
    __tablename__ = "processed_updates"

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    update_type: Mapped[str | None] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class Topic(Base):
    __tablename__ = "topics"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("channels.id", ondelete="CASCADE"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(
        String(16), nullable=False, default="zh-CN", server_default="zh-CN"
    )
    tone: Mapped[str | None] = mapped_column(Text)
    audience: Mapped[str | None] = mapped_column(Text)
    length_min: Mapped[int] = mapped_column(Integer, nullable=False, default=80)
    length_max: Mapped[int] = mapped_column(Integer, nullable=False, default=400)
    cta_text: Mapped[str | None] = mapped_column(Text)
    cta_url: Mapped[str | None] = mapped_column(String(512))
    hashtags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    banned_words: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    image_style: Mapped[str | None] = mapped_column(Text)
    image_source: Mapped[ImageSourceType] = mapped_column(
        ImageSourceTypeEnum,
        nullable=False,
        default=ImageSourceType.UPLOAD,
        server_default=sql_text("'upload'"),
    )
    image_config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    auto_publish: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sql_text("true")
    )
    status: Mapped[TopicStatus] = mapped_column(
        TopicStatusEnum,
        nullable=False,
        default=TopicStatus.ACTIVE,
        server_default=sql_text("'active'"),
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    @property
    def is_global(self) -> bool:
        return self.channel_id is None


class Version(Base):
    __tablename__ = "versions"
    __table_args__ = (UniqueConstraint("topic_id", "name", name="uq_versions_topic_name"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    topic_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("topics.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    target_count: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    status: Mapped[VersionStatus] = mapped_column(
        VersionStatusEnum,
        nullable=False,
        default=VersionStatus.READY,
        server_default=sql_text("'ready'"),
    )
    review_mode: Mapped[ReviewMode] = mapped_column(
        ReviewModeEnum,
        nullable=False,
        default=ReviewMode.AUTO,
        server_default=sql_text("'auto'"),
    )
    generation_config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    generated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    approved_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quarantined_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ImageAsset(Base):
    __tablename__ = "image_assets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("channels.id", ondelete="CASCADE"),
        nullable=True,
    )
    version_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("versions.id", ondelete="CASCADE"),
    )
    source_type: Mapped[ImageSourceType] = mapped_column(
        ImageSourceTypeEnum, nullable=False, default=ImageSourceType.UPLOAD
    )
    status: Mapped[ImageStatus] = mapped_column(
        ImageStatusEnum,
        nullable=False,
        default=ImageStatus.READY,
        server_default=sql_text("'ready'"),
    )
    source_url: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(Text)
    license: Mapped[str | None] = mapped_column(Text)
    license_url: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    storage_key: Mapped[str | None] = mapped_column(Text)
    thumbnail_key: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(Text)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    telegram_file_id: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class PostItem(Base):
    __tablename__ = "post_items"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    hashtags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    button: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    image_asset_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("image_assets.id", ondelete="SET NULL"),
    )
    status: Mapped[ItemStatus] = mapped_column(
        ItemStatusEnum,
        nullable=False,
        default=ItemStatus.APPROVED,
        server_default=sql_text("'approved'"),
    )
    risk_level: Mapped[RiskLevel] = mapped_column(
        RiskLevelEnum,
        nullable=False,
        default=RiskLevel.LOW,
        server_default=sql_text("'low'"),
    )
    risk_flags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    generation_job_id: Mapped[int | None] = mapped_column(BigInteger)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class PostItemImage(Base):
    __tablename__ = "post_item_images"

    post_item_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("post_items.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    image_asset_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("image_assets.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("channels.id", ondelete="CASCADE"),
        nullable=False,
    )
    topic_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("topics.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    frequency_type: Mapped[FrequencyType] = mapped_column(FrequencyTypeEnum, nullable=False)
    frequency_value: Mapped[int] = mapped_column(Integer, nullable=False)
    jitter_days: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    strict_mode: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sql_text("false")
    )
    strict_time: Mapped[time] = mapped_column(Time, nullable=False)
    time_window_start: Mapped[time] = mapped_column(Time, nullable=False)
    time_window_end: Mapped[time] = mapped_column(Time, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    catchup_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    min_gap_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=720)
    max_per_day: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[CampaignStatus] = mapped_column(
        CampaignStatusEnum,
        nullable=False,
        default=CampaignStatus.DRAFT,
        server_default=sql_text("'draft'"),
    )
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CampaignState(Base):
    __tablename__ = "campaign_states"

    campaign_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        primary_key=True,
    )
    cursor_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cycle_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    anchor_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    interval_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_key: Mapped[str | None] = mapped_column(String(32))
    sent_in_period: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Plan(Base):
    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        nullable=False,
    )
    planned_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_key: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[PlanStatus] = mapped_column(
        PlanStatusEnum,
        nullable=False,
        default=PlanStatus.PLANNED,
        server_default=sql_text("'planned'"),
    )
    post_item_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("post_items.id", ondelete="SET NULL")
    )
    claimed_by: Mapped[str | None] = mapped_column(String(128))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Delivery(Base):
    __tablename__ = "deliveries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("channels.id", ondelete="CASCADE"), nullable=False
    )
    campaign_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("plans.id", ondelete="CASCADE"), nullable=False
    )
    post_item_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("post_items.id", ondelete="SET NULL")
    )
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[DeliveryStatus] = mapped_column(DeliveryStatusEnum, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_description: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BotAdmin(Base):
    __tablename__ = "bot_admins"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tg_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    role: Mapped[AdminRole] = mapped_column(
        AdminRoleEnum,
        nullable=False,
        default=AdminRole.ADMIN,
        server_default=sql_text("'admin'"),
    )
    can_channels: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sql_text("false")
    )
    can_clones: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sql_text("false")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sql_text("true")
    )
    added_by_tg_user_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CloneBot(Base):
    __tablename__ = "clone_bots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    token_fingerprint: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    bot_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    bot_username: Mapped[str] = mapped_column(String(255), nullable=False)
    bot_name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[CloneStatus] = mapped_column(
        CloneStatusEnum,
        nullable=False,
        default=CloneStatus.STOPPED,
        server_default=sql_text("'stopped'"),
    )
    theme_keys: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    last_error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    conflict_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
