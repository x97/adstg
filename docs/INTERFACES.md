# 模块与 Provider 接口设计

| 项目 | 内容 |
|---|---|
| 版本 | v0.1 |
| 日期 | 2026-11-22 |
| 依据 | `docs/PRD.md` v0.2、`docs/TECH_DESIGN.md` v0.1、`docs/schema.sql` |
| 语言 | Python 3.12+，async-first |
| 原则 | 业务服务不依赖具体供应商；所有外部 IO 通过 Protocol 注入；Provider 可替换、可测试 |

---

## 1. 约定

- 所有时间使用带时区的 `datetime`；数据库存 UTC；业务计算使用 `zoneinfo.ZoneInfo` 转换为频道时区。
- 金额使用 `Decimal`，数据库 `NUMERIC(12,6)`。
- ID 使用 `int`（数据库 BIGINT）；Telegram ID 单独用 `int`。
- Service 不直接调用 Telegram/DeepSeek/图库；通过 Provider/Repository 注入。
- 所有 Provider 方法可能抛出 `ProviderError`；Worker 负责重试和状态落库。
- 不在接口中泄露供应商 SDK 类型；Provider 的返回值是领域 DTO。

---

## 2. 领域类型

```python
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Mapping, Sequence


class ImageSource(StrEnum):
    AI = "ai"
    STOCK = "stock"
    TEMPLATE = "template"
    UPLOAD = "upload"


class ReviewMode(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class ItemStatus(StrEnum):
    DRAFT = "draft"
    QUEUED = "queued"
    GENERATING = "generating"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    DISABLED = "disabled"
    QUARANTINED = "quarantined"
    FAILED = "failed"
    ARCHIVED = "archived"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    BLOCKED = "blocked"


class ModerationAction(StrEnum):
    ALLOW = "allow"
    QUARANTINE = "quarantine"
    REJECT = "reject"


class PlanStatus(StrEnum):
    PLANNED = "planned"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    MISSED = "missed"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class Cta:
    label: str
    url: str


@dataclass(frozen=True, slots=True)
class ImageSpec:
    source: ImageSource
    prompt: str | None = None
    search_query: str | None = None
    template_id: str | None = None


@dataclass(frozen=True, slots=True)
class TopicBrief:
    channel_id: int
    name: str
    description: str
    language: str = "zh-CN"
    tone: str | None = None
    audience: str | None = None
    length_min: int = 80
    length_max: int = 400
    cta_text: str | None = None
    cta_url: str | None = None
    hashtags: Sequence[str] = ()
    banned_words: Sequence[str] = ()
    image_source: ImageSource = ImageSource.AI
    image_style: str | None = None
    image_config: Mapping[str, Any] = field(default_factory=dict)
    auto_publish: bool = True


@dataclass(frozen=True, slots=True)
class GeneratedPost:
    text: str
    hashtags: Sequence[str]
    image: ImageSpec
    angle: str
    summary: str
    cta: Cta | None = None


@dataclass(frozen=True, slots=True)
class TextGenerationRequest:
    topic: TopicBrief
    count: int
    batch_size: int = 10
    model: str = "deepseek-v4-pro"
    prompt_version: str = "v1"
    avoid_summaries: Sequence[str] = ()
    temperature: float = 1.0


@dataclass(frozen=True, slots=True)
class TextGenerationResult:
    posts: Sequence[GeneratedPost]
    input_tokens: int
    output_tokens: int
    model: str
    raw_response_id: str | None = None
    cost_usd: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class ImageRequest:
    channel_id: int
    version_id: int
    item_id: int
    spec: ImageSpec
    width: int = 1080
    height: int = 1350
    style: str | None = None
    config: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ImagePayload:
    data: bytes
    content_type: str
    source_type: ImageSource
    source_url: str | None = None
    author: str | None = None
    license: str | None = None
    license_url: str | None = None
    fetched_at: datetime | None = None
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True, slots=True)
class StockSearchRequest:
    query: str
    orientation: Literal["landscape", "portrait", "square"] | None = None
    per_page: int = 10
    page: int = 1
    license_filter: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class StockImage:
    provider_id: str
    download_url: str
    width: int
    height: int
    author: str | None = None
    license: str | None = None
    license_url: str | None = None


@dataclass(frozen=True, slots=True)
class TemplateRequest:
    template_id: str
    title: str
    subtitle: str | None
    background_key: str | None
    width: int = 1080
    height: int = 1350
    brand: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ModerationDecision:
    action: ModerationAction
    risk_level: RiskLevel
    categories: Sequence[str] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SendPhotoRequest:
    chat_id: int
    photo: bytes | str  # bytes 或 Telegram file_id
    caption: str
    parse_mode: str = "HTML"
    button: Cta | None = None
    disable_notification: bool = False


@dataclass(frozen=True, slots=True)
class SendResult:
    chat_id: int
    message_id: int
    date: datetime


@dataclass(frozen=True, slots=True)
class ChatMemberInfo:
    tg_user_id: int
    status: str
    is_admin: bool
    can_post_messages: bool
    is_anonymous: bool = False


@dataclass(frozen=True, slots=True)
class AdminInfo:
    tg_user_id: int
    is_anonymous: bool = False


@dataclass(frozen=True, slots=True)
class ScheduleConfig:
    frequency_type: Literal["interval_days", "weekly", "monthly"]
    frequency_value: int
    jitter_days: int = 1
    strict_mode: bool = False
    strict_time: time = time(10, 0)
    time_window_start: time = time(9, 0)
    time_window_end: time = time(21, 0)
    timezone: str = "Asia/Shanghai"
    catchup_hours: int = 2
    min_gap_minutes: int = 720
    max_per_day: int = 1


@dataclass(frozen=True, slots=True)
class PlanDraft:
    planned_at_utc: datetime
    period_key: str


@dataclass(frozen=True, slots=True)
class QuotaReservation:
    reservation_id: str
    scope: Literal["user", "channel", "global"]
    period_key: str
    estimated_cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    plan_id: int
    status: Literal["sent", "failed", "unknown"]
    message_id: int | None = None
    error_code: str | None = None
    error_description: str | None = None
```

