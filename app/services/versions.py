from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Version
from app.domain.enums import ReviewMode, VersionStatus


class VersionService:
    async def create(
        self,
        session: AsyncSession,
        *,
        topic_id: int,
        created_by_user_id: int | None,
        name: str | None = None,
        target_count: int = 100,
    ) -> Version:
        existing_count = await session.scalar(
            select(func.count(Version.id)).where(Version.topic_id == topic_id)
        )
        version_name = name or f"V{int(existing_count or 0) + 1}"
        version = Version(
            topic_id=topic_id,
            name=version_name,
            target_count=target_count,
            status=VersionStatus.READY,
            review_mode=ReviewMode.AUTO,
            generation_config={},
            created_by_user_id=created_by_user_id,
        )
        session.add(version)
        await session.flush()
        return version

    async def get(self, session: AsyncSession, version_id: int) -> Version | None:
        return await session.get(Version, version_id)

    async def list_for_topic(
        self,
        session: AsyncSession,
        topic_id: int,
    ) -> list[Version]:
        stmt = (
            select(Version)
            .where(Version.topic_id == topic_id, Version.status != VersionStatus.ARCHIVED)
            .order_by(Version.created_at.desc())
        )
        return list((await session.scalars(stmt)).all())

    async def increment_counts(
        self,
        session: AsyncSession,
        version: Version,
        *,
        generated: int = 0,
        approved: int = 0,
        quarantined: int = 0,
    ) -> None:
        version.generated_count += generated
        version.approved_count += approved
        version.quarantined_count += quarantined
