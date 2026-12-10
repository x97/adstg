# Telegram 频道自动发帖机器人 — 技术方案

| 项目 | 内容 |
|---|---|
| 版本 | v0.1 |
| 日期 | 2026-11-22 |
| 依据 | `docs/PRD.md` v0.2（公开接入、DeepSeek 一次性生成、三种图片来源、全自动发布、固定版本循环） |
| 状态 | 可进入开发；剩余供应商/配额细节见第 15 节 |
| 目标 | 支撑 MVP（≤500 频道、每频道 1 个启用中计划、≤1 条自动帖/天/频道） |

> **M2.5 当前实现说明（2026-11-23）：** 内容由本地 AI 预生成并通过 JSON 导入 PostgreSQL；服务器不调用生成模型，只负责排期发送。`topics.channel_id IS NULL` 表示全局主题，`image_assets.channel_id IS NULL` 表示全局主题图片。导入流程见 [CONTENT_IMPORT](./CONTENT_IMPORT.md)；本文第 8 节的服务器端生成管线暂不启用。

---

## 1. 设计目标与关键决策

### 1.1 关键决策

| 决策 | 技术实现 |
|---|---|
| 公开机器人、任意频道可添加 | 不做频道白名单；首次使用必须记录条款确认；用配额、风控、黑名单、全局熔断控制滥用 |
| 只通过 Bot 私聊配置 | 频道内仅发送一次可关闭的引导消息 + 深链；所有配置在私聊 FSM 中完成 |
| DeepSeek 一次性生成 | 生成任务只在创建版本/手动重生成时执行；生成后持久化，发送阶段零 LLM 调用 |
| 图片来源三种 + 本地保存 | `ImageSourceRouter` 统一调度 AI 生图、模板合成、授权图库；统一落盘并记录许可证 |
| 全自动发布 | 自动校验 → 自动批准 → 入队；人工审核为可选开关；高风险内容强制隔离 |
| 固定版本循环 | Campaign 绑定单个 `version_id`；游标按 `seq` 递增，到末尾回到 1，不自动换版本 |
| 频率与抖动 | DB 驱动的计划生成；严格/抖动模式；时区、时间窗、最小间隔、补发窗口 |

### 1.2 非功能目标

- 计划发送准时率 ≥99%（±5 分钟内，排除上游故障）。
- 重复发送率 <0.1%；状态不明不自动重发。
- 重启不丢计划、不丢游标；数据库每日备份，图片有备份。
- Webhook 处理 <1 秒；生成/图片异步；发送到期到发出 <60 秒。
- 公开模式可一键停生成、停发送、封禁频道/用户。

---

## 2. 架构总览

```text
                          ┌────────────────────────────┐
                          │        Telegram            │
                          │  Bot API / Webhook / DM    │
                          └─────────────┬──────────────┘
                                        │ HTTPS + secret token
                                        ▼
┌───────────────────────────────────────────────────────────────────┐
│                         Bot Service                               │
│  aiogram dispatcher / webhook / FSM / callbacks / admin commands  │
│  Auth · Onboarding · Terms · Topics · Versions · Campaigns        │
│  Moderation · Quota · Audit · Notifications                       │
└───────────────┬───────────────────────────────┬───────────────────┘
                │                               │
                ▼                               ▼
        ┌───────────────┐                 ┌──────────────────┐
        │  PostgreSQL   │                 │  Redis (可选)    │
        │ 事实来源       │                 │ FSM/锁/限流/缓存 │
        └───────┬───────┘                 └──────────────────┘
                │
    ┌───────────┼───────────────┬────────────────┬─────────────────┐
    ▼           ▼               ▼                ▼                 ▼
┌─────────┐ ┌──────────┐  ┌────────────┐  ┌────────────┐  ┌──────────────┐
│Scheduler│ │ Sender   │  │ Generator  │  │ Image      │  │ Notifier     │
│DB tick  │ │ per-chat │  │ DeepSeek   │  │ AI/template│  │ DM/告警      │
│计划/补发│ │ 串行/重试│  │ 批量/校验  │  │ stock/local│  │ 重试/去重    │
└─────────┘ └────┬─────┘  └─────┬──────┘  └─────┬──────┘  └──────┬───────┘
                 │              │               │                │
                 ▼              ▼               ▼                ▼
           Telegram       DeepSeek API    AI 图 API /        本地/S3
           Bot API                       图库 API / 模板    图片存储
```