---

## 3. Provider 接口

### 3.1 文本生成

```python
from typing import Protocol


class TextProvider(Protocol):
    name: str

    async def generate_batch(
        self,
        request: TextGenerationRequest,
    ) -> TextGenerationResult:
        """
        生成一批结构化帖子。
        必须：
          - 使用 JSON Output / 严格 JSON 提示；
          - 返回领域 DTO，不泄露供应商原始类型；
          - 失败抛 ProviderError；
          - 记录 token 用量与成本。
        """
        ...

    async def repair_json(
        self,
        raw: str,
        request: TextGenerationRequest,
    ) -> TextGenerationResult:
        """对不合格 JSON 做一次修复；仍失败则抛 ProviderError。"""
        ...
```

**DeepSeek 实现约定：**

- 基础地址 `https://api.deepseek.com`；OpenAI 兼容 `/chat/completions`。
- 默认模型 `deepseek-v4-pro`；可配 `deepseek-flash`。
- 请求体包含 `response_format={"type": "json_object"}`、系统提示、用户提示、temperature。
- 不把 DeepSeek 的原始 response 传到 Service；转换为 `TextGenerationResult`。
- 记录 `prompt_version`、model、usage、cost。
- 只负责文本，不生成图片。

### 3.2 AI 生图

```python
class AIImageProvider(Protocol):
    name: str

    async def generate(self, request: ImageRequest) -> ImagePayload:
        """
        调用图像生成 API，返回图片字节与供应商元数据。
        图片必须已通过供应商安全检查；许可证信息可为空（AI 生成）。
        """
        ...
```

### 3.3 授权图库

```python
class StockImageProvider(Protocol):
    name: str

    async def search(self, request: StockSearchRequest) -> Sequence[StockImage]:
        ...

    async def download(self, image: StockImage) -> ImagePayload:
        """
        下载到内存/临时文件，返回 bytes + 作者 + 许可证 + 来源。
        必须遵守图库 API 条款（署名、回链、本地保存限制）。
        """
        ...
```

