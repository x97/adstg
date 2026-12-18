"""FastAPI app for the adstg Telegram growth workbench.

The web process owns Telethon sessions, the content scheduler, Telegram Ads,
AI image generation and clone-bot runtimes. The legacy aiogram master Bot has
been removed.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
import traceback
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any

import structlog
from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.channel_tool.accounts import AccountManager
from app.channel_tool.ads_service import AdsService
from app.channel_tool.ai_image import AIImageService
from app.channel_tool.clone_stack import CloneStack, build_clone_stack
from app.channel_tool.clone_web import register_clone_routes, stop_clone_for_bot
from app.channel_tool.content_stack import ContentStack, build_content_stack
from app.channel_tool.content_web import (
    archive_campaign_for_tool_channel,
    sync_active_campaigns,
)
from app.channel_tool.content_web import (
    router as content_router,
)
from app.channel_tool.portal import PortalService
from app.channel_tool.portal_bot import PortalBotRuntime
from app.channel_tool.portal_web import register_portal_routes
from app.channel_tool.posts import DEFAULT_POST_LIMIT, MAX_POST_LIMIT
from app.channel_tool.recharge import RechargeService
from app.channel_tool.seo import register_seo_routes
from app.channel_tool.service import (
    MAX_PHOTO_BYTES,
    ToolError,
    translate_exception,
)
from app.channel_tool.static_assets import (
    asset_version,
    render_page,
    versioned_asset_name,
)
from app.channel_tool.telegram_app_browser import BrowserTelegramAppService
from app.channel_tool.telegram_login import TelegramLoginService
from app.channel_tool.traffic import TrafficScheduler, TrafficService
from app.channel_tool.traffic_web import register_traffic_routes
from app.config import Settings
from app.domain.errors import NotFound, ValidationError
from app.logging import configure_logging

logger = structlog.get_logger(__name__)

COOKIE_NAME = "channel_tool_session"
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_AUTH_EXEMPT_PATHS = frozenset(
    {
        "/api/auth/status",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/telegram/start",
        "/api/auth/telegram/callback",
        "/api/auth/telegram/complete",
    }
)
_TELEGRAM_CALLBACK_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>正在登录 · adstg</title>
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="stylesheet" href="/login.css">
</head>
<body class="auth-body">
<div class="auth-bg" aria-hidden="true">
  <span class="glow-a"></span>
  <span class="glow-b"></span>
  <span class="glow-c"></span>
</div>
<main class="auth-card">
  <div class="auth-brand">
    <img src="/logo.png" alt="">
    <div>
      <strong>adstg</strong>
      <span>Telegram 增长工作台</span>
    </div>
  </div>
  <div class="auth-loader">
    <span class="ring outer"></span>
    <span class="ring"></span>
    <img src="/logo.png" alt="">
  </div>
  <h1>正在完成登录</h1>
  <p class="auth-sub">正在验证 Telegram 授权，请稍候…</p>
  <div class="auth-dots" aria-hidden="true"><i></i><i></i><i></i></div>
  <noscript><p class="auth-error">需要启用 JavaScript 才能完成 Telegram 登录。</p></noscript>
</main>
<script src="/telegram-callback.js"></script>
</body>
</html>
"""

_SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "CDN-Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob: https://t.me https://*.telesco.pe; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}


def _is_private_path(path: str) -> bool:
    """Login, portal and admin paths that must stay out of search results."""
    return (
        path == "/portal"
        or path.startswith("/portal/")
        or path == "/tgadmin"
        or path.startswith("/tgadmin/")
        or path == "/admin"
        or path.startswith("/admin/")
        or path in {"/login", "/passwd_login"}
    )


class LoginBody(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class TelegramLoginConfigBody(BaseModel):
    bot_token: str | None = Field(default=None, max_length=256)
    allowed_ids: str | None = Field(default=None, max_length=4096)
    clear_token: bool = False


class TelegramLoginCompleteBody(BaseModel):
    # Telegram returns some fields (notably id/auth_date) as JSON numbers in
    # current clients. Accept scalars and stringify before hash verification.
    data: dict[str, Any] = Field(default_factory=dict, max_length=32)


class SessionNameBody(BaseModel):
    session_name: str = Field(min_length=1, max_length=32)


class SendCodeBody(BaseModel):
    session_name: str = Field(min_length=1, max_length=32)
    phone: str = Field(min_length=6, max_length=20)
    api_id: int | None = Field(default=None, ge=1)
    api_hash: str | None = Field(default=None, max_length=128)


class VerifyCodeBody(BaseModel):
    session_name: str = Field(min_length=1, max_length=32)
    code: str = Field(min_length=1, max_length=16)


class VerifyPasswordBody(BaseModel):
    session_name: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=256)


class TelegramAppStartBody(BaseModel):
    phone: str = Field(min_length=6, max_length=32)


class TelegramAppVerifyBody(BaseModel):
    attempt_id: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=32)


class TelegramAppCancelBody(BaseModel):
    attempt_id: str = Field(min_length=1, max_length=128)


class DisconnectBody(BaseModel):
    session_name: str = Field(min_length=1, max_length=32)
    delete_session: bool = False
    force: bool = False


class CreateChannelBody(BaseModel):
    account: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=128)
    about: str = Field(default="", max_length=255)
    kind: str = Field(default="channel", pattern="^(channel|group)$")


class TransferBody(BaseModel):
    target: str = Field(min_length=1, max_length=128)
    password: str | None = Field(default=None, max_length=256)


class CheckUsernameBody(BaseModel):
    username: str = Field(min_length=1, max_length=128)


class CreateBotBody(BaseModel):
    owner_session: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=64)
    username: str = Field(min_length=5, max_length=32)


class BotTransferBody(BaseModel):
    target: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class AdsTokenBody(BaseModel):
    token: str = Field(min_length=10, max_length=4096)
    label: str = Field(default="", max_length=64)


class AdsTokenUpdateBody(BaseModel):
    token: str = Field(default="", max_length=4096)
    label: str = Field(default="", max_length=64)


class AdsResolveChannelsBody(BaseModel):
    account_id: str = Field(min_length=1, max_length=128)
    promote_url: str = Field(default="", max_length=512)
    channels: str = Field(default="", max_length=20000)


class AdsAdTitleBody(BaseModel):
    title: str = Field(min_length=1, max_length=128)


class AdsAdEditBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=128)
    text: str | None = Field(default=None, min_length=1, max_length=160)
    promote_url: str | None = Field(default=None, min_length=1, max_length=256)
    cpm: float | None = Field(default=None, gt=0)
    impression_frequency: int | None = Field(default=None, ge=1, le=4)
    pricing_scale: str = Field(default="upstream", max_length=16)


class AdsBudgetBody(BaseModel):
    amount: float = Field(gt=0)


class AIConfigBody(BaseModel):
    provider: str = Field(default="zhipu", max_length=32)
    token: str = Field(min_length=1, max_length=4096)