### 2.1 进程划分

MVP 可以单进程运行，但建议按下列容器拆分，便于独立扩容和故障隔离：

| 进程 | 职责 | 扩容方式 |
|---|---|---|
| `bot` | Webhook、命令、按钮、FSM、权限校验、配置写入 | 无状态，可多副本（需共享 FSM/Redis） |
| `scheduler` | 计划生成、到期领取、补发/漏发、计划重排 | 单实例 + DB 锁；可多实例但用 SKIP LOCKED |
| `sender` | 领取计划、发送 Telegram、重试、回执、推进游标 | 可按频道分区；每频道串行 |
| `generator` | 调用 DeepSeek、解析/校验/去重、创建内容项 | 按全局并发/配额限流 |
| `image-worker` | AI 生图、图库下载、模板合成、落盘、审核 | 独立并发池，按供应商限流 |
| `notifier` | 私聊通知、告警、失败重试 | 单实例或多实例 + 行锁 |
| `cleanup` | 过期 token、旧日志、隔离图片、stale plan | 定时任务 |

### 2.2 存储

- **PostgreSQL**：唯一事实来源；配置、内容、计划、游标、配额、审计。
- **Redis（可选）**：FSM 状态、分布式锁、Telegram 发送限流、短缓存。小规模可用 Postgres 替代 FSM/Lock，但限流建议 Redis。
- **本地磁盘 / S3 兼容对象存储**：图片原图、缩略图；数据库只存 `storage_key` 和元数据。
- **备份**：Postgres 每日全量 + WAL 归档（可选）；图片卷每日备份或对象存储版本化。

---

## 3. 技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.12+ | 异步生态成熟 |
| Bot | aiogram 3.x | Webhook、FSM、回调、限流中间件 |
| Webhook | **FastAPI + uvicorn**，调用 aiogram `feed_update` | 已确认技术栈；同时提供健康检查与未来 Web 后台入口 |
| ORM/迁移 | SQLAlchemy 2.x async + Alembic | `docs/schema.sql` 为基线，Alembic 生成初始迁移 |
| DB | PostgreSQL 16+ | JSONB、部分唯一索引、SKIP LOCKED |
| 缓存/限流 | Redis 7+（可选） | FSM、advisory lock 替代/补充、token bucket |
| HTTP | httpx | DeepSeek、图片、图库 API |
| 图片 | Pillow | 压缩、转码、EXIF 清除、模板合成 |
| 配置 | pydantic-settings | 环境变量 + `.env` |
| 日志 | structlog | JSON 结构化日志 |
| 监控 | Prometheus + Sentry | 指标、错误追踪 |
| 测试 | pytest、pytest-asyncio、respx、freezegun/time-machine、Testcontainers | 单元/集成/E2E |
| 部署 | Docker Compose + Caddy/Nginx | TLS、反向代理、健康检查 |

---

## 4. 模块划分

```text
src/autotg/
├── main.py                     # bot 入口
├── config.py                   # Settings
├── db/
│   ├── engine.py
│   ├── models.py               # SQLAlchemy 映射
│   ├── repositories/           # 按聚合拆分的仓储
│   └── migrations/             # Alembic
├── bot/
│   ├── dispatcher.py
│   ├── middlewares.py          # update 去重、限流、审计上下文
│   ├── keyboards.py
│   ├── callback_data.py
│   ├── fsm.py
│   └── handlers/
│       ├── start.py
│       ├── channels.py
│       ├── terms.py
│       ├── topics.py
│       ├── content.py
│       ├── campaigns.py
│       ├── admin.py
│       └── help.py
├── domain/
│   ├── enums.py
│   ├── entities.py
│   ├── errors.py
│   └── policies.py             # 长度、URL、时间窗、配额规则
├── services/
│   ├── auth.py
│   ├── onboarding.py
│   ├── channels.py
│   ├── topics.py
│   ├── versions.py
│   ├── generation.py
│   ├── images.py
│   ├── moderation.py
│   ├── quota.py
│   ├── scheduling.py
│   ├── sending.py
│   ├── notifications.py
│   └── audit.py
├── providers/
│   ├── text/
│   │   ├── base.py
│   │   └── deepseek.py
│   ├── images/
│   │   ├── base.py
│   │   ├── ai.py
│   │   ├── template.py
│   │   ├── stock.py
│   │   └── router.py
│   ├── storage/
│   │   ├── base.py
│   │   ├── local.py
│   │   └── s3.py
│   ├── moderation/
│   │   ├── base.py
│   │   └── rules.py
│   └── telegram/
│       ├── base.py
│       └── aiogram_gateway.py
├── workers/
│   ├── scheduler.py
│   ├── generator.py
│   ├── image_worker.py
│   ├── sender.py
│   ├── notifier.py
│   └── cleanup.py
├── observability/
│   ├── logging.py
│   ├── metrics.py
│   └── alerts.py
└── tests/
```

