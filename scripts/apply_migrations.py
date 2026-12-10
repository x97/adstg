"""Apply the idempotent schema changes needed by the global theme library.

Usage:
    python scripts/apply_migrations.py

The project does not use Alembic yet.  New databases already get the updated
schema from ``docs/schema.sql``; this script is for existing databases.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.config import Settings
from app.db.session import build_engine

DDL: tuple[str, ...] = (
    (
        "ALTER TABLE channels ADD COLUMN IF NOT EXISTS "
        "posting_transport VARCHAR(16) NOT NULL DEFAULT 'bot'"
    ),
    "ALTER TABLE topics ALTER COLUMN channel_id DROP NOT NULL",
    "ALTER TABLE image_assets ALTER COLUMN channel_id DROP NOT NULL",
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_topics_global_name_ci "
        "ON topics(lower(name)) WHERE channel_id IS NULL"
    ),
    (
        "COMMENT ON COLUMN topics.channel_id IS "
        "'NULL 表示全局主题库，所有频道可用；非 NULL 为频道自有主题'"
    ),
    (
        "COMMENT ON COLUMN image_assets.channel_id IS "
        "'NULL 表示全局主题库图片；非 NULL 为频道上传图片'"
    ),
    (
        "CREATE TABLE IF NOT EXISTS post_item_images ("
        "post_item_id BIGINT NOT NULL REFERENCES post_items(id) ON DELETE CASCADE,"
        "image_asset_id BIGINT NOT NULL REFERENCES image_assets(id) ON DELETE RESTRICT,"
        "position SMALLINT NOT NULL,"
        "PRIMARY KEY (post_item_id, position),"
        "UNIQUE (post_item_id, image_asset_id),"
        "CHECK (position BETWEEN 1 AND 10))"
    ),
    (
        "CREATE INDEX IF NOT EXISTS idx_post_item_images_asset "
        "ON post_item_images(image_asset_id)"
    ),
    (
        "INSERT INTO post_item_images (post_item_id, image_asset_id, position) "
        "SELECT id, image_asset_id, 1 FROM post_items "
        "WHERE image_asset_id IS NOT NULL ON CONFLICT DO NOTHING"
    ),
    (
        "COMMENT ON TABLE post_item_images IS "
        "'帖子图片顺序；1 张走 sendPhoto，2–10 张走 sendMediaGroup 相册'"
    ),
    (
        "COMMENT ON COLUMN post_items.image_asset_id IS "
        "'兼容字段：单图帖为图片资产；多图帖为第一张图，完整列表见 post_item_images'"
    ),
    (
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'admin_role') THEN "
        "CREATE TYPE admin_role AS ENUM ('super_admin', 'admin'); "
        "END IF; "
        "IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'clone_status') THEN "
        "CREATE TYPE clone_status AS ENUM ('running', 'stopped', 'conflict', 'invalid'); "
        "END IF; END $$"
    ),
    (
        "CREATE TABLE IF NOT EXISTS bot_admins ("
        "id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
        "tg_user_id BIGINT NOT NULL UNIQUE,"
        "role admin_role NOT NULL DEFAULT 'admin',"
        "can_channels BOOLEAN NOT NULL DEFAULT false,"
        "can_clones BOOLEAN NOT NULL DEFAULT false,"
        "is_active BOOLEAN NOT NULL DEFAULT true,"
        "added_by_tg_user_id BIGINT,"
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    ),
    (
        "CREATE TABLE IF NOT EXISTS clone_bots ("
        "id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
        "owner_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,"
        "token_ciphertext TEXT NOT NULL,"
        "token_fingerprint TEXT NOT NULL UNIQUE,"
        "bot_id BIGINT NOT NULL,"
        "bot_username TEXT NOT NULL,"
        "bot_name TEXT NOT NULL,"
        "status clone_status NOT NULL DEFAULT 'stopped',"
        "theme_keys JSONB NOT NULL DEFAULT '[]'::jsonb,"
        "last_error TEXT,"
        "started_at TIMESTAMPTZ,"
        "stopped_at TIMESTAMPTZ,"
        "conflict_at TIMESTAMPTZ,"
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    ),
    "CREATE INDEX IF NOT EXISTS idx_clone_bots_owner ON clone_bots(owner_user_id)",
    "CREATE INDEX IF NOT EXISTS idx_clone_bots_status ON clone_bots(status)",
    (
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_bot_admins_updated_at') "
        "THEN CREATE TRIGGER trg_bot_admins_updated_at BEFORE UPDATE ON bot_admins "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at(); END IF; "
        "IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_clone_bots_updated_at') "
        "THEN CREATE TRIGGER trg_clone_bots_updated_at BEFORE UPDATE ON clone_bots "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at(); END IF; END $$"
    ),
)


async def main() -> None:
    settings = Settings()
    engine = build_engine(settings.database_url)
    try:
        async with engine.begin() as connection:
            tables_present = await connection.scalar(text("SELECT to_regclass('public.topics')"))
            if tables_present is None:
                raise SystemExit(
                    "数据库表不存在；请先用 docs/schema.sql 初始化数据库，或启动一次应用。"
                )
            for statement in DDL:
                await connection.execute(text(statement))
        print(
            "迁移完成：全局主题/图片 channel_id 已允许 NULL，"
            "post_item_images（多图相册）、bot_admins、clone_bots、"
            "channels.posting_transport 已就绪。"
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
