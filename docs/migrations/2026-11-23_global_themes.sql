-- ============================================================================
-- 全局主题库迁移（2026-11-23）
--
-- 变更：
--   1. topics.channel_id 允许 NULL：NULL = 全局主题，所有频道共用。
--   2. image_assets.channel_id 允许 NULL：NULL = 全局主题库图片。
--   3. 增加全局主题名的部分唯一索引，保证种子/导入幂等。
--
-- 本迁移可重复执行。新库直接使用更新后的 docs/schema.sql 即可。
-- ============================================================================

BEGIN;

ALTER TABLE topics ALTER COLUMN channel_id DROP NOT NULL;
ALTER TABLE image_assets ALTER COLUMN channel_id DROP NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_topics_global_name_ci
    ON topics(lower(name))
    WHERE channel_id IS NULL;

COMMENT ON COLUMN topics.channel_id IS 'NULL 表示全局主题库，所有频道可用；非 NULL 为频道自有主题';
COMMENT ON COLUMN image_assets.channel_id IS 'NULL 表示全局主题库图片；非 NULL 为频道上传图片';

COMMIT;
