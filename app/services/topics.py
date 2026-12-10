from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Topic
from app.domain.enums import ImageSourceType, TopicStatus


class TopicService:
    async def create(
        self,
        session: AsyncSession,
        *,
        channel_id: int | None,
        created_by_user_id: int | None,
        name: str,
        description: str = "",
    ) -> Topic:
        topic = Topic(
            channel_id=channel_id,
            name=name.strip(),
            description=description.strip(),
            image_source=ImageSourceType.UPLOAD,
            image_config={},
            hashtags=[],
            banned_words=[],
            auto_publish=True,
            status=TopicStatus.ACTIVE,
            created_by_user_id=created_by_user_id,
        )
        session.add(topic)
        await session.flush()
        return topic

    async def get(self, session: AsyncSession, topic_id: int) -> Topic | None:
        return await session.get(Topic, topic_id)

    async def list_for_channel(
        self,
        session: AsyncSession,
        channel_id: int,
    ) -> list[Topic]:
        stmt = (
            select(Topic)
            .where(
                Topic.channel_id == channel_id,
                Topic.status != TopicStatus.ARCHIVED,
            )
            .order_by(Topic.created_at.desc())
        )
        return list((await session.scalars(stmt)).all())

    async def list_available(
        self,
        session: AsyncSession,
        channel_id: int,
    ) -> list[Topic]:
        """Global themes plus topics owned by this channel."""
        stmt = (
            select(Topic)
            .where(
                (Topic.channel_id.is_(None)) | (Topic.channel_id == channel_id),
                Topic.status == TopicStatus.ACTIVE,
            )
            .order_by(Topic.channel_id.is_(None).desc(), Topic.created_at.asc(), Topic.id.asc())
        )
        return list((await session.scalars(stmt)).all())

    @staticmethod
    def is_available(topic: Topic, channel_id: int) -> bool:
        return topic.channel_id is None or topic.channel_id == channel_id
