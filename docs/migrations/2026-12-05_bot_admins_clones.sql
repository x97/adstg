-- ============================================================================
-- 机器人管理员 + 克隆机器人（2026-12-05）
--
-- 变更：
--   1. bot_admins：机器人级管理员，独立于 Telegram 频道管理员。
--   2. clone_bots：用户克隆机器人，token 加密保存。
--   3. 新增 admin_role / clone_status 枚举。
--
-- 本迁移可重复执行。新库直接使用更新后的 docs/schema.sql 即可。
-- ============================================================================

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'admin_role') THEN
        CREATE TYPE admin_role AS ENUM ('super_admin', 'admin');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'clone_status') THEN
        CREATE TYPE clone_status AS ENUM ('running', 'stopped', 'conflict', 'invalid');
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS bot_admins (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tg_user_id          BIGINT NOT NULL UNIQUE,
    role                admin_role NOT NULL DEFAULT 'admin',
    can_channels        BOOLEAN NOT NULL DEFAULT false,
    can_clones          BOOLEAN NOT NULL DEFAULT false,
    is_active           BOOLEAN NOT NULL DEFAULT true,
    added_by_tg_user_id BIGINT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS clone_bots (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_user_id       BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_ciphertext    TEXT NOT NULL,
    token_fingerprint   TEXT NOT NULL UNIQUE,
    bot_id              BIGINT NOT NULL,
    bot_username        TEXT NOT NULL,
    bot_name            TEXT NOT NULL,
    status              clone_status NOT NULL DEFAULT 'stopped',
    theme_keys          JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_error          TEXT,
    started_at          TIMESTAMPTZ,
    stopped_at          TIMESTAMPTZ,
    conflict_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_clone_bots_owner ON clone_bots(owner_user_id);
CREATE INDEX IF NOT EXISTS idx_clone_bots_status ON clone_bots(status);

COMMENT ON TABLE bot_admins IS '机器人级管理员；与 Telegram 频道管理员是两套权限';
COMMENT ON COLUMN bot_admins.can_channels IS '可使用频道管理功能；仍需同时是 Telegram 频道管理员';
COMMENT ON COLUMN bot_admins.can_clones IS '可创建和管理克隆机器人';
COMMENT ON COLUMN bot_admins.is_active IS 'false 表示已停用，保留记录';
COMMENT ON TABLE clone_bots IS '用户克隆机器人；token 加密保存，运行时只读预设文案';
COMMENT ON COLUMN clone_bots.theme_keys IS '克隆提供的主题 key 数组，例如 ["tea","chess"]';

DROP TRIGGER IF EXISTS trg_bot_admins_updated_at ON bot_admins;
CREATE TRIGGER trg_bot_admins_updated_at
BEFORE UPDATE ON bot_admins
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

DROP TRIGGER IF EXISTS trg_clone_bots_updated_at ON clone_bots;
CREATE TRIGGER trg_clone_bots_updated_at
BEFORE UPDATE ON clone_bots
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

COMMIT;