### 3.4 模板合成

```python
class TemplateRenderer(Protocol):
    name: str

    async def render(self, request: TemplateRequest) -> ImagePayload:
        """
        使用 Pillow/HTML 渲染模板；背景可来自 AI/图库/品牌素材。
        输出 JPEG/PNG，去除 EXIF。
        """
        ...
```

### 3.5 图片来源路由

```python
class ImageSourceRouter(Protocol):
    async def fetch(self, request: ImageRequest) -> ImagePayload:
        """
        按 topic.image_source + image_config.fallback_order 依次尝试：
          AI → Template → Stock
        每个来源失败后按 retryable 决定重试或降级；
        全部失败抛 ImageUnavailableError。
        """
        ...
```

### 3.6 本地/对象存储

```python
class Storage(Protocol):
    async def put(
        self,
        key: str,
        data: bytes,
        content_type: str,
    ) -> str:
        """保存文件，返回 storage_key。"""
        ...

    async def get(self, key: str) -> bytes:
        ...

    async def delete(self, key: str) -> None:
        ...

    async def exists(self, key: str) -> bool:
        ...

    async def healthcheck(self) -> bool:
        ...
```

实现：

- `LocalStorage`：`STORAGE_LOCAL_DIR` 下的文件；路径做规范化，禁止 `..`。
- `S3Storage`：S3/MinIO；设置 `ContentType`、`CacheControl`。
- 图片 key 规范：`images/{channel_id}/{version_id}/{item_id}.jpg`；缩略图 `.../thumb.jpg`。

### 3.7 Telegram 网关

```python
class TelegramGateway(Protocol):
    async def send_photo(self, request: SendPhotoRequest) -> SendResult:
        ...

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> SendResult:
        ...

    async def get_chat(self, chat_id: int) -> Mapping[str, Any]:
        ...

    async def get_chat_member(self, chat_id: int, user_id: int) -> ChatMemberInfo:
        ...

    async def get_chat_administrators(self, chat_id: int) -> Sequence[AdminInfo]:
        ...

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        ...

    async def leave_chat(self, chat_id: int) -> bool:
        ...
```

**约定：**

- 所有 Telegram 调用统一转换为 `TelegramError`：`retryable`、`retry_after`、`code`、`description`。
- 上传图片优先传 `file_id`；失败回退 bytes 并清除 `file_id`。
- 不在网关内做业务重试；由 Sender/Worker 决策。
- 测试使用 `FakeTelegramGateway`。

### 3.8 内容审核

```python
class ModerationProvider(Protocol):
    name: str

    async def check_text(
        self,
        text: str,
        banned_words: Sequence[str],
        allowed_url_domains: Sequence[str],
    ) -> ModerationDecision:
        ...

    async def check_image(
        self,
        data: bytes,
        content_type: str,
    ) -> ModerationDecision:
        ...
```

- 默认实现：`RuleModerationProvider`（本地规则、禁用词、URL、重复度）。
- 可选接入第三方图像/文本审核 API；通过 Provider 扩展。
- DeepSeek 不假设提供独立审核 API。

### 3.9 时钟

```python
class Clock(Protocol):
    def now(self) -> datetime:
        """返回带时区的当前时间；测试用 FakeClock 替换。"""
        ...
```

---

## 4. Repository 接口

Repository 只负责数据访问和事务，不做业务决策。实现接收 `AsyncSession`。

