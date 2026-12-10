"""Pause legacy Bot campaigns before retiring the Bot runtime.

This script is intentionally explicit: it stops channels owned by the old
Bot scheduler and reports content that only has a Bot API ``file_id`` (which
Telethon cannot reuse).  The channel bridge pauses campaigns again when it
adopts a channel, but running this first gives a clean cutover.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.config import Settings
from app.db.session import build_engine


async def main() -> None:
    settings = Settings()
    engine = build_engine(settings.database_url)
    try:
        async with engine.begin() as connection:
            columns = await connection.scalar(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_schema = 'public' "
                    "AND table_name = 'channels' "
                    "AND column_name = 'posting_transport'"
                )
            )
            if columns is None:
                raise SystemExit(
                    "channels.posting_transport 不存在；请先运行 "
                    "python scripts/apply_migrations.py"
                )

            campaigns = await connection.execute(
                text(
                    "UPDATE campaigns SET status = 'paused', "
                    "blocked_reason = 'bot_runtime_retired', next_run_at = NULL "
                    "WHERE status = 'active' AND channel_id IN ("
                    "SELECT id FROM channels WHERE posting_transport = 'bot')"
                )
            )
            plans = await connection.execute(
                text(
                    "UPDATE plans SET status = 'skipped', "
                    "last_error = 'bot_runtime_retired' "
                    "WHERE status = 'planned' AND campaign_id IN ("
                    "SELECT c.id FROM campaigns c "
                    "JOIN channels ch ON ch.id = c.channel_id "
                    "WHERE ch.posting_transport = 'bot')"
                )
            )
            channels = await connection.execute(
                text(
                    "UPDATE channels SET status = 'paused' "
                    "WHERE posting_transport = 'bot' AND status = 'connected'"
                )
            )
            file_id_only = await connection.scalar(
                text(
                    "SELECT count(*) FROM image_assets "
                    "WHERE storage_key IS NULL"
                )
            )

        print(
            "旧 Bot 计划已暂停："
            f"campaigns={campaigns.rowcount or 0}, "
            f"plans={plans.rowcount or 0}, "
            f"channels={channels.rowcount or 0}"
        )
        if file_id_only:
            print(
                f"警告：{file_id_only} 张图片只有 Bot API file_id，没有本地文件；"
                "这些内容在网页端会被隔离，请重新导入图片。"
            )
        else:
            print("图片检查通过：没有仅 file_id 的图片。")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
