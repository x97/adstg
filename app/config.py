from __future__ import annotations

from decimal import Decimal
from urllib.parse import urlparse

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

WEBHOOK_PATH = "/telegram/webhook"

ALLOWED_UPDATES: tuple[str, ...] = (
    "message",
    "callback_query",
    "my_chat_member",
    "chat_member",
)


class Settings(BaseSettings):
    """Runtime configuration loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "AutoTgPost"
    app_env: str = "dev"
    log_level: str = "INFO"

    bot_token: SecretStr = SecretStr("")
    telegram_proxy: str = ""
    use_polling: bool = True
    webhook_base_url: str = ""
    webhook_secret: SecretStr = SecretStr("")
    skip_webhook_setup: bool = False
    disable_bot_runtime: bool = False

    database_url: str = "postgresql+asyncpg://autotg:autotg@localhost:5432/autotg"

    # Bot-level administrators. Comma/space separated Telegram user IDs.
    super_admin_ids: str = ""
    # Fernet key for encrypting clone bot tokens at rest.
    clone_token_key: SecretStr = SecretStr("")
    # Encrypts credentials/tokens in the local SQLite database. Falls back to
    # CLONE_TOKEN_KEY when empty; keep it stable or stored secrets are lost.
    token_encryption_key: SecretStr = SecretStr("")
    max_clones_global: int = Field(default=20, ge=1, le=200)
    max_clones_per_user: int = Field(default=20, ge=1, le=200)
    clone_content_dir: str = "content/clone"

    # Telethon user-account channel tool (local web UI).
    channel_tool_password: SecretStr = SecretStr("")
    channel_tool_host: str = "127.0.0.1"
    channel_tool_port: int = Field(default=8090, ge=1, le=65535)
    channel_tool_public_url: str = ""
    channel_tool_require_secure_transport: bool = False
    # When Telegram login is active, password login is disabled unless this
    # escape hatch is enabled (useful if Telegram becomes unreachable).
    channel_tool_password_login_always: bool = False
    channel_tool_session_dir: str = "data/channel_tool"
    channel_tool_auth_ttl_hours: int = Field(default=168, ge=1, le=168)
    channel_tool_db_path: str = "data/channel_tool/channel_tool.db"
    channel_tool_sync_concurrency: int = Field(default=3, ge=1, le=10)
    channel_tool_auto_connect: bool = True

    # Optional proxy for my.telegram.org app registration; falls back to
    # TELEGRAM_PROXY when empty.
    telegram_app_proxy: str = ""

    # Telegram Ads (official promoteapi.telegram.org) integration.
    telegram_ads_proxy: str = ""

    # Zhipu AI image generation (CogView-4) for local avatar/banner previews.
    zhipu_api_token: SecretStr = SecretStr("")
    zhipu_api_base: str = "https://open.bigmodel.cn/api/paas/v4"
    zhipu_image_model: str = "cogview-4"
    zhipu_api_proxy: str = ""

    # ByteDance Seedream 5.5 (Volcengine Ark) image generation.
    seedream_api_token: SecretStr = SecretStr("")
    seedream_api_base: str = "https://ark.cn-beijing.volces.com/api/v3"
    seedream_image_model: str = "doubao-seedream-5-5-261028"
    seedream_api_proxy: str = ""

    terms_version: str = "2026-11-22"
    default_timezone: str = "Asia/Shanghai"
    onboarding_token_ttl_hours: int = Field(default=168, gt=0, le=720)
    image_storage_dir: str = "data/images"
    channel_reconcile_interval_hours: int = Field(default=6, ge=1, le=168)
    scheduler_interval_seconds: int = Field(default=15, ge=5, le=300)
    # The channel tool is now the primary runtime; disable only for local
    # account-management-only runs or tests.
    admin_enable_scheduler: bool = True
    support_username: str = "adstgkf"

    # ---- user portal (TG流量引擎) -------------------------------------
    portal_enabled: bool = True
    # Amount shown in the ad form is charged to the user; the downstream
    # Telegram Ads order is created with this factor applied (0.8 = 80%).
    portal_order_factor: Decimal = Field(default=Decimal("0.8"), gt=0, le=1)
    portal_ai_image_price_ton: Decimal = Field(
        default=Decimal("0.08"), ge=0, le=1000
    )
    # Fee charged when a user adds/activates a promotion link themselves.
    portal_link_price_ton: Decimal = Field(
        default=Decimal("20"), ge=0, le=1000000
    )
    portal_min_cpm_gram: Decimal = Field(default=Decimal("0.1"), gt=0)
    portal_min_ordered_cpm_gram: Decimal = Field(
        default=Decimal("0.1"), gt=0
    )
    portal_min_budget_gram: Decimal = Field(default=Decimal("1"), gt=0)
    portal_max_cpm_gram: Decimal = Field(default=Decimal("10000"), gt=0)
    portal_max_budget_gram: Decimal = Field(default=Decimal("1000000"), gt=0)
    # Max non-deleted ads per user per promotion link. 0 disables the cap.
    portal_max_ads_per_link: int = Field(default=30, ge=0, le=10000)
    portal_currency_label: str = "Gram"
    portal_miniapp_url: str = "https://t.me/adstgorgbot/miniapp"
    portal_website_url: str = "https://www.adstg.org"
    portal_session_ttl_days: int = Field(default=30, ge=1, le=365)
    portal_sync_interval_seconds: int = Field(default=120, ge=0, le=3600)
    # Review-action limits scoped to (user, promotion link). 0 disables each.
    portal_create_cooldown_seconds: int = Field(default=300, ge=0, le=86400)
    portal_edit_cooldown_seconds: int = Field(default=300, ge=0, le=86400)
    portal_submit_cooldown_seconds: int = Field(default=300, ge=0, le=86400)
    portal_review_limit_24h: int = Field(default=15, ge=0, le=1000)

    # ---- USDT (TRC20) auto recharge -----------------------------------
    # One or more TRON receiving addresses (comma/space separated). Empty
    # disables automatic recharge and keeps the manual support fallback.
    recharge_wallet_address: str = ""
    # The advertised rate is multiplied by (1 - percent/100) before display.
    recharge_rate_markup_percent: Decimal = Field(
        default=Decimal("0.5"), ge=0, lt=100
    )
    recharge_rate_refresh_seconds: int = Field(default=300, ge=30, le=3600)
    recharge_poll_interval_seconds: int = Field(default=20, ge=5, le=300)
    recharge_order_ttl_minutes: int = Field(default=15, ge=5, le=1440)
    recharge_amounts: str = "10,20,50,100,300"
    recharge_min_usdt: Decimal = Field(default=Decimal("1"), gt=0)
    recharge_max_usdt: Decimal = Field(default=Decimal("10000"), gt=0)
    recharge_usdt_contract: str = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    trongrid_api_base: str = "https://api.trongrid.io"
    trongrid_api_key: SecretStr = SecretStr("")
    recharge_api_proxy: str = ""

    @property
    def webhook_url(self) -> str:
        base = self.webhook_base_url.rstrip("/")
        return f"{base}{WEBHOOK_PATH}"

    @property
    def super_admin_tg_ids(self) -> list[int]:
        values: list[int] = []
        for raw in self.super_admin_ids.replace(",", " ").split():
            try:
                value = int(raw)
            except ValueError:
                continue
            if value > 0 and value not in values:
                values.append(value)
        return values

    def validate_runtime(self) -> None:
        """Fail fast with an actionable error before starting the bot runtime."""
        if self.disable_bot_runtime:
            return
        if not self.bot_token.get_secret_value().strip():
            raise RuntimeError("BOT_TOKEN is required")
        if not self.use_polling:
            if not self.webhook_base_url.strip():
                raise RuntimeError("WEBHOOK_BASE_URL is required when USE_POLLING=false")
            parsed = urlparse(self.webhook_base_url)
            if parsed.scheme != "https" or not parsed.netloc:
                raise RuntimeError("WEBHOOK_BASE_URL must be a valid https origin")
            if parsed.path not in ("", "/"):
                raise RuntimeError("WEBHOOK_BASE_URL must not contain a path")
            if parsed.query or parsed.fragment:
                raise RuntimeError("WEBHOOK_BASE_URL must not contain query or fragment")
            if not self.webhook_secret.get_secret_value().strip():
                raise RuntimeError("WEBHOOK_SECRET is required when USE_POLLING=false")