```python
class UserRepository(Protocol):
    async def upsert(self, tg_user_id: int, **profile: Any) -> Any: ...
    async def get_by_tg_id(self, tg_user_id: int) -> Any | None: ...
    async def set_dm_open(self, user_id: int, open_: bool) -> None: ...


class ChannelRepository(Protocol):
    async def upsert_from_telegram(self, tg_chat_id: int, **data: Any) -> Any: ...
    async def get_by_tg_id(self, tg_chat_id: int) -> Any | None: ...
    async def set_status(self, channel_id: int, status: str, **data: Any) -> None: ...
    async def list_for_admin(self, tg_user_id: int) -> Sequence[Any]: ...


class OnboardingTokenRepository(Protocol):
    async def create(self, channel_id: int, token_hash: str, expires_at: datetime) -> Any: ...
    async def consume(self, token_hash: str, now: datetime) -> Any | None: ...


class TermsRepository(Protocol):
    async def has_accepted(self, user_id: int, channel_id: int, version: str) -> bool: ...
    async def accept(self, user_id: int, channel_id: int, version: str) -> None: ...


class TopicRepository(Protocol):
    async def create(self, **data: Any) -> Any: ...
    async def get(self, topic_id: int) -> Any | None: ...
    async def list_by_channel(self, channel_id: int) -> Sequence[Any]: ...
    async def update(self, topic_id: int, **data: Any) -> Any: ...


class VersionRepository(Protocol):
    async def create(self, **data: Any) -> Any: ...
    async def get(self, version_id: int) -> Any | None: ...
    async def set_status(self, version_id: int, status: str) -> None: ...
    async def increment_counts(self, version_id: int, **delta: int) -> None: ...


class ItemRepository(Protocol):
    async def insert_many(self, items: Sequence[Any]) -> Sequence[int]: ...
    async def next_approved_after(self, version_id: int, seq: int) -> Any | None: ...
    async def first_approved(self, version_id: int) -> Any | None: ...
    async def set_status(self, item_id: int, status: str, **data: Any) -> None: ...
    async def exists_hash(self, version_id: int, content_hash: str) -> bool: ...


class CampaignRepository(Protocol):
    async def create(self, **data: Any) -> Any: ...
    async def get(self, campaign_id: int) -> Any | None: ...
    async def set_status(self, campaign_id: int, status: str, **data: Any) -> None: ...
    async def list_active_for_horizon(self, until: datetime) -> Sequence[Any]: ...
    async def lock_state(self, campaign_id: int) -> Any: ...
    async def update_state(self, campaign_id: int, **data: Any) -> None: ...


class PlanRepository(Protocol):
    async def insert_many(self, campaign_id: int, drafts: Sequence[PlanDraft]) -> int: ...
    async def claim_due(self, now: datetime, limit: int, worker_id: str) -> Sequence[Any]: ...
    async def mark_sent(self, plan_id: int, message_id: int, **data: Any) -> None: ...
    async def mark_retry(self, plan_id: int, next_attempt_at: datetime, error: str) -> None: ...
    async def mark_failed(self, plan_id: int, error: str) -> None: ...
    async def mark_missed(self, plan_id: int) -> None: ...
    async def mark_unknown(self, plan_id: int, error: str) -> None: ...
    async def delete_future_planned(self, campaign_id: int, after: datetime) -> int: ...


class DeliveryRepository(Protocol):
    async def log(self, **data: Any) -> int: ...


class QuotaRepository(Protocol):
    async def reserve(
        self,
        scope_type: str,
        scope_id: str,
        period_kind: str,
        period_key: str,
        generation_count: int = 0,
        image_count: int = 0,
        cost_usd: Decimal = Decimal("0"),
        limits: Mapping[str, Any] | None = None,
    ) -> bool: ...
    async def release(self, reservation: Any) -> None: ...
    async def usage(
        self,
        scope_type: str,
        scope_id: str,
        period_kind: str,
        period_key: str,
    ) -> Any | None: ...


class AuditRepository(Protocol):
    async def log(
        self,
        actor_user_id: int | None,
        channel_id: int | None,
        action: str,
        target_type: str | None = None,
        target_id: str | None = None,
        before: Mapping[str, Any] | None = None,
        after: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None: ...


class NotificationRepository(Protocol):
    async def enqueue(
        self,
        user_id: int,
        channel_id: int | None,
        type: str,
        payload: Mapping[str, Any],
    ) -> int: ...
    async def claim_pending(self, limit: int) -> Sequence[Any]: ...
    async def mark_sent(self, notification_id: int) -> None: ...
    async def mark_failed(self, notification_id: int, error: str) -> None: ...
```

---

## 5. Service 接口

### 5.1 Auth / Onboarding / Terms

