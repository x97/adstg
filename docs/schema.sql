-- ============================================================================
-- Telegram 频道自动发帖机器人
-- PostgreSQL 16 initial schema
-- Based on: docs/PRD.md v0.2 + docs/TECH_DESIGN.md v0.1
--
-- 说明：
--   1. 本文件是初始 schema 基线；已有数据库的增量变更见 docs/migrations/，
--      由 scripts/apply_migrations.py 执行（项目暂未引入 Alembic）。
--   2. 所有时间字段使用 TIMESTAMPTZ，业务时区在应用层用 IANA 时区转换。
--   3. 所有 ID 使用 BIGINT IDENTITY；Telegram ID 单独用 BIGINT 存储。
--   4. 不在本文件做 DROP；重置开发库请使用独立脚本。
-- ============================================================================

-- ---------------------------------------------------------------------------
-- Enums
-- ---------------------------------------------------------------------------

CREATE TYPE channel_status AS ENUM (
    'connected',
    'permission_missing',
    'paused',
    'removed',
    'blocked',
    'unknown'
);

CREATE TYPE topic_status AS ENUM (
    'draft',
    'active',
    'archived'
);

CREATE TYPE version_status AS ENUM (
    'draft',
    'generating',
    'review',
    'ready',
    'active',
    'archived'
);

CREATE TYPE review_mode AS ENUM (
    'auto',
    'manual'
);

CREATE TYPE item_status AS ENUM (
    'draft',
    'queued',
    'generating',
    'pending_review',
    'approved',
    'disabled',
    'quarantined',
    'failed',
    'archived'
);

CREATE TYPE image_source_type AS ENUM (
    'ai',
    'stock',
    'template',
    'upload'
);

CREATE TYPE image_status AS ENUM (
    'pending',
    'fetching',
    'ready',
    'failed',
    'quarantined'
);

CREATE TYPE frequency_type AS ENUM (
    'interval_days',
    'weekly',
    'monthly'
);

CREATE TYPE campaign_status AS ENUM (
    'draft',
    'active',
    'paused',
    'blocked',
    'archived'
);

CREATE TYPE plan_status AS ENUM (
    'planned',
    'sending',
    'sent',
    'failed',
    'missed',
    'unknown',
    'skipped'
);

CREATE TYPE generation_status AS ENUM (
    'queued',
    'running',
    'succeeded',
    'partial',
    'failed',
    'cancelled'
);

CREATE TYPE quota_scope AS ENUM (
    'user',
    'channel',
    'global'
);

CREATE TYPE block_scope AS ENUM (
    'user',
    'channel'
);

CREATE TYPE notification_status AS ENUM (
    'pending',
    'sent',
    'failed'
);

CREATE TYPE risk_level AS ENUM (
    'low',
    'medium',
    'high',
    'blocked'
);

CREATE TYPE moderation_action AS ENUM (
    'allow',
    'quarantine',
    'reject'
);

CREATE TYPE admin_role AS ENUM (
    'super_admin',
    'admin'
);

CREATE TYPE clone_status AS ENUM (
    'running',
    'stopped',
    'conflict',
    'invalid'
);

CREATE TYPE delivery_status AS ENUM (
    'sent',
    'failed'
);

-- ---------------------------------------------------------------------------
-- Shared trigger function
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ---------------------------------------------------------------------------
-- Users
-- ---------------------------------------------------------------------------