| 模块 | 职责 | 不负责 |
|---|---|---|
| `bot` | Telegram 交互、FSM、按钮、命令 | 业务规则、直接 SQL |
| `services` | 用例编排、权限、配额、审计 | Telegram API 细节 |
| `providers` | 外部供应商/存储/Telegram 适配 | 业务状态机 |
| `db/repositories` | 数据访问、事务、行锁 | 业务决策 |
| `workers` | 轮询/领取/执行/重试 | 用户交互 |
| `domain` | 枚举、实体、策略、错误 | IO |

---

## 5. 核心流程

### 5.1 首次接入与条款确认

```text
Admin adds bot as channel admin
  → my_chat_member update
  → channels: upsert (status=permission_missing/connected)
  → verify getChatMember(bot): administrator & can_post_messages
  → post onboarding message with deep link token (optional, can be disabled)
  → admin clicks t.me/<bot>?start=<token>
  → bot validates token hash + expiry
  → AuthService.require_channel_admin(user, channel)
  → show terms (terms_version)
  → admin taps "同意并继续"
  → insert terms_acceptances (+ channels.terms_accepted_at)
  → channel dashboard
```

- token 只保存 SHA-256 哈希；原文只在深链中。
- token 不授予权限；点击后仍实时查询频道管理员。
- 机器人不能主动私聊未 `/start` 的用户；频道引导消息是兜底入口。

### 5.2 版本生成（一次性）

```text
Admin creates topic + version(target_count=100, image_source, auto_publish)
  → QuotaService.reserve(channel,user,estimated_cost)
  → generation_jobs(status=queued)
  → version.status=generating
  → Generator worker claims job
      for batch in 10–20:
          DeepSeek JSON Output → parse → validate → dedupe
          insert post_items(seq, status=generating)
          insert image_assets(status=pending)
      update job counts/tokens/cost
  → Image worker claims pending assets
      ImageSourceRouter → AI / stock / template
      download/render → sanitize → storage → moderation
      asset.status=ready/failed/quarantined
      item.status=approved/pending_review/quarantined
  → when all processed:
      version.status=review if review_mode=manual else ready
      (manual: 管理员审核通过后 → ready)
      notify admin; no further DeepSeek calls
```

### 5.3 排期与发送

```text
Campaign activated (terms accepted, bot has rights, version ready)
  → ScheduleService.ensure_horizon(campaign, now + 30d)
  → plans(status=planned, next_attempt_at=planned_at)
  → scheduler tick every 15s:
      expire stale sending → unknown
      mark overdue beyond catchup → missed
      claim due plans (FOR UPDATE SKIP LOCKED)
      per-channel advisory lock
      → Sender:
          choose next approved item by cursor
          render caption, validate, sendPhoto/sendMessage
          success → delivery + cursor advance + plan sent
          failure → retry/next_attempt_at or failed/unknown
      → refill horizon
```

### 5.4 权限异常

| 事件 | 处理 |
|---|---|
| 机器人被踢/退出 | `channels.status=removed`；暂停 campaign；删除未来 planned；通知管理员；配置保留 30 天 |
| 机器人被降权 | `permission_missing`；暂停；通知；恢复后需手动启用 |
| 管理员被撤职 | 每次操作实时校验；下一次操作拒绝；缓存只用于展示 |
| 频道被平台封禁 | `blocked`；停止生成与发送；仅运营者解除 |