class AIGenerateBody(BaseModel):
    provider: str = Field(default="zhipu", max_length=32)
    target: str = Field(min_length=1, max_length=32)
    title: str = Field(default="", max_length=30)
    subtitle: str = Field(default="", max_length=60)
    theme_color: str = Field(default="auto", max_length=16)
    style: str = Field(default="", max_length=32)
    layout: str = Field(default="", max_length=32)
    extra: str = Field(default="", max_length=200)
    show_text: bool = True
    variation: int = Field(default=0, ge=0, le=1000)


class LoginRateLimiter:
    """Tiny in-memory failure limiter for the web access password."""

    def __init__(self, max_failures: int = 5, window_seconds: float = 60.0) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._max = max_failures
        self._window = window_seconds

    def allowed(self, key: str) -> bool:
        now = time.monotonic()
        bucket = self._failures[key]
        while bucket and now - bucket[0] > self._window:
            bucket.popleft()
        return len(bucket) < self._max

    def add_failure(self, key: str) -> None:
        self._failures[key].append(time.monotonic())

    def clear(self, key: str) -> None:
        self._failures.pop(key, None)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _cookie_secure(request: Request) -> bool:
    # Uvicorn trusts X-Forwarded-Proto from the local reverse proxy, so the
    # request scheme is authoritative. Using CHANNEL_TOOL_PUBLIC_URL here
    # would mark cookies Secure even during an HTTP bootstrap, making login
    # silently fail before a certificate exists.
    return request.url.scheme == "https"


def _session_store(request: Request) -> Any:
    return getattr(request.app.state.manager, "store", None)


def _session_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def _set_auth_cookie(
    request: Request, response: Response, *, actor: str = "password",
) -> str:
    token = secrets.token_urlsafe(32)
    ttl = int(request.app.state.auth_ttl_seconds)
    expires_at = int(time.time()) + ttl
    store = _session_store(request)
    if store is None:
        # No local store (e.g. a fake manager in tests): fall back to
        # in-process sessions, which still work but do not survive restarts.
        request.app.state.auth_tokens[token] = (float(expires_at), actor)
    else:
        await store.create_web_session(_session_token_hash(token), expires_at, actor=actor)
        with suppress(Exception):
            await store.delete_expired_web_sessions(int(time.time()))
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=ttl,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        path="/",
    )
    return token


async def _is_authenticated(request: Request) -> bool:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return False
    # Sessions used to live only in memory; keep honoring any token created
    # that way during a rolling upgrade.
    tokens: dict[str, tuple[float, str]] = request.app.state.auth_tokens
    expires = tokens.get(token)
    if expires is not None:
        if expires[0] < time.time():
            tokens.pop(token, None)
            return False
        request.state.admin_actor = expires[1]
        return True
    store = _session_store(request)
    if store is None:
        return False
    try:
        session = await store.get_web_session(
            _session_token_hash(token), int(time.time())
        )
    except Exception as exc:
        logger.warning(
            "web_session_lookup_failed", error_type=type(exc).__name__
        )
        return False
    if session is None:
        return False
    request.state.admin_actor = session.get("actor") or "legacy-session"
    return True