CREATE TABLE users (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tg_user_id      BIGINT NOT NULL UNIQUE,
    username        TEXT,
    first_name      TEXT,
    language_code   TEXT,
    dm_open         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_users_last_seen ON users(last_seen_at);

COMMENT ON TABLE users IS '私聊过机器人的 Telegram 用户';
COMMENT ON COLUMN users.dm_open IS '机器人当前是否能私聊该用户；被屏蔽后置 false';

-- ---------------------------------------------------------------------------
-- Channels
-- ---------------------------------------------------------------------------

CREATE TABLE channels (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tg_chat_id          BIGINT NOT NULL UNIQUE,
    title               TEXT NOT NULL,
    username            TEXT,
    status              channel_status NOT NULL DEFAULT 'permission_missing',
    bot_is_admin        BOOLEAN NOT NULL DEFAULT FALSE,
    can_post            BOOLEAN NOT NULL DEFAULT FALSE,
    posting_transport   VARCHAR(16) NOT NULL DEFAULT 'bot',
    timezone            TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    added_by_user_id    BIGINT REFERENCES users(id) ON DELETE SET NULL,
    added_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    removed_at          TIMESTAMPTZ,
    last_verified_at    TIMESTAMPTZ,
    terms_accepted_at   TIMESTAMPTZ,
    terms_version       TEXT,
    blocked_reason      TEXT,
    purge_after         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_channels_status ON channels(status);
CREATE INDEX idx_channels_added_by ON channels(added_by_user_id, added_at);
CREATE INDEX idx_channels_purge_after ON channels(purge_after) WHERE purge_after IS NOT NULL;

COMMENT ON TABLE channels IS '机器人或频道工具接入的 Telegram 广播频道';
COMMENT ON COLUMN channels.status IS 'connected 才允许投放；permission_missing/removed/blocked 均不可投放';
COMMENT ON COLUMN channels.posting_transport IS 'bot 或 telethon；调度器只认领自己 transport 的频道';
COMMENT ON COLUMN channels.terms_version IS '频道最近一次接受的条款版本；还需结合 terms_acceptances 校验操作者';

-- ---------------------------------------------------------------------------
-- Channel admin cache (display-only; writes always re-check live)
-- ---------------------------------------------------------------------------

CREATE TABLE channel_admins_cache (
    channel_id      BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    tg_user_id      BIGINT NOT NULL,
    is_anonymous    BOOLEAN NOT NULL DEFAULT FALSE,
    checked_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (channel_id, tg_user_id)
);

COMMENT ON TABLE channel_admins_cache IS '仅用于列表展示；任何写操作必须实时调用 Telegram 校验';

-- ---------------------------------------------------------------------------
-- Onboarding deep-link tokens
-- ---------------------------------------------------------------------------

CREATE TABLE onboarding_tokens (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    token_hash          TEXT NOT NULL UNIQUE,
    channel_id          BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    created_by_user_id  BIGINT REFERENCES users(id) ON DELETE SET NULL,
    expires_at          TIMESTAMPTZ NOT NULL,
    used_at             TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_onboarding_tokens_expiry ON onboarding_tokens(expires_at);

COMMENT ON TABLE onboarding_tokens IS '深链 token 只存 SHA-256 哈希，原文只在 t.me 链接中出现';

-- ---------------------------------------------------------------------------
-- Terms acceptance
-- ---------------------------------------------------------------------------

CREATE TABLE terms_acceptances (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    channel_id      BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    terms_version   TEXT NOT NULL,
    accepted_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, channel_id, terms_version)
);

CREATE INDEX idx_terms_acceptances_channel ON terms_acceptances(channel_id, terms_version);

-- ---------------------------------------------------------------------------
-- Topics
-- ---------------------------------------------------------------------------

CREATE TABLE topics (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- NULL = global theme shared by all channels; non-NULL = channel-owned topic
    channel_id          BIGINT REFERENCES channels(id) ON DELETE CASCADE,
    name                TEXT NOT NULL,
    description         TEXT NOT NULL,
    language            TEXT NOT NULL DEFAULT 'zh-CN',
    tone                TEXT,
    audience            TEXT,
    length_min          INT NOT NULL DEFAULT 80,
    length_max          INT NOT NULL DEFAULT 400,
    cta_text            TEXT,
    cta_url             TEXT,
    hashtags            JSONB NOT NULL DEFAULT '[]'::jsonb,
    banned_words        JSONB NOT NULL DEFAULT '[]'::jsonb,
    image_style         TEXT,
    image_source        image_source_type NOT NULL DEFAULT 'ai',
    image_config        JSONB NOT NULL DEFAULT '{}'::jsonb,
    auto_publish        BOOLEAN NOT NULL DEFAULT TRUE,
    status              topic_status NOT NULL DEFAULT 'draft',
    created_by_user_id  BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (length_min >= 0),
    CHECK (length_max >= length_min),
    CHECK (length_max <= 900)
);

CREATE INDEX idx_topics_channel_status ON topics(channel_id, status);
CREATE UNIQUE INDEX uq_topics_global_name_ci
    ON topics(lower(name))
    WHERE channel_id IS NULL;

COMMENT ON COLUMN topics.channel_id IS 'NULL 表示全局主题库，所有频道可用；非 NULL 为频道自有主题';
COMMENT ON COLUMN topics.image_config IS '图片供应商配置：模型、风格、fallback_order、模板 ID、图库参数等';
COMMENT ON COLUMN topics.auto_publish IS 'true 时配合 version.review_mode=auto 自动发布';

-- ---------------------------------------------------------------------------
-- Versions
-- ---------------------------------------------------------------------------

CREATE TABLE versions (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    topic_id            BIGINT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    name                TEXT NOT NULL,
    target_count        INT NOT NULL DEFAULT 100,
    status              version_status NOT NULL DEFAULT 'draft',
    review_mode         review_mode NOT NULL DEFAULT 'auto',
    generation_config   JSONB NOT NULL DEFAULT '{}'::jsonb,
    generated_count     INT NOT NULL DEFAULT 0,
    approved_count      INT NOT NULL DEFAULT 0,
    quarantined_count   INT NOT NULL DEFAULT 0,
    created_by_user_id  BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (topic_id, name),
    CHECK (target_count BETWEEN 10 AND 500),
    CHECK (generated_count >= 0),
    CHECK (approved_count >= 0),
    CHECK (quarantined_count >= 0)
);

CREATE INDEX idx_versions_topic_status ON versions(topic_id, status);

COMMENT ON COLUMN versions.generation_config IS '本次生成快照：模型、提示词版本、批次大小、温度等';
COMMENT ON COLUMN versions.review_mode IS 'auto 自动发布，manual 需人工审核';

-- ---------------------------------------------------------------------------
-- Generation jobs (one-time text generation)
-- ---------------------------------------------------------------------------

CREATE TABLE generation_jobs (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id          BIGINT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    requested_count     INT NOT NULL,
    completed_count     INT NOT NULL DEFAULT 0,
    failed_count        INT NOT NULL DEFAULT 0,
    status              generation_status NOT NULL DEFAULT 'queued',
    provider            TEXT NOT NULL DEFAULT 'deepseek',
    model               TEXT NOT NULL,
    prompt_version      TEXT NOT NULL,
    input_tokens        BIGINT NOT NULL DEFAULT 0,
    output_tokens       BIGINT NOT NULL DEFAULT 0,
    image_count         INT NOT NULL DEFAULT 0,
    cost_usd            NUMERIC(12, 6) NOT NULL DEFAULT 0,
    error               TEXT,
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (requested_count > 0),
    CHECK (completed_count >= 0),
    CHECK (failed_count >= 0),
    CHECK (input_tokens >= 0),
    CHECK (output_tokens >= 0),
    CHECK (image_count >= 0),
    CHECK (cost_usd >= 0)
);

CREATE INDEX idx_generation_jobs_status ON generation_jobs(status);
CREATE INDEX idx_generation_jobs_version ON generation_jobs(version_id);

-- ---------------------------------------------------------------------------
-- Image assets (local/object storage + license metadata)
-- ---------------------------------------------------------------------------

CREATE TABLE image_assets (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- NULL = image belongs to the global theme library
    channel_id          BIGINT REFERENCES channels(id) ON DELETE CASCADE,
    version_id          BIGINT REFERENCES versions(id) ON DELETE CASCADE,
    source_type         image_source_type NOT NULL,
    status              image_status NOT NULL DEFAULT 'pending',
    source_url          TEXT,
    author              TEXT,
    license             TEXT,
    license_url         TEXT,
    fetched_at          TIMESTAMPTZ,
    storage_key         TEXT,
    thumbnail_key       TEXT,
    content_hash        TEXT,
    width               INT,
    height              INT,
    size_bytes          BIGINT,
    telegram_file_id    TEXT,
    error               TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (width IS NULL OR width > 0),
    CHECK (height IS NULL OR height > 0),
    CHECK (size_bytes IS NULL OR size_bytes > 0)
);

CREATE INDEX idx_image_assets_status ON image_assets(status);
CREATE INDEX idx_image_assets_version ON image_assets(version_id);
CREATE INDEX idx_image_assets_hash ON image_assets(content_hash);
CREATE UNIQUE INDEX uq_image_assets_storage_key
    ON image_assets(storage_key)
    WHERE storage_key IS NOT NULL;

COMMENT ON TABLE image_assets IS '图片文件、Telegram file_id、来源与许可证元数据';
COMMENT ON COLUMN image_assets.channel_id IS 'NULL 表示全局主题库图片；非 NULL 为频道上传图片';
COMMENT ON COLUMN image_assets.license IS '图库许可证名称/标识；不明时为 NULL，内容应被隔离';

-- ---------------------------------------------------------------------------
-- Post items
-- ---------------------------------------------------------------------------

CREATE TABLE post_items (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id          BIGINT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    seq                 INT NOT NULL,
    text                TEXT NOT NULL,
    hashtags            JSONB NOT NULL DEFAULT '[]'::jsonb,
    button              JSONB,
    image_asset_id      BIGINT REFERENCES image_assets(id) ON DELETE SET NULL,
    status              item_status NOT NULL DEFAULT 'draft',
    risk_level          risk_level NOT NULL DEFAULT 'low',
    risk_flags          JSONB NOT NULL DEFAULT '[]'::jsonb,
    content_hash        TEXT NOT NULL,
    generation_job_id   BIGINT REFERENCES generation_jobs(id) ON DELETE SET NULL,
    approved_at         TIMESTAMPTZ,
    disabled_reason     TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (version_id, seq),
    UNIQUE (version_id, content_hash),
    CHECK (seq > 0),
    CHECK (char_length(text) > 0),
    CHECK (char_length(text) <= 1024)
);

CREATE INDEX idx_post_items_version_status_seq ON post_items(version_id, status, seq);
CREATE INDEX idx_post_items_generation_job ON post_items(generation_job_id);

COMMENT ON COLUMN post_items.button IS '可选 CTA：{"label":"...","url":"https://..."}；相册不支持按钮';
COMMENT ON COLUMN post_items.content_hash IS '归一化文本哈希，用于同版本完全去重';
COMMENT ON COLUMN post_items.image_asset_id IS '兼容字段：单图帖为图片资产；多图帖为第一张图，完整列表见 post_item_images';

-- ---------------------------------------------------------------------------
-- Post item images (1 photo = sendPhoto, 2-10 photos = sendMediaGroup album)
-- ---------------------------------------------------------------------------

CREATE TABLE post_item_images (
    post_item_id        BIGINT NOT NULL REFERENCES post_items(id) ON DELETE CASCADE,
    image_asset_id      BIGINT NOT NULL REFERENCES image_assets(id) ON DELETE RESTRICT,
    position            SMALLINT NOT NULL,
    PRIMARY KEY (post_item_id, position),
    UNIQUE (post_item_id, image_asset_id),
    CHECK (position BETWEEN 1 AND 10)
);

CREATE INDEX idx_post_item_images_asset ON post_item_images(image_asset_id);

COMMENT ON TABLE post_item_images IS '帖子图片顺序；1 张走 sendPhoto，2–10 张走 sendMediaGroup 相册';

-- ---------------------------------------------------------------------------
-- Campaigns (fixed version per channel)
-- ---------------------------------------------------------------------------

CREATE TABLE campaigns (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    channel_id          BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    topic_id            BIGINT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    version_id          BIGINT NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    frequency_type      frequency_type NOT NULL,
    frequency_value     INT NOT NULL,
    jitter_days         INT NOT NULL DEFAULT 1,
    strict_mode         BOOLEAN NOT NULL DEFAULT FALSE,
    strict_time         TIME NOT NULL DEFAULT '10:00',
    time_window_start   TIME NOT NULL DEFAULT '09:00',
    time_window_end     TIME NOT NULL DEFAULT '21:00',
    timezone            TEXT NOT NULL,
    catchup_hours       INT NOT NULL DEFAULT 2,
    min_gap_minutes     INT NOT NULL DEFAULT 720,
    max_per_day         INT NOT NULL DEFAULT 1,
    status              campaign_status NOT NULL DEFAULT 'draft',
    next_run_at         TIMESTAMPTZ,
    blocked_reason      TEXT,
    created_by_user_id  BIGINT REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (frequency_value >= 1),
    CHECK (
        (frequency_type = 'weekly' AND frequency_value BETWEEN 1 AND 7)
        OR (frequency_type = 'monthly' AND frequency_value BETWEEN 1 AND 28)
        OR (frequency_type = 'interval_days' AND frequency_value BETWEEN 1 AND 365)
    ),
    CHECK (jitter_days BETWEEN 0 AND 3),
    CHECK (catchup_hours BETWEEN 0 AND 24),
    CHECK (min_gap_minutes >= 0),
    CHECK (max_per_day BETWEEN 1 AND 5),
    CHECK (time_window_end > time_window_start)
);

CREATE UNIQUE INDEX uq_campaigns_active_channel
    ON campaigns(channel_id)
    WHERE status = 'active';

CREATE INDEX idx_campaigns_status_next_run ON campaigns(status, next_run_at);
CREATE INDEX idx_campaigns_channel ON campaigns(channel_id);

COMMENT ON COLUMN campaigns.version_id IS 'MVP 固定版本；不自动轮换';
COMMENT ON COLUMN campaigns.strict_mode IS 'true 时不抖动且使用 strict_time';

-- ---------------------------------------------------------------------------
-- Campaign cursor / interval anchor
-- ---------------------------------------------------------------------------

CREATE TABLE campaign_states (
    campaign_id     BIGINT PRIMARY KEY REFERENCES campaigns(id) ON DELETE CASCADE,
    cursor_seq      INT NOT NULL DEFAULT 0,
    cycle_no        INT NOT NULL DEFAULT 0,
    anchor_at       TIMESTAMPTZ NOT NULL,
    interval_index  INT NOT NULL DEFAULT 0,
    last_sent_at    TIMESTAMPTZ,
    period_key      TEXT,
    sent_in_period  INT NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (cursor_seq >= 0),
    CHECK (cycle_no >= 0),
    CHECK (interval_index >= 0),
    CHECK (sent_in_period >= 0)
);

COMMENT ON COLUMN campaign_states.cursor_seq IS '最后成功发送的 seq；0 表示尚未发送，下一条从 1 开始';
COMMENT ON COLUMN campaign_states.anchor_at IS 'interval_days 模式的锚点，避免抖动造成累积漂移';

-- ---------------------------------------------------------------------------
-- Plans
-- ---------------------------------------------------------------------------

CREATE TABLE plans (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    campaign_id         BIGINT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    planned_at_utc      TIMESTAMPTZ NOT NULL,
    next_attempt_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    period_key          TEXT NOT NULL,
    status              plan_status NOT NULL DEFAULT 'planned',
    post_item_id        BIGINT REFERENCES post_items(id) ON DELETE SET NULL,
    claimed_by          TEXT,
    claimed_at          TIMESTAMPTZ,
    sent_at             TIMESTAMPTZ,
    attempts            INT NOT NULL DEFAULT 0,
    last_error          TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (campaign_id, planned_at_utc),
    CHECK (attempts >= 0)
);

CREATE INDEX idx_plans_due ON plans(status, next_attempt_at);
CREATE INDEX idx_plans_planned_at ON plans(status, planned_at_utc);
CREATE INDEX idx_plans_campaign ON plans(campaign_id, planned_at_utc);

COMMENT ON COLUMN plans.next_attempt_at IS '重试时间；planned_at_utc 保持原始计划时间，用于补发窗口判断';
COMMENT ON COLUMN plans.post_item_id IS '发送时选定；重试沿用同一内容，成功后推进游标';

-- ---------------------------------------------------------------------------
-- Deliveries
-- ---------------------------------------------------------------------------

CREATE TABLE deliveries (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    channel_id          BIGINT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    campaign_id         BIGINT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    plan_id             BIGINT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    post_item_id        BIGINT REFERENCES post_items(id) ON DELETE SET NULL,
    message_id          BIGINT,
    status              delivery_status NOT NULL,
    error_code          TEXT,
    error_description   TEXT,
    latency_ms          INT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (latency_ms IS NULL OR latency_ms >= 0)
);

CREATE INDEX idx_deliveries_plan ON deliveries(plan_id);
CREATE INDEX idx_deliveries_channel_time ON deliveries(channel_id, created_at DESC);

COMMENT ON TABLE deliveries IS '每次发送尝试的回执；同一计划可能有多条重试记录';

-- ---------------------------------------------------------------------------
-- Bot administrators
-- ---------------------------------------------------------------------------

CREATE TABLE bot_admins (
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

COMMENT ON TABLE bot_admins IS '机器人级管理员；与 Telegram 频道管理员是两套权限';
COMMENT ON COLUMN bot_admins.can_channels IS '可使用频道管理功能；仍需同时是 Telegram 频道管理员';
COMMENT ON COLUMN bot_admins.can_clones IS '可创建和管理克隆机器人';
COMMENT ON COLUMN bot_admins.is_active IS 'false 表示已停用，保留记录';

-- ---------------------------------------------------------------------------
-- Clone bots
-- ---------------------------------------------------------------------------

CREATE TABLE clone_bots (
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

CREATE INDEX idx_clone_bots_owner ON clone_bots(owner_user_id);
CREATE INDEX idx_clone_bots_status ON clone_bots(status);

COMMENT ON TABLE clone_bots IS '用户克隆机器人；token 加密保存，运行时只读预设文案';
COMMENT ON COLUMN clone_bots.theme_keys IS '克隆提供的主题 key 数组，例如 ["tea","chess"]';

-- ---------------------------------------------------------------------------
-- Quota usage / limits
-- ---------------------------------------------------------------------------

CREATE TABLE quota_usage (
    scope_type          quota_scope NOT NULL,
    scope_id            TEXT NOT NULL,
    period_kind         TEXT NOT NULL,
    period_key          TEXT NOT NULL,
    generation_count    INT NOT NULL DEFAULT 0,
    image_count         INT NOT NULL DEFAULT 0,
    cost_usd            NUMERIC(12, 6) NOT NULL DEFAULT 0,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scope_type, scope_id, period_kind, period_key),
    CHECK (period_kind IN ('day', 'month')),
    CHECK (generation_count >= 0),
    CHECK (image_count >= 0),
    CHECK (cost_usd >= 0)
);

COMMENT ON TABLE quota_usage IS '按 user/channel/global + 日/月原子累计；scope_id 全局用 global';

CREATE TABLE quota_limits (
    scope_type          quota_scope NOT NULL,
    scope_id            TEXT NOT NULL,
    period_kind         TEXT NOT NULL,
    generation_limit    INT,
    image_limit         INT,
    cost_limit_usd      NUMERIC(12, 6),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scope_type, scope_id, period_kind),
    CHECK (period_kind IN ('day', 'month')),
    CHECK (generation_limit IS NULL OR generation_limit >= 0),
    CHECK (image_limit IS NULL OR image_limit >= 0),
    CHECK (cost_limit_usd IS NULL OR cost_limit_usd >= 0)
);

COMMENT ON TABLE quota_limits IS '可选覆盖；为 NULL 时使用 app_settings.quota_defaults';

-- ---------------------------------------------------------------------------
-- Blocklist
-- ---------------------------------------------------------------------------

CREATE TABLE blocklist (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope_type      block_scope NOT NULL,
    scope_id        TEXT NOT NULL,
    reason          TEXT NOT NULL,
    created_by      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ,
    UNIQUE (scope_type, scope_id)
);

CREATE INDEX idx_blocklist_expiry ON blocklist(expires_at) WHERE expires_at IS NOT NULL;

COMMENT ON TABLE blocklist IS '频道/用户封禁；命中时生成和发送都必须拒绝';

-- ---------------------------------------------------------------------------
-- Audit logs
-- ---------------------------------------------------------------------------

CREATE TABLE audit_logs (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_user_id   BIGINT REFERENCES users(id) ON DELETE SET NULL,
    channel_id      BIGINT REFERENCES channels(id) ON DELETE SET NULL,
    action          TEXT NOT NULL,
    target_type     TEXT,
    target_id       TEXT,
    before_json     JSONB,
    after_json      JSONB,
    request_id      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_audit_channel_time ON audit_logs(channel_id, created_at DESC);
CREATE INDEX idx_audit_actor_time ON audit_logs(actor_user_id, created_at DESC);
CREATE INDEX idx_audit_action_time ON audit_logs(action, created_at DESC);

-- ---------------------------------------------------------------------------
-- Notifications
-- ---------------------------------------------------------------------------

CREATE TABLE notifications (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    channel_id      BIGINT REFERENCES channels(id) ON DELETE CASCADE,
    type            TEXT NOT NULL,
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          notification_status NOT NULL DEFAULT 'pending',
    attempts        INT NOT NULL DEFAULT 0,
    last_error      TEXT,
    sent_at         TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (attempts >= 0)
);

CREATE INDEX idx_notifications_pending ON notifications(status, created_at);
CREATE INDEX idx_notifications_user ON notifications(user_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- Webhook update dedupe
-- ---------------------------------------------------------------------------

CREATE TABLE processed_updates (
    update_id       BIGINT PRIMARY KEY,
    update_type     TEXT,
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_processed_updates_received ON processed_updates(received_at);

COMMENT ON TABLE processed_updates IS 'Telegram update_id 去重；失败时删除记录以允许重试';

-- ---------------------------------------------------------------------------
-- Moderation events
-- ---------------------------------------------------------------------------

CREATE TABLE moderation_events (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    post_item_id    BIGINT REFERENCES post_items(id) ON DELETE CASCADE,
    stage           TEXT NOT NULL,
    provider        TEXT,
    risk_level      risk_level NOT NULL,
    categories      JSONB NOT NULL DEFAULT '[]'::jsonb,
    action          moderation_action NOT NULL,
    details         JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_moderation_item_time ON moderation_events(post_item_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- App settings
-- ---------------------------------------------------------------------------

CREATE TABLE app_settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_by  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE app_settings IS '全局开关、默认模型、条款版本、配额默认值';

-- ---------------------------------------------------------------------------
-- updated_at triggers
-- ---------------------------------------------------------------------------

CREATE TRIGGER trg_channels_updated_at
BEFORE UPDATE ON channels
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_topics_updated_at
BEFORE UPDATE ON topics
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_versions_updated_at
BEFORE UPDATE ON versions
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_generation_jobs_updated_at
BEFORE UPDATE ON generation_jobs
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_image_assets_updated_at
BEFORE UPDATE ON image_assets
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_post_items_updated_at
BEFORE UPDATE ON post_items
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_campaigns_updated_at
BEFORE UPDATE ON campaigns
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_campaign_states_updated_at
BEFORE UPDATE ON campaign_states
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_plans_updated_at
BEFORE UPDATE ON plans
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_quota_usage_updated_at
BEFORE UPDATE ON quota_usage
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_quota_limits_updated_at
BEFORE UPDATE ON quota_limits
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_app_settings_updated_at
BEFORE UPDATE ON app_settings
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_bot_admins_updated_at
BEFORE UPDATE ON bot_admins
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_clone_bots_updated_at
BEFORE UPDATE ON clone_bots
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ---------------------------------------------------------------------------
-- Seed defaults
-- ---------------------------------------------------------------------------

INSERT INTO app_settings (key, value) VALUES
    ('terms_version', to_jsonb('2026-11-22'::text)),
    ('default_text_model', to_jsonb('deepseek-v4-pro'::text)),
    ('global_generation_enabled', to_jsonb(true)),
    ('global_sending_enabled', to_jsonb(true)),
    ('prompt_version', to_jsonb('v1'::text)),
    ('moderation_policy_version', to_jsonb('v1'::text)),
    (
        'quota_defaults',
        '{
          "user_daily_channels": 3,
          "channel_daily_generations": 1,
          "global_daily_generation_jobs": 100,
          "global_monthly_cost_usd": 50
        }'::jsonb
    )
ON CONFLICT (key) DO NOTHING;

-- quota_limits 默认为空：为空时应用读取 app_settings.quota_defaults；
-- 需要覆盖某个用户/频道/全局配额时，再插入对应 scope 的行。