### 5.5 自动发布与可选审核

- `topics.auto_publish=true` 且 `versions.review_mode='auto'`：通过自动校验后 `approved`。
- `versions.review_mode='manual'`：`pending_review`，管理员在私聊审核后才 `approved`。
- 高风险内容无论模式均为 `quarantined`，不发送。
- 被隔离内容不影响其他内容发送；若可用内容不足，暂停计划并通知。

---

## 6. 调度器设计

### 6.1 事实来源

- `plans` 表是唯一排期事实来源；不依赖进程内 APScheduler 的内存任务。
- 每次 tick（建议 15 秒）：
  1. `sending` 超过 5 分钟 → `unknown`，不自动重发。
  2. `planned` 且 `now - planned_at > catchup_hours` → `missed`。
  3. 领取 `status='planned' AND next_attempt_at <= now()` 的计划，`FOR UPDATE SKIP LOCKED`。
  4. 调用 Sender；成功/失败更新状态。
  5. 为活跃 campaign 补齐未来 30 天计划。

### 6.2 计划生成

`ScheduleService.ensure_horizon(campaign, until)` 幂等生成：

- **间隔模式**：
  - `campaign_states.anchor_at` 为启用时间；`interval_index` 从 0 开始。
  - 第 k 个基准 = `anchor_at + k * frequency_value days`。
  - 非严格：日期 ±jitter_days，时间在窗口内随机。
  - 严格：不加抖动，固定 `strict_time`。
  - 每次生成后 `interval_index++`；不按“上次实际发送时间”累加，避免漂移。
- **每周/每月**：
  - 周期键：`YYYY-Www`（ISO 周，周一开始）或 `YYYY-MM`。
  - 配额：`K`；中途启用按剩余天数比例折算 `round(K * 剩余天数 / 总天数)`，且不超过剩余天数。
  - 基准日期均匀分布；非严格加 ±jitter_days 并随机时间；严格固定日期与时间。
  - 校验最小间隔、每日上限、时间窗、周期边界；失败重抽样，最多 100 次。
  - 通过唯一约束 `(campaign_id, planned_at_utc)` 防重复。
- **暂停/恢复/配置变更**：
  - 删除 `status='planned' AND planned_at > now()` 的计划；保留 sent/failed/missed。
  - 重新计算并补齐；恢复后不补发暂停期间的计划。

### 6.3 补发与漏发

- 计划项有 `next_attempt_at`，429/5xx 重试只改这个字段，不移动 `planned_at`。
- 超过 `catchup_hours` 的未发送计划标记 `missed`，不集中补发。
- 每个计划最多补发一次（由状态与 attempts 控制）。
- 重启后只处理 `planned` 且未过补发窗口的计划；`sending` 过期转 `unknown`。

### 6.4 锁与并发

- 领取计划：`FOR UPDATE SKIP LOCKED`。
- 每频道串行：`pg_try_advisory_xact_lock(hashtext('tg:channel:' || channel_id))`；拿不到锁的 worker 跳过，下一 tick 再试。
- 计划生成：按 `campaign_id` 行锁或 advisory lock，避免两个 scheduler 重复生成。
- 游标更新：锁 `campaign_states` 行，与发送成功在同一事务。

---

## 7. 发送器设计

### 7.1 发送步骤

1. 领取计划（状态 `planned`，`next_attempt_at <= now`）。
2. 获取频道锁；校验 `channels.status`、机器人权限、campaign 状态。
3. 锁定 `campaign_states`，选择下一条 `post_items(status='approved')`：
   - `seq > cursor_seq` 的最小 seq；没有则从 1 回绕。
   - 跳过 disabled/quarantined/failed；若没有可用内容 → 暂停 campaign，计划 `skipped`。
