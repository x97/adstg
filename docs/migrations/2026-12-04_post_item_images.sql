-- ============================================================================
-- 多图帖子（相册）迁移（2026-12-04）
--
-- 变更：
--   1. 新增 post_item_images：按 position 记录一条帖子的图片顺序。
--   2. 单图帖子继续保留 post_items.image_asset_id 作为兼容字段；
--      历史单图帖子会回填为 position = 1。
--   3. 1 张图走 sendPhoto，2–10 张走 sendMediaGroup；相册不支持按钮。
--
-- 本迁移可重复执行。新库直接使用更新后的 docs/schema.sql 即可。
-- ============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS post_item_images (
    post_item_id        BIGINT NOT NULL REFERENCES post_items(id) ON DELETE CASCADE,
    image_asset_id      BIGINT NOT NULL REFERENCES image_assets(id) ON DELETE RESTRICT,
    position            SMALLINT NOT NULL,
    PRIMARY KEY (post_item_id, position),
    UNIQUE (post_item_id, image_asset_id),
    CHECK (position BETWEEN 1 AND 10)
);

CREATE INDEX IF NOT EXISTS idx_post_item_images_asset
    ON post_item_images(image_asset_id);

INSERT INTO post_item_images (post_item_id, image_asset_id, position)
SELECT id, image_asset_id, 1
FROM post_items
WHERE image_asset_id IS NOT NULL
ON CONFLICT DO NOTHING;

COMMENT ON TABLE post_item_images IS
    '帖子图片顺序；1 张走 sendPhoto，2–10 张走 sendMediaGroup 相册';
COMMENT ON COLUMN post_items.image_asset_id IS
    '兼容字段：单图帖为图片资产；多图帖为第一张图，完整列表见 post_item_images';

COMMIT;