```python
class AuthService(Protocol):
    async def require_channel_admin(
        self,
        tg_user_id: int,
        channel_id: int,
    ) -> Any:
        """
        实时调用 Telegram getChatAdministrators/getChatMember；
        非管理员 / API 失败 → PermissionDenied（失败关闭）。
        返回可用于审计的 actor 上下文。
        """
        ...

    async def require_bot_can_post(self, channel_id: int) -> None:
        """校验机器人仍是管理员且 can_post_messages；否则 BotPermissionError。"""
        ...


class OnboardingService(Protocol):
    async def handle_my_chat_member(self, update: Any) -> None: ...
    async def create_deep_link(self, channel_id: int, actor: Any) -> str: ...
    async def consume_deep_link(self, token: str, tg_user_id: int) -> Any: ...
    async def accept_terms(self, channel_id: int, actor: Any, terms_version: str) -> None: ...
```

### 5.2 Topic / Version / Content

```python
class ChannelService(Protocol):
    async def list_for_admin(self, tg_user_id: int) -> Sequence[Any]: ...
    async def refresh(self, channel_id: int, actor: Any) -> Any: ...
    async def require_ready_for_campaign(self, channel_id: int) -> None: ...


class TopicService(Protocol):
    async def create(self, channel_id: int, actor: Any, draft: Any) -> Any: ...
    async def update(self, topic_id: int, actor: Any, patch: Any) -> Any: ...
    async def archive(self, topic_id: int, actor: Any) -> None: ...


class VersionService(Protocol):
    async def create(self, topic_id: int, actor: Any, target_count: int, review_mode: ReviewMode) -> Any: ...
    async def start_generation(self, version_id: int, actor: Any) -> int: ...
    async def set_review_mode(self, version_id: int, actor: Any, mode: ReviewMode) -> None: ...
    async def approve(self, item_id: int, actor: Any) -> None: ...
    async def disable(self, item_id: int, actor: Any, reason: str) -> None: ...
    async def regenerate_item(self, item_id: int, actor: Any) -> int: ...


class CampaignService(Protocol):
    async def create(self, channel_id: int, topic_id: int, version_id: int,
                     config: ScheduleConfig, actor: Any) -> Any: ...
    async def activate(self, campaign_id: int, actor: Any) -> None: ...
    async def pause(self, campaign_id: int, actor: Any, reason: str) -> None: ...
    async def resume(self, campaign_id: int, actor: Any) -> None: ...
    async def send_now(self, campaign_id: int, actor: Any) -> DeliveryResult: ...
    async def test_send(self, campaign_id: int, actor: Any, to_channel: bool) -> DeliveryResult: ...
    async def switch_version(self, campaign_id: int, version_id: int, actor: Any) -> None:
        """P1；切换后从新版本第 1 条开始，需二次确认。"""
        ...
```

### 5.3 Generation / Images / Moderation

```python
class GenerationService(Protocol):
    async def enqueue(self, version_id: int, actor: Any) -> int: ...
    async def run_job(self, job_id: int) -> None: ...
    async def enqueue_image(self, item_id: int) -> None: ...


class ImageService(Protocol):
    async def process_asset(self, asset_id: int) -> None: ...
    async def attach_to_item(self, item_id: int, asset_id: int) -> None: ...


class ModerationService(Protocol):
    async def check_text(self, text: str, topic: TopicBrief) -> ModerationDecision: ...
    async def check_image(self, payload: ImagePayload) -> ModerationDecision: ...
    async def apply(self, item_id: int, decision: ModerationDecision) -> None: ...
```

### 5.4 Scheduling / Sending