4. 将 `post_item_id` 写入计划（重试沿用同一内容）。
5. 渲染 caption：text + hashtags + signature；校验 ≤1024；URL 白名单。
6. 读取 `post_item_images`（按 `position`），检查 `image_assets.status='ready'`：
   - 1 张图：优先 `telegram_file_id`，否则从 Storage 读取，`sendPhoto` 上传；
   - 2–10 张图：`sendMediaGroup` 相册，caption 放在第一张；相册不支持按钮；
   - 成功后按发送顺序回写每张图的 `telegram_file_id`。
7. 调用 Telegram；记录 `deliveries`。
8. 成功：
   - 更新计划 `sent`；
   - 推进游标 `cursor_seq`，到末尾则回 1 并 `cycle_no++`；
   - 更新 `last_sent_at`、`sent_in_period`；
   - 触发下一轮 horizon 补齐。
9. 失败：按错误表处理。

### 7.2 错误与重试

| 错误 | 处理 |
|---|---|
| 429 | 读取 `retry_after`；`next_attempt_at=now+retry_after`；计划回到 `planned`；最多 5 次 |
| 5xx / 网络超时 | 指数退避 2s/10s/60s/5min；最多 5 次 |
| 400（caption/图片/按钮非法） | 不重试；隔离内容项；计划 `failed`；通知 |
| 403（被踢/无权限） | 暂停 campaign；频道 `permission_missing`/`removed`；通知 |
| 发送结果不明 | 计划 `unknown`；不自动重发；通知管理员核对 |
| `file_id` 失效 | 清除 file_id；从 Storage 重新上传一次；仍失败按 400/5xx 处理 |

### 7.3 幂等

- 计划唯一约束 `(campaign_id, planned_at_utc)`。
- 发送前 `status='sending'` + `claimed_by/claimed_at`。
- 启动时 `sending` 超过 5 分钟 → `unknown`，禁止自动重发。
- Telegram API 无幂等键；以“状态不明不重发”换取不重复。
- 每频道 advisory lock 防止并发发送。

### 7.4 速率

- 每频道串行，建议两次发送间隔 ≥3 秒；业务最小间隔默认 12 小时。
- 全局 token bucket（Redis）保守 20–25 msg/s，低于 Telegram 约 30/s 的经验值。
- 单频道约 20 条/分钟的上限仅作参考；遇到 429 以 `retry_after` 为准。

---

## 8. 内容生成管线

### 8.1 DeepSeek 文本

- 使用 OpenAI 兼容接口 `https://api.deepseek.com`；默认 `deepseek-v4-pro`，可配 `deepseek-flash`。
- 使用 JSON Output（`response_format={"type":"json_object"}`）；提示词明确“只返回 JSON”，并给出 schema 示例。
- 每批 10–20 条；目标 100 条 → 5–10 次请求；全局并发 2–3，按供应商限流。
- 每条字段：`text`、`hashtags`、`image{source,prompt,search_query,template_id}`、`cta`、`angle`、`summary`。
- 服务端校验：JSON Schema、caption 长度、禁用词、URL、重复度、图片提示词安全。
- 修复：JSON 解析失败或字段缺失时，追加“修复 JSON”提示重试 1 次。
- 记录：模型、prompt_version、input/output tokens、成本、job_id。
- 失败：单条失败不影响整批；批次失败退避重试；连续失败通知。
- 一次性：`version.status=ready` 后不再自动调用；手动重生成重新计配额。

### 8.2 图片来源路由

```text
ImageSourceRouter.fetch(request):
  preferred = topic.image_source
  fallbacks = topic.image_config.fallback_order (default [ai, template, stock])
  for source in [preferred] + fallbacks:
      try: return provider(source).generate/download(request)
      except retryable: retry
      except: continue
  raise ImageUnavailable
```

| Provider | 实现 | 输出 |
|---|---|---|
| `AI` | 调用图像 API；提示词来自 `image.prompt` | bytes + provider metadata |
| `Template` | Pillow 合成品牌底图 + 标题；可选背景来自 stock/AI | rendered JPEG |
| `Stock` | 授权图库 API 搜索/下载；检查许可证字段 | bytes + author/license/source_url |
| `Upload`（P1） | 管理员上传 | bytes |

