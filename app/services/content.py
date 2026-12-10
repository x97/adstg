from __future__ import annotations

import hashlib
import html
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ImageAsset, PostItem, PostItemImage, Topic, Version
from app.domain.enums import (
    ImageSourceType,
    ImageStatus,
    ItemStatus,
    RiskLevel,
    VersionStatus,
)
from app.domain.errors import NotFound, ValidationError
from app.services.image_storage import ImageStorage
from app.services.versions import VersionService

MAX_PHOTO_CAPTION = 1024
MAX_TEXT_MESSAGE = 4096


def clean_text(text: str) -> str:
    """Preserve paragraph breaks; only normalize line endings and trim ends."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def normalize_text(text: str) -> str:
    return " ".join(text.split()).strip()


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def merge_hashtags(*groups: Iterable[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for raw in group:
            tag = str(raw).strip()
            if not tag or tag in seen:
                continue
            seen.add(tag)
            merged.append(tag)
    return merged


def telegram_length(text: str) -> int:
    """Telegram counts UTF-16 code units, so emoji count as two."""
    return len(text.encode("utf-16-le")) // 2


def compose_html_text(text: str, hashtags: Iterable[str]) -> str:
    body = html.escape(text)
    tags = merge_hashtags(hashtags)
    if tags:
        body = f"{body}\n\n{' '.join(html.escape(tag) for tag in tags)}"
    return body


def validate_visible_length(caption: str, *, has_photo: bool) -> None:
    limit = MAX_PHOTO_CAPTION if has_photo else MAX_TEXT_MESSAGE
    if telegram_length(caption) > limit:
        label = "图片说明" if has_photo else "纯文本帖子"
        raise ValidationError(f"{label}超过 {limit} 个字符")


@dataclass(frozen=True, slots=True)
class ThemeOption:
    topic: Topic
    version: Version | None
    approved_count: int


class ContentService:
    def __init__(self, storage: ImageStorage, versions: VersionService) -> None:
        self.storage = storage
        self.versions = versions

    async def add_photo_post(
        self,
        session: AsyncSession,
        *,
        channel_id: int,
        version_id: int,
        caption: str,
        photo_bytes: bytes,
        telegram_file_id: str | None,
        width: int | None,
        height: int | None,
    ) -> PostItem:
        caption = clean_text(caption)
        if not caption:
            raise ValidationError("帖子文案不能为空")
        if len(caption) > MAX_PHOTO_CAPTION:
            raise ValidationError(f"帖子文案不能超过 {MAX_PHOTO_CAPTION} 个字符")
        validate_visible_length(compose_html_text(caption, []), has_photo=True)

        version = await session.get(Version, version_id)
        if version is None:
            raise NotFound("版本不存在")
        topic = await session.get(Topic, version.topic_id)
        if topic is None or topic.channel_id != channel_id:
            raise ValidationError("版本不属于该频道")

        content_hash = text_hash(caption)
        duplicate = await session.scalar(
            select(PostItem.id).where(
                PostItem.version_id == version_id,
                PostItem.content_hash == content_hash,
            )
        )
        if duplicate is not None:
            raise ValidationError("这个版本里已经有相同文案")

        saved = await self.storage.save(
            channel_id=channel_id,
            version_id=version_id,
            data=photo_bytes,
        )
        now = datetime.now(UTC)
        asset = ImageAsset(
            channel_id=channel_id,
            version_id=version_id,
            source_type=ImageSourceType.UPLOAD,
            status=ImageStatus.READY,
            source_url=None,
            author=None,
            license="admin_upload",
            fetched_at=now,
            storage_key=saved.storage_key,
            content_hash=saved.content_hash,
            width=width,
            height=height,
            size_bytes=saved.size_bytes,
            telegram_file_id=telegram_file_id,
        )
        session.add(asset)
        await session.flush()

        next_seq = (
            await session.scalar(
                select(func.max(PostItem.seq)).where(PostItem.version_id == version_id)
            )
            or 0
        ) + 1
        item = PostItem(
            version_id=version_id,
            seq=next_seq,
            text=caption,
            hashtags=[],
            button=None,
            image_asset_id=asset.id,
            status=ItemStatus.APPROVED,
            risk_level=RiskLevel.LOW,
            risk_flags=[],
            content_hash=content_hash,
            approved_at=now,
        )
        session.add(item)
        await session.flush()
        session.add(
            PostItemImage(
                post_item_id=item.id,
                image_asset_id=asset.id,
                position=1,
            )
        )
        await self.versions.increment_counts(
            session,
            version,
            generated=1,
            approved=1,
        )
        return item

    async def list_items(
        self,
        session: AsyncSession,
        version_id: int,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[PostItem]:
        stmt = (
            select(PostItem)
            .where(PostItem.version_id == version_id)
            .order_by(PostItem.seq)
            .limit(limit)
            .offset(offset)
        )
        return list((await session.scalars(stmt)).all())

    async def count_approved(self, session: AsyncSession, version_id: int) -> int:
        return int(
            await session.scalar(
                select(func.count(PostItem.id)).where(
                    PostItem.version_id == version_id,
                    PostItem.status == ItemStatus.APPROVED,
                )
            )
            or 0
        )

    async def find_postable_version(
        self,
        session: AsyncSession,
        topic_id: int,
    ) -> tuple[Version, int] | None:
        versions = list(
            (
                await session.scalars(
                    select(Version)
                    .where(
                        Version.topic_id == topic_id,
                        Version.status.in_((VersionStatus.READY, VersionStatus.ACTIVE)),
                    )
                    .order_by(Version.created_at.desc(), Version.id.desc())
                )
            ).all()
        )
        for version in versions:
            approved_count = await self.count_approved(session, version.id)
            if approved_count > 0:
                return version, approved_count
        return None

    async def list_theme_options(
        self,
        session: AsyncSession,
        topics: Sequence[Topic],
        *,
        only_with_content: bool = False,
    ) -> list[ThemeOption]:
        options: list[ThemeOption] = []
        for topic in topics:
            found = await self.find_postable_version(session, topic.id)
            if found is not None:
                version, approved_count = found
                options.append(ThemeOption(topic, version, approved_count))
                continue
            if only_with_content:
                continue
            versions = await self.versions.list_for_topic(session, topic.id)
            options.append(ThemeOption(topic, versions[0] if versions else None, 0))
        return options

    async def recount_version(self, session: AsyncSession, version: Version) -> None:
        version.generated_count = int(
            await session.scalar(
                select(func.count(PostItem.id)).where(PostItem.version_id == version.id)
            )
            or 0
        )
        version.approved_count = await self.count_approved(session, version.id)

    async def next_approved_item(
        self,
        session: AsyncSession,
        version_id: int,
        cursor_seq: int,
    ) -> PostItem | None:
        item = await session.scalar(
            select(PostItem)
            .where(
                PostItem.version_id == version_id,
                PostItem.status == ItemStatus.APPROVED,
                PostItem.seq > cursor_seq,
            )
            .order_by(PostItem.seq)
            .limit(1)
        )
        if item is not None:
            return item
        return await session.scalar(
            select(PostItem)
            .where(
                PostItem.version_id == version_id,
                PostItem.status == ItemStatus.APPROVED,
                PostItem.seq > 0,
            )
            .order_by(PostItem.seq)
            .limit(1)
        )

    async def disable_item(
        self,
        session: AsyncSession,
        item_id: int,
        reason: str = "manual_disable",
    ) -> None:
        item = await session.get(PostItem, item_id)
        if item is None:
            raise NotFound("内容不存在")
        if item.status == ItemStatus.APPROVED:
            version = await session.get(Version, item.version_id)
            if version is not None and version.approved_count > 0:
                version.approved_count -= 1
        item.status = ItemStatus.DISABLED
        item.disabled_reason = reason