```python
class ScheduleService(Protocol):
    async def ensure_horizon(self, campaign_id: int, until: datetime) -> int:
        """幂等生成未来计划；返回新插入数量。"""
        ...

    async def replan(self, campaign_id: int, now: datetime) -> None:
        """删除未来 planned 并重新生成；保留已发送历史。"""
        ...

    async def plan_period(
        self,
        config: ScheduleConfig,
        period_start: datetime,
        period_end: datetime,
        now: datetime,
        anchor_at: datetime,
        interval_index: int,
    ) -> Sequence[PlanDraft]:
        ...

    async def mark_missed(self, now: datetime) -> int: ...
    async def expire_stale_sending(self, now: datetime) -> int: ...


class SenderService(Protocol):
    async def process_plan(self, plan_id: int, worker_id: str) -> DeliveryResult:
        """
        领取后的发送流程：
          - 校验权限/频道状态；
          - 选择下一条 approved 内容；
          - 发送 Telegram；
          - 成功推进游标；失败按错误类型重试/隔离/unknown。
        """
        ...
```

### 5.5 Quota / Notification / Audit

```python
class QuotaService(Protocol):
    async def reserve_generation(
        self,
        channel_id: int,
        user_id: int,
        image_count: int,
        estimated_cost_usd: Decimal,
    ) -> QuotaReservation: ...

    async def commit(self, reservation: QuotaReservation, actual_cost_usd: Decimal) -> None: ...
    async def release(self, reservation: QuotaReservation) -> None: ...
    async def assert_not_blocked(self, channel_id: int, user_id: int | None) -> None: ...


class NotificationService(Protocol):
    async def enqueue(
        self,
        user_id: int,
        channel_id: int | None,
        type: str,
        payload: Mapping[str, Any],
    ) -> None: ...
    async def send_pending(self, limit: int = 50) -> int: ...


class AuditService(Protocol):
    async def log(
        self,
        actor_user_id: int | None,
        channel_id: int | None,
        action: str,
        **details: Any,
    ) -> None: ...


class OpsService(Protocol):
    async def block(self, scope_type: str, scope_id: str, reason: str, actor: Any) -> None: ...
    async def unblock(self, scope_type: str, scope_id: str, actor: Any) -> None: ...
    async def set_global_switch(self, name: str, enabled: bool, actor: Any) -> None: ...
    async def resolve_unknown_plan(
        self,
        plan_id: int,
        resolution: Literal["mark_sent", "mark_skipped"],
        actor: Any,
    ) -> None: ...
    async def purge_channel(self, channel_id: int, actor: Any) -> None: ...
```

---

## 6. Bot 交互接口

### 6.1 Callback Data

格式：

```text
v1:<namespace>:<id>:<action>
```

示例：

```text
v1:ch:-1001234567890:menu
v1:tp:42:edit
v1:vr:17:start
v1:it:9001:preview
v1:cp:5:pause
v1:cp:5:send_now
```

- 总长度必须 ≤64 字节。
- `id` 使用内部 ID 或 Telegram chat id；不放敏感信息。
- 服务端解析后必须重新做权限校验。
- 回调数据解析失败 → 提示过期/返回主菜单。

### 6.2 FSM 状态

| 状态 | 用途 |
|---|---|
| `TopicCreate.name` / `.description` / `.audience` / `.tone` / `.length` / `.cta` / `.hashtags` / `.banned` / `.image` | 主题向导 |
| `VersionCreate.target_count` / `.review_mode` | 版本创建 |
| `Schedule.choose_type` / `.value` / `.jitter` / `.strict` / `.timezone` / `.window` | 频率向导 |
| `ContentEdit.text` / `.image_prompt` | 内容编辑 |
| `ChannelSearch.query` | 手动查找/刷新频道（可选） |

- FSM 状态存 Redis/Postgres；重启不丢。
- 每个 callback handler 先 `AuthService.require_channel_admin`，再做业务。

### 6.3 Handler 依赖

```python
@dataclass(frozen=True, slots=True)
class HandlerDeps:
    auth: AuthService
    onboarding: OnboardingService
    channels: ChannelService
    topics: TopicService
    versions: VersionService
    campaigns: CampaignService
    schedule: ScheduleService
    sender: SenderService
    quota: QuotaService
    notifications: NotificationService
    audit: AuditService
    ops: OpsService
    gateway: TelegramGateway
```

---

## 7. Worker 接口