- 所有图片统一：转 JPEG/PNG、压缩、缩放到 1080×1350 或 1280×720、去除 EXIF。
- 计算 SHA-256；同版本内重复图片可复用或拒绝。
- 图库图片必须保存 `source_url/author/license/license_url/fetched_at`；许可证不明 → 隔离。
- 禁止任意网站抓取/热链；只允许授权 API 或自有素材。
- 失败重试后仍失败 → item `quarantined`；不以纯文本替代（除非主题开启无图降级）。

### 8.3 风控

- 文本：禁用词、URL 白名单、隐私信息、违法/暴力/色情/诈骗/医疗金融建议等规则。
- 图片：供应商安全标记 + 本地规则/可选图像审核 Provider；许可证检查。
- 结果为 `allow` / `quarantine` / `reject`；高风险直接隔离。
- DeepSeek 不假设提供独立审核 API；以本地规则 + 可选第三方审核 Provider 为主。
- 频道/用户多次隔离或举报 → 暂停生成、人工复核、必要时封禁。

### 8.4 去重

- 文本归一化（小写、去标点/空白、统一全半角）后 SHA-256；唯一约束 `(version_id, content_hash)` 防完全重复。
- 近似重复：3-gram Jaccard ≥阈值（默认 0.9）标记；同版本内跳过。
- 图片：SHA-256 + 感知哈希（可选）；同版本内重复可复用或标记。

### 8.5 配额与成本

- 生成前估算：文本 tokens + 图片数量 + 供应商单价。
- `QuotaService.reserve`：原子扣减频道/用户/全局配额；失败则拒绝或排队。
- 任务结束后按实际用量结算，多退少补。
- 达到 80% 告警；100% 停止新任务；已生成内容继续发送。
- 文本成本很低；图片是主要成本，必须按渠道配置预算。

---

## 9. 公开接入与防滥用

### 9.1 首次使用

- 任意频道可添加；首次启用 campaign 前必须：
  - 操作者当前是频道管理员；
  - 机器人是管理员且有发帖权限；
  - 已接受当前 `terms_version`；
  - 频道/用户不在黑名单；
  - 未触发全局熔断。

### 9.2 配额

| 范围 | 默认 | 说明 |
|---|---|---|
| 每用户每天新增频道 | 3 | 统计 `channels.added_by_user_id + added_at` |
| 每频道每 24 小时生成 | 1 | `quota_usage` 原子扣减 |
| 每频道图片数 | 100/版本（目标） | 超出需新配额 |
| 全局每月成本 | 可配置 | 达到即停新生成，不影响已生成发送 |

- Redis token bucket 限制：配置按钮、生成请求、手动发送。
- 生成任务排队而非无限并发；全局并发上限可配。
- 配额默认值存 `app_settings.quota_defaults`；`quota_limits` 只存用户/频道/全局覆盖，读取时覆盖优先。
- 黑名单命中：拒绝生成/发送；已有内容可保留但不可发。

### 9.3 熔断与运营

- `app_settings.global_generation_enabled` / `global_sending_enabled`：一键停。
- 频道/用户封禁：`blocklist`。
- 举报/下架：管理员可在私聊举报内容；运营者后台/CLI 处理。
- 严重违规：暂停频道、清理未发送内容、保留审计。

---

## 10. 安全设计

| 面 | 措施 |
|---|---|
| Webhook | 随机路径 + `X-Telegram-Bot-Api-Secret-Token`；HTTPS；限制请求体；只信任 Telegram |
| 权限 | 每次配置/内容操作实时校验频道管理员；失败关闭；缓存仅展示 |
| 深链 | token 随机 32 字节，存哈希，7 天过期；可被多个管理员重复使用，但每次都实时校验管理员 |
| 密钥 | Bot Token、DeepSeek Key、图片/图库 Key 仅环境变量/密钥管理；不落日志 |
| SQL | SQLAlchemy 参数化；禁止字符串拼接 SQL |
| SSRF | 仅允许供应商白名单域名；禁止私网 IP；下载超时/大小限制 |
| 图片 | 校验 MIME/大小；重新编码；去除 EXIF；防止 zip bomb/解码炸弹 |
| 内容 | 自动风控、隔离、黑名单、全局熔断 |
| 日志 | 不记录完整文案/密钥；记录 ID、哈希、长度 |
| 审计 | 配置、内容操作、启停、手动发送、封禁全部落库 |
| 依赖 | 锁定版本；CI 扫描漏洞；定期升级 |