def _redact_error_text(exc: Exception) -> str:
    """Keep diagnostics useful without logging phones/api hashes/codes."""
    message = str(exc)
    message = re.sub(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b", "[bot-token]", message)
    message = re.sub(r"\+?\d[\d\s\-()]{6,}\d", "[number]", message)
    message = re.sub(r"\b[0-9a-fA-F]{32,64}\b", "[hash]", message)
    return message[:300]


def _image_media_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def _call(awaitable: Any) -> Any:
    """Await a service call and translate unexpected Telethon/network errors."""
    try:
        return await awaitable
    except ToolError:
        raise
    except Exception as exc:
        translated = translate_exception(exc)
        if translated.status >= 500 or isinstance(exc, ValueError):
            # Log only a redacted message: Telethon/RPC text may contain
            # request details, and this tool must not log phone/code/password.
            logger.warning(
                "channel_tool_service_error",
                error_type=type(exc).__name__,
                status=translated.status,
                error=_redact_error_text(exc),
            )
        raise translated from exc


def _ads_service(request: Request) -> AdsService:
    service = getattr(request.app.state, "ads_service", None)
    if service is None:
        raise ToolError(
            "ADS_UNAVAILABLE",
            "Ads 服务不可用，请确认 SQLite 数据库已初始化",
            status=503,
        )
    return service


def _ai_service(request: Request) -> Any:
    service = getattr(request.app.state, "ai_service", None)
    if service is None:
        raise ToolError(
            "AI_UNAVAILABLE",
            "AI 生图服务不可用，请确认 SQLite 数据库已初始化",
            status=503,
        )
    return service


def _log_scheduler_result(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "channel_tool_scheduler_stopped",
            error_type=type(error).__name__,
        )


async def _portal_sync_loop(portal: PortalService, interval: float) -> None:
    """Keep portal order statuses fresh without requiring a page refresh."""
    while True:
        try:
            await asyncio.sleep(interval)
            await portal.admin_sync_all()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            logger.warning(
                "portal_sync_tick_failed", error_type=type(exc).__name__
            )


async def _recharge_loop(recharge: RechargeService, interval: float) -> None:
    """Refresh the USDT rate and credit confirmed TRC20 recharges."""
    while True:
        try:
            await recharge.tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            logger.warning(
                "recharge_tick_failed", error_type=type(exc).__name__
            )
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise


def create_app(
    settings: Settings | None = None,
    manager: Any = None,
    *,
    access_password: str | None = None,
    announce: bool = False,
    enable_automation: bool = True,
    content_stack: ContentStack | None = None,
    clone_stack: CloneStack | None = None,
    ads_service: AdsService | None = None,
    ai_service: Any = None,
    telegram_apps: Any = None,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level)
    logging.getLogger("telethon").setLevel(logging.WARNING)

    if manager is None:
        manager = AccountManager(settings)

    configured_password = settings.channel_tool_password.get_secret_value().strip()
    password = access_password or configured_password
    generated_password: str | None = None
    if not password:
        password = secrets.token_urlsafe(12)
        generated_password = password

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await manager.initialize()
        await manager.start()
        stack = content_stack
        if enable_automation and stack is None:
            try:
                stack = await build_content_stack(settings, manager)
            except Exception as exc:
                logger.warning(
                    "channel_tool_content_stack_unavailable",
                    error_type=type(exc).__name__,
                )
                stack = None
        app.state.content_stack = stack

        clones = clone_stack
        if enable_automation and clones is None:
            try:
                clones = await build_clone_stack(settings)
            except Exception as exc:
                logger.warning(
                    "channel_tool_clone_stack_unavailable",
                    error_type=type(exc).__name__,
                )
                clones = None
        app.state.clone_stack = clones

        ads = ads_service
        if ads is None:
            store = getattr(manager, "store", None)
            if store is not None:
                try:
                    ads = AdsService(
                        settings,
                        store,
                        profile_resolver=getattr(
                            manager, "public_profile", None
                        ),
                    )
                except Exception as exc:
                    logger.warning(
                        "channel_tool_ads_service_unavailable",
                        error_type=type(exc).__name__,
                    )
                    ads = None
        app.state.ads_service = ads

        ai = ai_service
        if ai is None:
            store = getattr(manager, "store", None)
            if store is not None:
                try:
                    ai = AIImageService(settings, store)
                except Exception as exc:
                    logger.warning(
                        "channel_tool_ai_service_unavailable",
                        error_type=type(exc).__name__,
                    )
                    ai = None
        app.state.ai_service = ai

        traffic = None
        traffic_scheduler = None
        store = getattr(manager, "store", None)
        if store is not None:
            try:
                traffic = TrafficService(
                    store, timezone=settings.default_timezone
                )
                traffic_scheduler = TrafficScheduler(traffic)
                traffic_scheduler.start()
            except Exception as exc:
                logger.warning(
                    "channel_tool_traffic_service_unavailable",
                    error_type=type(exc).__name__,
                )
                traffic = None
                traffic_scheduler = None
        app.state.traffic_service = traffic
        app.state.traffic_scheduler = traffic_scheduler

        recharge: RechargeService | None = None
        if store is not None and settings.portal_enabled:
            try:
                recharge = RechargeService(settings, store)
            except Exception as exc:
                logger.warning(
                    "channel_tool_recharge_service_unavailable",
                    error_type=type(exc).__name__,
                )
                recharge = None
        app.state.recharge_service = recharge

        portal: PortalService | None = None
        if store is not None and settings.portal_enabled:
            try:
                portal = PortalService(
                    settings, store, ads, ai, recharge=recharge
                )
            except Exception as exc:
                logger.warning(
                    "channel_tool_portal_service_unavailable",
                    error_type=type(exc).__name__,
                )
                portal = None
        app.state.portal_service = portal

        portal_bot: PortalBotRuntime | None = None
        if store is not None and settings.portal_enabled and enable_automation:
            try:
                portal_bot = PortalBotRuntime(
                    telegram_login=app.state.telegram_login,
                    store=store,
                    settings=settings,
                    recharge=recharge,
                )
                await portal_bot.start()
            except Exception as exc:
                logger.warning(
                    "channel_tool_portal_bot_unavailable",
                    error_type=type(exc).__name__,
                )
                portal_bot = None
            if recharge is not None and portal_bot is not None:
                recharge.set_notifier(portal_bot.send_notice)
        app.state.portal_bot = portal_bot

        recharge_task: asyncio.Task[None] | None = None
        if recharge is not None and recharge.enabled and enable_automation:
            recharge_task = asyncio.create_task(
                _recharge_loop(
                    recharge, float(settings.recharge_poll_interval_seconds)
                ),
                name="portal-recharge",
            )

        portal_sync_task: asyncio.Task[None] | None = None
        if (
            portal is not None
            and enable_automation
            and settings.portal_sync_interval_seconds > 0
        ):
            portal_sync_task = asyncio.create_task(
                _portal_sync_loop(
                    portal, float(settings.portal_sync_interval_seconds)
                ),
                name="portal-order-sync",
            )

        scheduler_task: asyncio.Task[None] | None = None
        if (
            stack is not None
            and settings.admin_enable_scheduler
            and getattr(stack, "scheduler", None) is not None
        ):
            scheduler_task = asyncio.create_task(
                stack.scheduler.run_forever(),
                name="channel-tool-scheduler",
            )
            scheduler_task.add_done_callback(_log_scheduler_result)
        try:
            yield
        finally:
            if scheduler_task is not None:
                scheduler = getattr(stack, "scheduler", None)
                if scheduler is not None:
                    scheduler.request_stop()
                try:
                    await asyncio.wait_for(scheduler_task, timeout=60)
                except TimeoutError:
                    scheduler_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await scheduler_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    # The scheduler logs its own failure in the done callback.
                    pass
            if stack is not None:
                engine = getattr(stack, "engine", None)
                if engine is not None:
                    with suppress(Exception):
                        await engine.dispose()
            if clones is not None:
                clone_manager = getattr(clones, "manager", None)
                if clone_manager is not None:
                    with suppress(Exception):
                        await clone_manager.shutdown()
                clone_engine = getattr(clones, "engine", None)
                if clone_engine is not None:
                    with suppress(Exception):
                        await clone_engine.dispose()
            if ads is not None:
                closer = getattr(ads, "close", None)
                if closer is not None:
                    with suppress(Exception):
                        await closer()
            if ai is not None:
                closer = getattr(ai, "close", None)
                if closer is not None:
                    with suppress(Exception):
                        await closer()
            if traffic_scheduler is not None:
                with suppress(Exception):
                    await traffic_scheduler.shutdown()
            if traffic is not None:
                with suppress(Exception):
                    await traffic.close()
            if recharge_task is not None:
                recharge_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await recharge_task
            if recharge is not None:
                with suppress(Exception):
                    await recharge.close()
            if portal_sync_task is not None:
                portal_sync_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await portal_sync_task
            if portal_bot is not None:
                with suppress(Exception):
                    await portal_bot.stop()
            telegram_app_service = getattr(app.state, "telegram_apps", None)
            if telegram_app_service is not None:
                closer = getattr(telegram_app_service, "close", None)
                if closer is not None:
                    with suppress(Exception):
                        await closer()
            await manager.shutdown()

    app = FastAPI(
        title="AutoTgPost Channel Tool",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.manager = manager
    app.state.telegram_login = TelegramLoginService(manager, settings)
    app.state.telegram_apps = telegram_apps or BrowserTelegramAppService(
        settings, getattr(manager, "store", None)
    )
    app.state.access_password_hash = hashlib.sha256(
        password.encode("utf-8")
    ).digest()
    app.state.generated_access_password = generated_password
    # Sessions normally live in the SQLite store so they survive restarts;
    # this dict only backs the no-store fallback (e.g. fake managers in tests).
    app.state.auth_tokens = {}
    app.state.auth_ttl_seconds = settings.channel_tool_auth_ttl_hours * 3600
    app.state.login_rate_limiter = LoginRateLimiter()
    app.state.content_stack = content_stack
    app.state.clone_stack = clone_stack
    app.state.ads_service = ads_service
    app.state.ai_service = ai_service
    app.state.traffic_service = None
    app.state.traffic_scheduler = None

    @app.middleware("http")
    async def auth_and_headers(request: Request, call_next):
        path = request.url.path
        response: Response
        if (
            settings.channel_tool_require_secure_transport and request.url.scheme != "https"
            and path not in {"/health", "/healthz", "/livez", "/readyz"}
        ):
            response = PlainTextResponse("HTTPS required", status_code=403)
        elif (
            path.startswith("/api/")
            and path not in _AUTH_EXEMPT_PATHS
            and not await _is_authenticated(request)
        ):
            response = JSONResponse(
                status_code=401,
                content={
                    "ok": False,
                    "error": {
                        "code": "UNAUTHORIZED",
                        "message": "请先输入网页访问密码",
                    },
                },
            )
        else:
            response = await call_next(request)
        for key, value in _SECURITY_HEADERS.items():
            response.headers[key] = value
        if _is_private_path(path):
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        if versioned_asset_name(request.url.path):
            # /assets/<current version>/... never changes under that URL.
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable"
            )
            response.headers["CDN-Cache-Control"] = "public, max-age=31536000"
        return response

    @app.exception_handler(ToolError)
    async def handle_tool_error(_: Request, exc: ToolError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"ok": False, "error": exc.to_dict()},
        )

    @app.exception_handler(ValidationError)
    async def handle_domain_validation(_: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": {"code": "VALIDATION_ERROR", "message": str(exc)},
            },
        )

    @app.exception_handler(NotFound)
    async def handle_not_found(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={
                "ok": False,
                "error": {"code": "NOT_FOUND", "message": str(exc)},
            },
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Do not echo rejected input values (they may contain passwords/codes).
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "error": {
                    "code": "INVALID_REQUEST",
                    "message": "请求参数不合法",
                },
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "channel_tool_unhandled",
            error_type=type(exc).__name__,
            traceback="".join(traceback.format_tb(exc.__traceback__)),
        )
        return JSONResponse(
            status_code=500,
            content={
                "ok": False,
                "error": {
                    "code": "INTERNAL",
                    "message": "服务内部错误，请查看终端日志",
                },
            },
        )

    # ---- static pages -----------------------------------------------------

    register_seo_routes(app)
    app.include_router(content_router)
    register_clone_routes(app)
    register_traffic_routes(app)
    register_portal_routes(app)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "autotg-channel-tool"}

    @app.get("/version", include_in_schema=False)
    async def frontend_version() -> dict[str, Any]:
        return {"ok": True, "version": asset_version()}

    @app.get("/assets/{version}/{filename}", include_in_schema=False)
    async def versioned_asset(version: str, filename: str) -> Response:
        name = versioned_asset_name(f"/assets/{version}/{filename}")
        if name is None:
            raise HTTPException(status_code=404)
        media_type = (
            "text/css; charset=utf-8"
            if name.endswith(".css")
            else "application/javascript; charset=utf-8"
        )
        return FileResponse(_STATIC_DIR / name, media_type=media_type)

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> JSONResponse:
        checks: dict[str, bool] = {}
        store = getattr(manager, "store", None)
        ping = getattr(store, "ping", None)
        checks["sqlite"] = bool(await ping()) if ping is not None else False

        def data_dir_writable() -> bool:
            session_dir = Path(settings.channel_tool_session_dir).expanduser()
            return session_dir.is_dir() and os.access(session_dir, os.W_OK)

        checks["data_dir"] = await asyncio.to_thread(data_dir_writable)

        stack = getattr(request.app.state, "content_stack", None)
        engine = getattr(stack, "engine", None)
        if engine is not None:
            try:
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                checks["postgres"] = True
            except Exception:
                checks["postgres"] = False
        elif settings.admin_enable_scheduler:
            checks["postgres"] = False

        ready = all(checks.values())
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"ok": ready, "checks": checks},
        )

    @app.get("/", include_in_schema=False)
    async def index() -> Response:
        # Public marketing landing page.  The admin workspace lives at /tgadmin.
        return render_page(_STATIC_DIR / "landing.html", watch_version=True)

    async def serve_admin_index(request: Request) -> Response:
        if not await _is_authenticated(request):
            return RedirectResponse("/tgadmin/login", status_code=303)
        return render_page(_STATIC_DIR / "index.html")

    async def serve_admin_telegram_login(request: Request) -> Response:
        if await _is_authenticated(request):
            return RedirectResponse("/tgadmin", status_code=303)
        config = await request.app.state.telegram_login.config()
        if not config["active"]:
            return RedirectResponse("/tgadmin/passwd_login", status_code=303)
        return FileResponse(
            _STATIC_DIR / "login.html",
            media_type="text/html; charset=utf-8",
        )

    async def serve_admin_password_login(request: Request) -> Response:
        if await _is_authenticated(request):
            return RedirectResponse("/tgadmin", status_code=303)
        if not await password_login_enabled(request):
            return RedirectResponse("/tgadmin/login", status_code=303)
        return FileResponse(
            _STATIC_DIR / "passwd_login.html",
            media_type="text/html; charset=utf-8",
        )

    @app.get("/tgadmin", include_in_schema=False)
    async def admin_index(request: Request) -> Response:
        return await serve_admin_index(request)

    @app.get("/tgadmin/login", include_in_schema=False)
    async def admin_login_page(request: Request) -> Response:
        return await serve_admin_telegram_login(request)

    @app.get("/tgadmin/passwd_login", include_in_schema=False)
    async def admin_password_login_page(request: Request) -> Response:
        return await serve_admin_password_login(request)

    # Legacy /admin bookmarks redirect to the new canonical path.
    @app.get("/admin", include_in_schema=False)
    async def admin_legacy_index() -> Response:
        return RedirectResponse("/tgadmin", status_code=303)

    @app.get("/admin/login", include_in_schema=False)
    async def admin_legacy_login() -> Response:
        return RedirectResponse("/tgadmin/login", status_code=303)

    @app.get("/admin/passwd_login", include_in_schema=False)
    async def admin_legacy_password_login() -> Response:
        return RedirectResponse("/tgadmin/passwd_login", status_code=303)

    # Legacy aliases kept so old bookmarks keep working; the admin UI's
    # canonical entry points are /tgadmin, /tgadmin/login and
    # /tgadmin/passwd_login.
    @app.get("/login", include_in_schema=False)
    async def login_page(request: Request) -> Response:
        return await serve_admin_telegram_login(request)

    @app.get("/passwd_login", include_in_schema=False)
    async def password_login_page(request: Request) -> Response:
        return await serve_admin_password_login(request)

    @app.get("/app.js", include_in_schema=False)
    async def app_js() -> Response:
        return FileResponse(
            _STATIC_DIR / "app.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/login.css", include_in_schema=False)
    async def login_css() -> Response:
        return FileResponse(
            _STATIC_DIR / "login.css",
            media_type="text/css; charset=utf-8",
        )

    @app.get("/login.js", include_in_schema=False)
    async def login_js() -> Response:
        return FileResponse(
            _STATIC_DIR / "login.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/telegram-callback.js", include_in_schema=False)
    async def telegram_callback_js() -> Response:
        return FileResponse(
            _STATIC_DIR / "telegram-callback.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/style.css", include_in_schema=False)
    async def style_css() -> Response:
        return FileResponse(
            _STATIC_DIR / "style.css",
            media_type="text/css; charset=utf-8",
        )

    @app.get("/logo.png", include_in_schema=False)
    async def logo_png() -> Response:
        return FileResponse(
            _STATIC_DIR / "logo.png",
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/favicon.png", include_in_schema=False)
    async def favicon_png() -> Response:
        return FileResponse(
            _STATIC_DIR / "favicon.png",
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(status_code=204)

    # ---- web auth ---------------------------------------------------------

    async def password_login_enabled(request: Request) -> bool:
        if request.app.state.settings.channel_tool_password_login_always:
            return True
        login_config = await request.app.state.telegram_login.config()
        return not login_config["active"]

    @app.get("/api/auth/status")
    async def auth_status(request: Request) -> dict[str, Any]:
        login = request.app.state.telegram_login
        login_config = await login.config()
        login_config.pop("allowed_ids", None)
        password_login = (
            request.app.state.settings.channel_tool_password_login_always
            or not login_config["active"]
        )
        return {
            "ok": True,
            "data": {
                "authenticated": await _is_authenticated(request),
                "telegram_login": login_config,
                "password_login": password_login,
            },
        }

    @app.get("/api/auth/telegram/config")
    async def telegram_login_config(request: Request) -> dict[str, Any]:
        data = await request.app.state.telegram_login.config()
        return {"ok": True, "data": data}

    @app.post("/api/auth/telegram/config")
    async def set_telegram_login_config(
        request: Request, body: TelegramLoginConfigBody
    ) -> dict[str, Any]:
        data = await request.app.state.telegram_login.set_config(
            bot_token=body.bot_token,
            allowed_ids=body.allowed_ids,
            clear_token=body.clear_token,
        )
        portal_bot = getattr(request.app.state, "portal_bot", None)
        if portal_bot is not None:
            await portal_bot.reload()
        return {"ok": True, "data": data}

    @app.get("/api/auth/telegram/start")
    async def telegram_login_start(request: Request) -> Response:
        try:
            return await request.app.state.telegram_login.start_response(
                request, "/api/auth/telegram/callback"
            )
        except ToolError as exc:
            return RedirectResponse(
                f"/tgadmin/login?telegram_error={exc.code}", status_code=303
            )

    @app.get("/api/auth/telegram/callback")
    async def telegram_login_callback(request: Request) -> Response:
        # Telegram's OAuth page returns the signed payload in the URL fragment
        # (#tgAuthResult=...), which never reaches the server. The static page
        # decodes it and POSTs it to /complete. Query parameters are also
        # accepted for widget-style redirects.
        query = dict(request.query_params)
        query.pop("state", None)
        if not query.get("hash"):
            return HTMLResponse(_TELEGRAM_CALLBACK_HTML)
        try:
            user = await request.app.state.telegram_login.complete_browser_login(request, query)
        except ToolError as exc:
            return RedirectResponse(
                f"/tgadmin/login?telegram_error={exc.code}", status_code=303
            )
        response = RedirectResponse("/tgadmin", status_code=303)
        await _set_auth_cookie(request, response, actor=f"telegram:{user['id']}")
        logger.info(
            "web_telegram_login",
            tg_user_id=user["id"],
            username=user.get("username") or "",
        )
        return response

    @app.post("/api/auth/telegram/complete")
    async def telegram_login_complete(
        request: Request, body: TelegramLoginCompleteBody
    ) -> Response:
        if len(body.data) > 32:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram 登录返回的数据不合法",
                status=400,
            )
        data: dict[str, str] = {}
        for key, value in body.data.items():
            if not isinstance(value, (str, int, float)):
                raise ToolError(
                    "TELEGRAM_LOGIN_INVALID",
                    "Telegram 登录返回的数据不合法",
                    status=400,
                )
            text = str(value)
            if len(key) > 64 or len(text) > 4096:
                raise ToolError(
                    "TELEGRAM_LOGIN_INVALID",
                    "Telegram 登录返回的数据不合法",
                    status=400,
                )
            data[str(key)] = text
        user = await request.app.state.telegram_login.complete_browser_login(request, data)
        response = JSONResponse({"ok": True, "data": {"id": user["id"]}})
        await _set_auth_cookie(request, response, actor=f"telegram:{user['id']}")
        logger.info(
            "web_telegram_login",
            tg_user_id=user["id"],
            username=user.get("username") or "",
        )
        return response

    @app.post("/api/auth/login")
    async def auth_login(request: Request, body: LoginBody) -> JSONResponse:
        if not await password_login_enabled(request):
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error": {
                        "code": "PASSWORD_LOGIN_DISABLED",
                        "message": "已启用 Telegram 授权登录，请使用 Telegram 登录",
                    },
                },
            )
        client_key = _client_key(request)
        limiter: LoginRateLimiter = request.app.state.login_rate_limiter
        if not limiter.allowed(client_key):
            return JSONResponse(
                status_code=429,
                content={
                    "ok": False,
                    "error": {
                        "code": "RATE_LIMITED",
                        "message": "尝试次数过多，请稍后再试",
                        "wait_seconds": 60,
                    },
                },
            )
        expected = request.app.state.access_password_hash
        actual = hashlib.sha256(body.password.encode("utf-8")).digest()
        if not hmac.compare_digest(expected, actual):
            limiter.add_failure(client_key)
            return JSONResponse(
                status_code=401,
                content={
                    "ok": False,
                    "error": {
                        "code": "INVALID_PASSWORD",
                        "message": "访问密码错误",
                    },
                },
            )
        limiter.clear(client_key)
        response = JSONResponse(
            content={"ok": True, "data": {"authenticated": True}}
        )
        await _set_auth_cookie(request, response)
        return response

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request) -> JSONResponse:
        token = request.cookies.get(COOKIE_NAME)
        if token:
            request.app.state.auth_tokens.pop(token, None)
            store = _session_store(request)
            if store is not None:
                with suppress(Exception):
                    await store.delete_web_session(_session_token_hash(token))
        response = JSONResponse(
            content={"ok": True, "data": {"authenticated": False}}
        )
        response.delete_cookie(COOKIE_NAME, path="/")
        return response

    # ---- accounts ---------------------------------------------------------

    @app.get("/api/accounts")
    async def accounts(request: Request) -> dict[str, Any]:
        data = await _call(request.app.state.manager.account_statuses())
        return {"ok": True, "data": data}

    @app.post("/api/accounts/send_code")
    async def send_code(request: Request, body: SendCodeBody) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.send_code(
                body.session_name,
                body.phone,
                body.api_id,
                body.api_hash,
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/accounts/verify_code")
    async def verify_code(request: Request, body: VerifyCodeBody) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.verify_code(body.session_name, body.code)
        )
        return {"ok": True, "data": data}

    @app.post("/api/accounts/verify_password")
    async def verify_password(
        request: Request, body: VerifyPasswordBody
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.verify_password(
                body.session_name, body.password
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/accounts/connect")
    async def connect_account(
        request: Request, body: SessionNameBody
    ) -> dict[str, Any]:
        data = await _call(request.app.state.manager.connect(body.session_name))
        return {"ok": True, "data": data}

    @app.post("/api/accounts/disconnect")
    async def disconnect_account(
        request: Request, body: DisconnectBody
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.disconnect(
                body.session_name,
                delete_session=body.delete_session,
                force=body.force,
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/accounts/sync")
    async def sync_accounts(request: Request) -> dict[str, Any]:
        data = await _call(request.app.state.manager.sync_all())
        stack = getattr(request.app.state, "content_stack", None)
        if stack is not None:
            try:
                await sync_active_campaigns(stack)
            except Exception as exc:  # noqa: BLE001 - sync data already saved
                logger.warning(
                    "channel_tool_campaign_sync_after_channel_sync_failed",
                    error_type=type(exc).__name__,
                )
        return {"ok": True, "data": data}

    # ---- Telegram API apps ------------------------------------------------

    @app.post("/api/telegram-apps/start")
    async def start_telegram_app(
        request: Request, body: TelegramAppStartBody
    ) -> dict[str, Any]:
        data = await request.app.state.telegram_apps.start(body.phone)
        return {"ok": True, "data": data}

    @app.post("/api/telegram-apps/verify")
    async def verify_telegram_app(
        request: Request, body: TelegramAppVerifyBody
    ) -> dict[str, Any]:
        data = await request.app.state.telegram_apps.verify(
            body.attempt_id, body.code
        )
        return {"ok": True, "data": data}

    @app.post("/api/telegram-apps/cancel")
    async def cancel_telegram_app(
        request: Request, body: TelegramAppCancelBody
    ) -> dict[str, Any]:
        cancel = getattr(request.app.state.telegram_apps, "cancel", None)
        cancelled = False
        if callable(cancel):
            cancelled = bool(await cancel(body.attempt_id))
        return {"ok": True, "data": {"cancelled": cancelled}}

    @app.get("/api/telegram-apps/status")
    async def telegram_app_status(
        request: Request,
        attempt_id: str = Query(min_length=1, max_length=128),
    ) -> dict[str, Any]:
        status_fn = getattr(request.app.state.telegram_apps, "status", None)
        data = None
        if callable(status_fn):
            data = await status_fn(attempt_id)
        return {
            "ok": True,
            "data": data or {"phase": "expired"},
        }

    # ---- channels ---------------------------------------------------------

    @app.get("/api/channels")
    async def list_channels(
        request: Request, account: str | None = None
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.list_channels(account=account)
        )
        return {"ok": True, "data": {"channels": data}}

    @app.get("/api/channels/{channel_id}")
    async def channel_detail(
        request: Request, channel_id: int
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.channel_detail(channel_id)
        )
        return {"ok": True, "data": data}

    @app.get("/api/channels/{channel_id}/about")
    async def channel_about(
        request: Request, channel_id: int
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.channel_about(channel_id)
        )
        return {"ok": True, "data": data}

    @app.get("/api/channels/{channel_id}/photo")
    async def channel_photo(
        request: Request, channel_id: int
    ) -> Response:
        data = await _call(
            request.app.state.manager.channel_photo(channel_id)
        )
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            media_type = "image/png"
        elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            media_type = "image/webp"
        else:
            media_type = "image/jpeg"
        return Response(content=data, media_type=media_type)

    @app.post("/api/channels/{channel_id}/refresh")
    async def refresh_channel(
        request: Request, channel_id: int
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.refresh_channel(channel_id)
        )
        return {"ok": True, "data": data}

    @app.get("/api/channels/{channel_id}/posts")
    async def channel_posts(
        request: Request,
        channel_id: int,
        limit: Annotated[
            int, Query(ge=1, le=MAX_POST_LIMIT)
        ] = DEFAULT_POST_LIMIT,
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.channel_posts(channel_id, limit=limit)
        )
        traffic = getattr(request.app.state, "traffic_service", None)
        posts = data.get("posts") if isinstance(data, dict) else None
        if traffic is not None and isinstance(posts, list) and posts:
            channel = data.get("channel") or {}
            try:
                totals = await _call(
                    traffic.post_quantities(
                        channel_id=channel.get("id") or channel_id,
                        username=channel.get("username"),
                        posts=posts,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - keep posts readable
                logger.warning(
                    "channel_posts_traffic_quantities_failed",
                    error_type=type(exc).__name__,
                )
                totals = {}
            for post in posts:
                try:
                    post_id = int(post.get("id") or 0)
                except (TypeError, ValueError, AttributeError):
                    post_id = 0
                post["traffic_quantity"] = int(totals.get(post_id, 0))
        return {"ok": True, "data": data}

    @app.get("/api/channels/{channel_id}/posts/{message_id}/thumb")
    async def channel_post_thumb(
        request: Request, channel_id: int, message_id: int
    ) -> Response:
        data = await _call(
            request.app.state.manager.channel_post_thumb(
                channel_id, message_id
            )
        )
        return Response(
            content=data, media_type=_image_media_type(data) or "image/jpeg"
        )

    @app.post("/api/channels/{channel_id}/check_username")
    async def check_channel_username(
        request: Request,
        channel_id: int,
        body: CheckUsernameBody,
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.check_channel_username(
                channel_id, body.username
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/channels/create")
    async def create_channel(
        request: Request, body: CreateChannelBody
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.create_channel(
                body.account, body.title, body.about, body.kind
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/channels/{channel_id}/edit")
    async def edit_channel(
        request: Request,
        channel_id: int,
        title: Annotated[str | None, Form()] = None,
        about: Annotated[str | None, Form()] = None,
        username: Annotated[str | None, Form()] = None,
        photo: Annotated[UploadFile | None, File()] = None,
    ) -> dict[str, Any]:
        photo_data: bytes | None = None
        photo_name: str | None = None
        if photo is not None:
            photo_data = await photo.read(MAX_PHOTO_BYTES + 1)
            photo_name = photo.filename
        data = await _call(
            request.app.state.manager.edit_channel(
                channel_id,
                title=title,
                about=about,
                username=username,
                photo_data=photo_data,
                photo_name=photo_name,
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/channels/{channel_id}/transfer")
    async def transfer_channel(
        request: Request, channel_id: int, body: TransferBody
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.transfer_channel(
                channel_id, body.target, body.password
            )
        )
        stack = getattr(request.app.state, "content_stack", None)
        if stack is not None:
            try:
                await archive_campaign_for_tool_channel(stack, channel_id)
            except Exception as exc:  # noqa: BLE001 - transfer succeeded
                logger.warning(
                    "channel_tool_campaign_archive_after_transfer_failed",
                    channel_id=channel_id,
                    error_type=type(exc).__name__,
                )
        return {"ok": True, "data": data}

    # ---- managed bots -----------------------------------------------------

    @app.get("/api/bots")
    async def list_bots(request: Request) -> dict[str, Any]:
        data = await _call(request.app.state.manager.list_bots())
        return {"ok": True, "data": {"bots": data}}

    @app.post("/api/bots/sync")
    async def sync_bots(request: Request) -> dict[str, Any]:
        data = await _call(request.app.state.manager.sync_bots())
        return {"ok": True, "data": data}

    @app.post("/api/bots")
    async def create_bot(
        request: Request,
        body: CreateBotBody,
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.create_bot(
                body.owner_session, body.name, body.username
            )
        )
        return {"ok": True, "data": data}

    @app.get("/api/bots/{bot_id}")
    async def bot_detail(request: Request, bot_id: int) -> dict[str, Any]:
        data = await _call(request.app.state.manager.bot_detail(bot_id))
        return {"ok": True, "data": data}

    @app.post("/api/bots/{bot_id}/refresh")
    async def refresh_bot(request: Request, bot_id: int) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.refresh_bot(bot_id)
        )
        return {"ok": True, "data": data}

    @app.post("/api/bots/{bot_id}/edit")
    async def edit_bot(
        request: Request,
        bot_id: int,
        name: Annotated[str | None, Form()] = None,
        description: Annotated[str | None, Form()] = None,
        short_description: Annotated[str | None, Form()] = None,
        photo: Annotated[UploadFile | None, File()] = None,
    ) -> dict[str, Any]:
        photo_data: bytes | None = None
        if photo is not None:
            photo_data = await photo.read(MAX_PHOTO_BYTES + 1)
        data = await _call(
            request.app.state.manager.update_bot(
                bot_id,
                name=name,
                description=description,
                short_description=short_description,
                photo_data=photo_data,
            )
        )
        return {"ok": True, "data": data}

    @app.get("/api/bots/{bot_id}/token")
    async def reveal_bot_token(request: Request, bot_id: int) -> dict[str, Any]:
        token = await _call(
            request.app.state.manager.reveal_bot_token(bot_id)
        )
        return {"ok": True, "data": {"token": token}}

    @app.post("/api/bots/{bot_id}/regenerate_token")
    async def regenerate_bot_token(
        request: Request, bot_id: int
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.regenerate_bot_token(bot_id)
        )
        return {"ok": True, "data": data}

    @app.post("/api/bots/{bot_id}/transfer")
    async def transfer_bot(
        request: Request,
        bot_id: int,
        body: BotTransferBody,
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.transfer_bot(
                bot_id, body.target, body.password
            )
        )
        username = str(
            (data.get("bot") or {}).get("username") or ""
        ).strip()
        clones = getattr(request.app.state, "clone_stack", None)
        if clones is not None and username:
            try:
                await stop_clone_for_bot(clones, username)
            except Exception as exc:  # noqa: BLE001 - transfer already succeeded
                logger.warning(
                    "channel_tool_clone_stop_after_transfer_failed",
                    bot_username=username,
                    error_type=type(exc).__name__,
                )
        return {"ok": True, "data": data}

    @app.get("/api/bots/{bot_id}/photo")
    async def bot_photo(request: Request, bot_id: int) -> Response:
        data = await _call(
            request.app.state.manager.bot_photo(bot_id)
        )
        return Response(
            content=data,
            media_type=_image_media_type(data) or "application/octet-stream",
        )

    @app.get("/api/bots/{bot_id}/description_photo")
    async def bot_description_photo(
        request: Request, bot_id: int
    ) -> Response:
        data = await _call(
            request.app.state.manager.bot_description_picture(bot_id)
        )
        return Response(
            content=data,
            media_type=_image_media_type(data) or "application/octet-stream",
        )

    @app.post("/api/bots/{bot_id}/description_photo")
    async def set_bot_description_photo(
        request: Request,
        bot_id: int,
        photo: Annotated[UploadFile, File()],
    ) -> dict[str, Any]:
        photo_data = await photo.read(MAX_PHOTO_BYTES + 1)
        data = await _call(
            request.app.state.manager.set_bot_description_picture(
                bot_id, photo_data
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/bots/{bot_id}/description_photo/clear")
    async def clear_bot_description_photo(
        request: Request, bot_id: int
    ) -> dict[str, Any]:
        data = await _call(
            request.app.state.manager.clear_bot_description_picture(bot_id)
        )
        return {"ok": True, "data": data}

    # ---- Telegram Ads ----------------------------------------------------

    @app.get("/api/ads/tokens")
    async def list_ads_tokens(request: Request) -> dict[str, Any]:
        data = await _call(_ads_service(request).list_tokens())
        return {"ok": True, "data": {"tokens": data}}

    @app.post("/api/ads/tokens")
    async def add_ads_token(
        request: Request, body: AdsTokenBody
    ) -> dict[str, Any]:
        data = await _call(
            _ads_service(request).add_token(body.token, body.label)
        )
        return {"ok": True, "data": data}

    @app.put("/api/ads/tokens/{token_id}")
    async def update_ads_token(
        request: Request, token_id: int, body: AdsTokenUpdateBody
    ) -> dict[str, Any]:
        data = await _call(
            _ads_service(request).update_token(
                token_id, body.token, body.label
            )
        )
        return {"ok": True, "data": data}

    @app.delete("/api/ads/tokens/{token_id}")
    async def delete_ads_token(
        request: Request, token_id: int
    ) -> dict[str, Any]:
        await _call(_ads_service(request).delete_token(token_id))
        return {"ok": True, "data": {"deleted": True}}

    @app.get("/api/ai/config")
    async def ai_config(request: Request) -> dict[str, Any]:
        data = await _call(_ai_service(request).config())
        return {"ok": True, "data": data}

    @app.post("/api/ai/config")
    async def save_ai_config(
        request: Request, body: AIConfigBody
    ) -> dict[str, Any]:
        data = await _call(
            _ai_service(request).save_token(body.provider, body.token)
        )
        return {"ok": True, "data": data}

    @app.delete("/api/ai/config")
    async def clear_ai_config(
        request: Request, provider: str = "zhipu"
    ) -> dict[str, Any]:
        data = await _call(_ai_service(request).clear_token(provider))
        return {"ok": True, "data": data}

    @app.post("/api/ai/generate")
    async def generate_ai_image(
        request: Request, body: AIGenerateBody
    ) -> dict[str, Any]:
        data = await _call(
            _ai_service(request).generate(
                provider=body.provider,
                target=body.target,
                title=body.title,
                subtitle=body.subtitle,
                theme_color=body.theme_color,
                style=body.style,
                layout=body.layout,
                extra=body.extra,
                show_text=body.show_text,
                variation=body.variation,
            )
        )
        return {"ok": True, "data": data}

    @app.get("/api/ads/overview")
    async def ads_overview(
        request: Request,
        refresh: bool = False,
        accounts: str | None = None,
    ) -> dict[str, Any]:
        account_ids = (
            {item.strip() for item in accounts.split(",") if item.strip()}
            if accounts
            else None
        )
        data = await _call(
            _ads_service(request).overview(
                force=refresh,
                account_ids=account_ids,
            )
        )
        portal = getattr(request.app.state, "portal_service", None)
        if portal is not None:
            transfers = await portal.admin_transfer_index()
            for ad in data.get("ads", []):
                info = transfers.get(
                    (
                        str(ad.get("account_id") or ""),
                        int(ad.get("ad_id") or 0),
                    )
                )
                if info is None:
                    continue
                ad["transferred"] = True
                ad["transferred_order_id"] = info.get("id")
                ad["transferred_user"] = (
                    info.get("owner_username")
                    or info.get("owner_tg_user_id")
                    or ""
                )
                ad["transferred_at"] = info.get("transferred_at")
        return {"ok": True, "data": data}

    @app.post("/api/ads/channels/resolve")
    async def ads_resolve_channels(
        request: Request, body: AdsResolveChannelsBody
    ) -> dict[str, Any]:
        data = await _call(
            _ads_service(request).resolve_channels(
                body.account_id,
                promote_url=body.promote_url,
                channel_links=body.channels,
            )
        )
        return {"ok": True, "data": data}

    @app.get("/api/ads/channel_photo")
    async def ads_channel_photo(
        request: Request,
        url: Annotated[str, Query(max_length=512)],
    ) -> Response:
        data, media_type = await _call(
            _ads_service(request).fetch_channel_photo(url)
        )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/api/ads/ad_photo")
    async def ads_ad_photo(
        request: Request,
        url: Annotated[str, Query(max_length=2048)],
    ) -> Response:
        data, media_type = await _call(
            _ads_service(request).fetch_ad_photo(url)
        )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    async def _ensure_ad_not_transferred(
        request: Request, account_id: str, ad_id: int
    ) -> None:
        portal = getattr(request.app.state, "portal_service", None)
        if portal is None:
            return
        order = await portal.admin_transferred_order(account_id, int(ad_id))
        if order is not None:
            raise ToolError(
                "ADS_TRANSFERRED",
                "该广告已转让给用户，请先在用户中心收回",
                status=409,
            )

    async def _ads_action(
        request: Request, account_id: str, ad_id: int, action: str
    ) -> dict[str, Any]:
        await _ensure_ad_not_transferred(request, account_id, ad_id)
        data = await _call(
            _ads_service(request).ad_action(account_id, ad_id, action)
        )
        return {"ok": True, "data": data}

    @app.post("/api/ads/accounts/{account_id}/ads")
    async def ads_create(
        request: Request,
        account_id: str,
        title: Annotated[str, Form()],
        text: Annotated[str, Form()],
        promote_url: Annotated[str, Form()],
        cpm: Annotated[float, Form()],
        initial_budget: Annotated[float, Form()],
        channels: Annotated[str, Form()],
        show_userpic: Annotated[bool, Form()] = False,
        impression_frequency: Annotated[int | None, Form()] = None,
        is_paused: Annotated[bool, Form()] = False,
        submit_for_review: Annotated[bool, Form()] = True,
        pricing_scale: Annotated[str, Form()] = "upstream",
        photo: Annotated[UploadFile | None, File()] = None,
    ) -> dict[str, Any]:
        photo_data = (
            await photo.read(MAX_PHOTO_BYTES + 1)
            if photo is not None
            else None
        )
        if pricing_scale == "user":
            factor = float(settings.portal_order_factor)
            if factor <= 0:
                factor = 1.0
            cpm *= factor
            initial_budget = initial_budget * float(factor)
        data = await _call(
            _ads_service(request).create_ad(
                account_id,
                title=title,
                text=text,
                promote_url=promote_url,
                cpm=cpm,
                initial_budget=initial_budget,
                channel_links=channels,
                photo_data=photo_data,
                show_userpic=show_userpic,
                impression_frequency=impression_frequency,
                is_paused=is_paused,
                submit_for_review=submit_for_review,
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/ads/accounts/{account_id}/ads/{ad_id}/pause")
    async def ads_pause(
        request: Request, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        return await _ads_action(request, account_id, ad_id, "pause")

    @app.post("/api/ads/accounts/{account_id}/ads/{ad_id}/resume")
    async def ads_resume(
        request: Request, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        return await _ads_action(request, account_id, ad_id, "resume")

    @app.post("/api/ads/accounts/{account_id}/ads/{ad_id}/submit_review")
    async def ads_submit_review(
        request: Request, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        return await _ads_action(request, account_id, ad_id, "submit_review")

    @app.post("/api/ads/accounts/{account_id}/ads/{ad_id}/delete")
    async def ads_delete(
        request: Request, account_id: str, ad_id: int
    ) -> dict[str, Any]:
        await _ensure_ad_not_transferred(request, account_id, ad_id)
        portal = getattr(request.app.state, "portal_service", None)
        if portal is not None:
            order_id = await portal.admin_paid_order_id(account_id, ad_id)
            if order_id is not None:
                raise ToolError(
                    "ADS_PORTAL_ORDER", f"请从关联投流订单 #{order_id} 发起删除和退款", status=409,
                )
        data = await _call(
            _ads_service(request).delete_ad(account_id, ad_id)
        )
        return {"ok": True, "data": data}

    @app.post("/api/ads/accounts/{account_id}/ads/{ad_id}/title")
    async def ads_edit_title(
        request: Request,
        account_id: str,
        ad_id: int,
        body: AdsAdTitleBody,
    ) -> dict[str, Any]:
        await _ensure_ad_not_transferred(request, account_id, ad_id)
        data = await _call(
            _ads_service(request).edit_ad_title(
                account_id, ad_id, body.title
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/ads/accounts/{account_id}/ads/{ad_id}/edit")
    async def ads_edit(
        request: Request,
        account_id: str,
        ad_id: int,
        body: AdsAdEditBody,
    ) -> dict[str, Any]:
        await _ensure_ad_not_transferred(request, account_id, ad_id)
        cpm = body.cpm
        if cpm is not None and body.pricing_scale == "user":
            factor = float(settings.portal_order_factor)
            if factor <= 0:
                factor = 1.0
            cpm *= factor
        data = await _call(
            _ads_service(request).edit_ad(
                account_id,
                ad_id,
                title=body.title,
                text=body.text,
                promote_url=body.promote_url,
                cpm=cpm,
                impression_frequency=body.impression_frequency,
            )
        )
        return {"ok": True, "data": data}

    @app.post("/api/ads/accounts/{account_id}/ads/{ad_id}/budget")
    async def ads_add_budget(
        request: Request,
        account_id: str,
        ad_id: int,
        body: AdsBudgetBody,
    ) -> dict[str, Any]:
        await _ensure_ad_not_transferred(request, account_id, ad_id)
        portal = getattr(request.app.state, "portal_service", None)
        if portal is not None:
            order_id = await portal.admin_paid_order_id(account_id, ad_id)
            if order_id is not None:
                raise ToolError(
                    "ADS_PORTAL_ORDER", f"请从关联投流订单 #{order_id} 追加预算", status=409,
                )
        data = await _call(
            _ads_service(request).increase_ad_budget(
                account_id,
                ad_id,
                body.amount,
                idempotency_key=secrets.token_hex(16),
            )
        )
        return {"ok": True, "data": data}

    if announce and generated_password:
        print(f"网页访问密码（本次运行随机生成）：{generated_password}")
        print("如需固定密码，请设置 CHANNEL_TOOL_PASSWORD。")

    return app