```python
class SchedulerWorker(Protocol):
    async def tick(self, now: datetime) -> int:
        """
        1) expire stale sending
        2) mark missed
        3) claim due plans
        4) sender.process_plan
        5) ensure_horizon for active campaigns
        返回处理数量。
        """
        ...


class GeneratorWorker(Protocol):
    async def run(self, job_id: int) -> None: ...


class ImageWorker(Protocol):
    async def run(self, asset_id: int) -> None: ...


class NotifierWorker(Protocol):
    async def run_once(self) -> int: ...


class CleanupWorker(Protocol):
    async def run_once(self, now: datetime) -> int: ...
```

**Worker 规则：**

- 所有 Worker 可重复执行；状态更新必须幂等。
- 每个任务开始/结束写日志与指标。
- 业务失败写 `last_error`，不吞异常；可重试错误由 Worker 决定。
- Worker 不直接构造 Provider；通过依赖注入拿已配置实例。

---

## 8. 错误分类与映射

```python
class AppError(Exception):
    code: str = "app_error"
    retryable: bool = False


class ValidationError(AppError):
    code = "validation_error"


class PermissionDenied(AppError):
    code = "permission_denied"


class BotPermissionError(PermissionDenied):
    code = "bot_permission"


class QuotaExceeded(AppError):
    code = "quota_exceeded"


class RiskQuarantined(AppError):
    code = "risk_quarantined"


class NotFound(AppError):
    code = "not_found"


class Conflict(AppError):
    code = "conflict"


class ProviderError(AppError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "provider_error",
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


class TelegramError(ProviderError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool,
        retry_after: float | None = None,
        description: str | None = None,
    ) -> None:
        super().__init__(message, code=code, retryable=retryable, retry_after=retry_after)
        self.description = description
```

| 错误 | 计划/任务处理 |
|---|---|
| `QuotaExceeded` | 拒绝生成；通知；不创建 job |
| `RiskQuarantined` | 内容 `quarantined`；不发送；通知 |
| `BotPermissionError` | 频道 `permission_missing`；暂停 campaign；通知 |
| `TelegramError(retryable=True)` | `next_attempt_at` 退避；计划保持 planned |
| `TelegramError(retryable=False, code=400)` | 内容隔离；计划 failed；通知 |
| `ProviderError(retryable=True)` | 任务/图片重试 |
| 未知异常 | 记录；任务 failed；计划 unknown/failed，按上下文 |

---

## 9. 依赖注入与生命周期

```python
@dataclass(frozen=True, slots=True)
class AppContainer:
    settings: Any
    db: Any                 # engine/session factory
    storage: Storage
    telegram: TelegramGateway
    text: TextProvider
    image_router: ImageSourceRouter
    moderation: ModerationProvider
    auth: AuthService
    channels: ChannelService
    topics: TopicService
    versions: VersionService
    campaigns: CampaignService
    quota: QuotaService
    generation: GenerationService
    schedule: ScheduleService
    sender: SenderService
    notifications: NotificationService
    audit: AuditService
    ops: OpsService
```

- 进程启动时构建一次，传给 handlers/workers。
- 测试时替换为 Fake 实现，不 monkeypatch 全局。
- 配置缺失时启动失败（fail fast），不要带默认密钥运行。

---

## 10. 测试替身

| 替身 | 行为 |
|---|---|
| `FakeTextProvider` | 返回预设 10–20 条；可模拟超时、非法 JSON、部分失败 |
| `FakeAIImageProvider` | 返回 1×1 PNG；可模拟 429/5xx/安全拒绝 |
| `FakeStockProvider` | 返回固定图片 + 许可证；可模拟许可证缺失 |
| `FakeTemplateRenderer` | 返回固定 JPEG；验证文字/尺寸 |
| `FakeStorage` | 内存字典；可模拟磁盘满/读写失败 |
| `FakeTelegramGateway` | 记录调用；可模拟 429/403/400/网络超时 |
| `FakeClock` | 固定/推进时间，测试 DST、漏发、抖动 |
| `FakeModeration` | 按规则返回 allow/quarantine/reject |

**契约测试**：每个 Provider 实现必须通过同一组接口测试（成功、重试、超时、非法返回、许可证缺失）。