---

## 11. 可观测性

### 11.1 指标

- `plans_due_total`、`plans_sent_total`、`plans_failed_total`、`plans_missed_total`、`plans_unknown_total`
- `send_latency_seconds`、`telegram_429_total`
- `generation_jobs_total`、`generation_tokens_total`、`generation_cost_usd_total`
- `image_jobs_total`、`image_failures_total`、`image_quarantine_total`
- `quota_rejected_total`、`blocklist_hits_total`
- `webhook_latency_seconds`、`queue_depth`（按状态计数）
- `channels_by_status`、`campaigns_by_status`

### 11.2 告警

- Webhook 5xx 比例或延迟异常。
- 活跃 campaign 24 小时无成功发送。
- `sending` 超过 5 分钟的计划 >阈值。
- 生成失败率、图片失败率、隔离率异常。
- 配额/成本达到 80%/100%。
- 数据库连接/磁盘/证书过期。
- 黑名单/举报突增。

### 11.3 日志

- JSON 结构化；字段：`request_id`、`update_id`、`channel_id`、`campaign_id`、`plan_id`、`job_id`、`provider`、`status`。
- 默认不记录帖子全文；需要排查时按 ID 查数据库。
- Sentry 捕获异常，按 `channel_id/job_id` 打标签。

---

## 12. 配置

### 12.1 环境变量

| 变量 | 必填 | 说明 |
|---|---|---|
| `BOT_TOKEN` | 是 | Telegram Bot Token |
| `WEBHOOK_BASE_URL` | 生产是 | 公网 HTTPS 基址 |
| `WEBHOOK_SECRET` | 生产是 | Telegram secret token |
| `DATABASE_URL` | 是 | `postgresql+asyncpg://...` |
| `REDIS_URL` | 否 | FSM/限流/锁 |
| `DEEPSEEK_API_KEY` | 是 | DeepSeek Key |
| `DEEPSEEK_BASE_URL` | 否 | 默认 `https://api.deepseek.com` |
| `DEFAULT_TEXT_MODEL` | 否 | 默认 `deepseek-v4-pro` |
| `AI_IMAGE_API_KEY` | 是（用 AI 图时） | 图像供应商 |
| `AI_IMAGE_BASE_URL` | 否 | 图像供应商 |
| `STOCK_API_KEY` | 是（用图库时） | 授权图库 |
| `STORAGE_BACKEND` | 否 | `local` 或 `s3`；默认 `local` |
| `STORAGE_LOCAL_DIR` | 否 | 默认 `data/images` |
| `S3_ENDPOINT` / `S3_BUCKET` / `S3_ACCESS_KEY` / `S3_SECRET_KEY` | 否 | S3/MinIO |
| `GLOBAL_DAILY_GENERATION_LIMIT` | 否 | 全局生成配额 |
| `GLOBAL_MONTHLY_COST_LIMIT_USD` | 否 | 全局金额上限 |
| `GLOBAL_SENDING_ENABLED` | 否 | 熔断开关 |
| `LOG_LEVEL` | 否 | 默认 `INFO` |
| `SENTRY_DSN` | 否 | 错误追踪 |

### 12.2 app_settings 键

| Key | 默认 | 说明 |
|---|---|---|
| `terms_version` | `2026-11-22` | 当前条款版本 |
| `default_text_model` | `deepseek-v4-pro` | DeepSeek 模型 |
| `global_generation_enabled` | `true` | 全局生成开关 |
| `global_sending_enabled` | `true` | 全局发送开关 |
| `quota_defaults` | 见 DDL seed | 用户/频道/全局默认配额 |
| `prompt_version` | `v1` | 当前生成提示词版本 |
| `moderation_policy_version` | `v1` | 风控规则版本 |

---

## 13. 测试策略

