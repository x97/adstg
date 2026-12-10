"""Create the six default global themes and their V1 versions.

Usage:
    python scripts/seed_themes.py

Safe to run repeatedly.  It never deletes or overwrites content.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Topic, Version
from app.db.session import build_engine, build_session_factory
from app.domain.enums import ImageSourceType, ReviewMode, TopicStatus, VersionStatus
from app.domain.themes import DEFAULT_THEMES
from app.services.importer import IMPORT_ADVISORY_LOCK, require_global_theme_schema


async def seed(session_factory: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    created_topics = 0
    created_versions = 0
    async with session_factory() as session:
        await require_global_theme_schema(session)
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": IMPORT_ADVISORY_LOCK},
        )

        for seed_theme in DEFAULT_THEMES:
            topic = await session.scalar(
                select(Topic).where(
                    Topic.channel_id.is_(None),
                    func.lower(Topic.name) == seed_theme.name.lower(),
                )
            )
            if topic is None:
                topic = Topic(
                    channel_id=None,
                    name=seed_theme.name,
                    description=seed_theme.description,
                    language=seed_theme.language,
                    hashtags=list(seed_theme.hashtags),
                    banned_words=[],
                    image_source=ImageSourceType.AI,
                    image_config={},
                    auto_publish=True,
                    status=TopicStatus.ACTIVE,
                    created_by_user_id=None,
                )
                session.add(topic)
                await session.flush()
                created_topics += 1
            else:
                topic.description = seed_theme.description

            version = await session.scalar(
                select(Version).where(
                    Version.topic_id == topic.id,
                    Version.name == "V1",
                )
            )
            if version is None:
                # Do not create an empty V1 if the topic already has content
                # under another version (e.g. an imported V2).
                version_count = int(
                    await session.scalar(
                        select(func.count(Version.id)).where(Version.topic_id == topic.id)
                    )
                    or 0
                )
                if version_count == 0:
                    version = Version(
                        topic_id=topic.id,
                        name="V1",
                        target_count=100,
                        status=VersionStatus.READY,
                        review_mode=ReviewMode.AUTO,
                        generation_config={"source": "default_seed"},
                        created_by_user_id=None,
                    )
                    session.add(version)
                    await session.flush()
                    created_versions += 1

        await session.commit()
    return created_topics, created_versions


async def main() -> None:
    settings = Settings()
    engine = build_engine(settings.database_url)
    try:
        try:
            created_topics, created_versions = await seed(build_session_factory(engine))
        except RuntimeError as exc:
            print(f"❌ {exc}")
            raise SystemExit(2) from exc
        print(
            f"主题种子完成：新建主题 {created_topics} 个，"
            f"新建版本 {created_versions} 个。"
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