| 类型 | 内容 |
|---|---|
| 单元 | 时间窗、抖动、周期配额、最小间隔、DST、URL/长度校验、配额扣减 |
| 属性测试 | 任意配置下：每周期次数=K（正常）、间隔≥min_gap、时间在窗口、不越周期、游标 100→1 |
| 集成 | Fake Telegram Gateway、Fake DeepSeek、Fake Image/Stock；Webhook 更新、计划领取、重试、unknown |
| 生成 | JSON 解析/修复、Schema、去重、三图源路由、许可证、隔离 |
| 配额 | 并发 reserve、超限拒绝、全局熔断、黑名单 |
| E2E | 公开测试频道 + 测试 bot：入频道、条款、生成、自动发布、定时、踢出 |
| 故障 | 发送中重启、DB 短暂不可用、429、DeepSeek 超时、图片下载失败、磁盘满 |
| 性能 | 500 campaign 同时到期、100 并发生成、Webhook 峰值 |

---

## 14. 部署与运维

### 14.1 Docker Compose

```text
services:
  bot          # webhook + handlers
  scheduler    # db tick + plan generation
  sender       # plan sending
  generator    # deepseek
  image-worker # ai/stock/template
  notifier     # DM
  postgres
  redis        # optional
  caddy        # TLS / reverse proxy
volumes:
  pgdata
  images       # local storage; backup
```

- 单台 2 vCPU / 4 GB 可起步；图片生成和并发增大时拆 worker。
- Postgres 与图片卷必须持久化；容器重建不丢数据。
- Caddy 自动 HTTPS；Webhook 路径随机；防火墙仅开放 80/443。
- 生产建议托管 Postgres + 对象存储；MVP 本地卷也可，但必须每日备份。

### 14.2 发布

1. CI：lint、typecheck、单元/集成测试、镜像构建。
2. 迁移：`alembic upgrade head`；先备份。
3. 滚动：先部署 scheduler/sender 新版本，再 bot；避免协议不兼容。
4. 回滚：镜像回滚 + 数据库迁移向前兼容；禁止破坏性迁移。
5. 上线检查：Webhook 设置、Bot Token、DeepSeek/图片 Key、存储可写、备份任务。

### 14.3 运行手册

- **Bot Token 轮换**：新 token → 更新 env → `setWebhook` → 重启 bot → 撤销旧 token。
- **Webhook 重设**：`setWebhook` 带 `secret_token` 与 `allowed_updates`。
- **卡住计划**：查询 `plans status='sending' AND claimed_at < now()-interval '5 min'`；确认频道后标记 sent/skipped，不自动重发。
- **发送失败**：按 `deliveries.error_code` 分类；400 隔离内容，403 处理权限，429 等待。
- **恢复备份**：停 worker → 恢复 DB/图片 → 迁移 → 启动 → 抽样验证。
- **紧急停止**：关闭 `global_sending_enabled` 和 `global_generation_enabled`。

---

## 15. 里程碑与剩余决策

### 15.1 里程碑

| 阶段 | 交付 | 退出标准 |
|---|---|---|
| M1 | Bot/Webhook/DB/频道接入/深链/权限/条款 | 任意频道可接入；非管理员被拒；条款记录 |
| M2 | 主题/版本/手工内容/排期/发送/游标 | 测试频道连续发送 20 条，100→1 循环 |
| M3 | DeepSeek/三图源/自动校验/配额/自动发布 | 生成 100 条，≥10 条发送 |
| M4 | 重试/unknown/通知/审计/监控/备份/熔断 | 故障演练通过；kick 1 分钟内停止 |
| M5 | 公开试点（限额） | 指标达标；滥用与内容安全可控 |

### 15.2 剩余决策

| 编号 | 问题 | 建议默认 |
|---|---|---|
| T1 | AI 生图供应商 | 先接一家，保留 Provider 接口；模板兜底 |
| T2 | 授权图库供应商 | 选择支持商用授权与 API 下载的供应商 |
| T3 | DeepSeek 默认模型 | `deepseek-v4-pro`；成本敏感切 `deepseek-flash` |
| T4 | 公开配额数值 | 用户 3 频道/天；频道 1 次生成/24h；全局月预算可配 |
| T5 | 本地存储 | Docker volume + 每日备份；规模上升换 S3/MinIO |

---

## 16. 相关文档

- 需求文档：`docs/PRD.md`
- 数据库 DDL：`docs/schema.sql`
- 模块/Provider 接口：`docs/INTERFACES.md`
