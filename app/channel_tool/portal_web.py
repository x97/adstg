"""Web routes for the landing page and the TG流量引擎 user portal."""

from __future__ import annotations

import hashlib
import secrets
import time
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from pydantic import BaseModel, Field

from app.channel_tool.portal import PortalService
from app.channel_tool.service import ToolError
from app.channel_tool.static_assets import render_page
from app.channel_tool.store import ChannelStore

_STATIC_DIR = Path(__file__).resolve().parent / "static"
PORTAL_COOKIE_NAME = "tg_portal_session"
_MAX_PHOTO_BYTES = 5 * 1024 * 1024 + 1

_PORTAL_CALLBACK_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport"
  content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="robots" content="noindex">
<title>正在登录 · TG流量引擎</title>
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="stylesheet" href="/portal.css">
</head>
<body class="portal-auth-body">
<main class="portal-auth-card">
  <div class="portal-brand">
    <span class="portal-brand-mark" aria-hidden="true">✦</span>
    <span class="portal-brand-text"><strong>TG流量引擎</strong>
      <small>adstg.org · Telegram Ads 增长平台</small></span>
  </div>
  <div class="portal-auth-orb" aria-hidden="true"></div>
  <h1>正在完成 Telegram 登录</h1>
  <p class="portal-muted">正在验证授权，请稍候…</p>
  <noscript><p class="portal-error">需要启用 JavaScript 才能完成登录。</p></noscript>
</main>
<script src="/portal-callback.js"></script>
</body>
</html>
"""


class PortalWebAppAuthBody(BaseModel):
    init_data: str = Field(min_length=1, max_length=8192)


class PortalAIGenerateBody(BaseModel):
    title: str = Field(default="", max_length=30)
    subtitle: str = Field(default="", max_length=60)
    style: str = Field(default="tech", max_length=32)
    theme_color: str = Field(default="auto", max_length=16)
    layout: str = Field(default="left", max_length=16)
    scene: str = Field(default="", max_length=32)
    variation: int = Field(default=0, ge=0, le=1000)


class PortalOrderEditBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=128)
    text: str | None = Field(default=None, min_length=1, max_length=160)
    cpm: str | None = Field(default=None, max_length=32)
    impression_frequency: int | None = Field(default=None, ge=1, le=4)
    link_id: int | None = Field(default=None, gt=0)


class PortalOrderCopyBody(BaseModel):
    link_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=128)
    cpm: str = Field(min_length=1, max_length=32)
    budget: str = Field(min_length=1, max_length=32)
    target_type: str = Field(default="channels", max_length=16)
    target_config: str = Field(default="{}", max_length=20000)
    target_channels: str = Field(default="", max_length=20000)
    impression_frequency: int | None = Field(default=None, ge=1, le=4)
    is_paused: bool = False
    request_key: str | None = Field(None, min_length=16, max_length=64)


class PortalOrderBudgetBody(BaseModel):
    budget: str = Field(min_length=1, max_length=32)


class PortalRechargeBody(BaseModel):
    amount_usdt: str = Field(min_length=1, max_length=32)


class PortalLinkBody(BaseModel):
    url: str = Field(min_length=1, max_length=512)


class PortalTargetsBody(BaseModel):
    targets: str = Field(min_length=1, max_length=20000)
    for_excluding: bool = False
    kind: str = Field(default="channels", max_length=16)


class AdminBalanceBody(BaseModel):
    amount: str = Field(min_length=1, max_length=32)
    note: str = Field(default="", max_length=500)


class AdminOrderReconcileBody(BaseModel):
    action: Literal[
        "budget_applied", "budget_rejected", "attach_ad", "refund_creation",
        "close_deleted", "retry_withdrawal", "resume_deletion",
    ]
    note: str = Field(min_length=4, max_length=500)
    ad_id: int | None = Field(None, gt=0)
    returned_budget: str | None = Field(None, min_length=1, max_length=32)


class AdminLinksBody(BaseModel):
    link_ids: list[int] = Field(default_factory=list, max_length=500)


class AdminLinkBody(BaseModel):
    title: str = Field(default="", max_length=120)
    url: str = Field(default="", max_length=512)
    kind: str = Field(default="channel", max_length=16)
    description: str = Field(default="", max_length=500)
    target_channels: str = Field(default="", max_length=20000)
    is_active: bool = True


class AdminLinkParseBody(BaseModel):
    url: str = Field(min_length=1, max_length=512)


class AdminAssignLinkBody(BaseModel):
    url: str = Field(min_length=1, max_length=512)
    description: str = Field(default="", max_length=500)


class AdminBlockBody(BaseModel):
    blocked: bool = True


class AdminShareBody(BaseModel):
    account_id: str = Field(min_length=1, max_length=128)
    ad_id: int = Field(gt=0)
    user_id: int = Field(gt=0)
    note: str = Field(default="", max_length=500)


class AdminTransferBody(AdminShareBody):
    pass


def _store(request: Request) -> ChannelStore:
    store = getattr(request.app.state.manager, "store", None)
    if store is None:
        raise ToolError(
            "PORTAL_UNAVAILABLE",
            "用户中心数据库尚未初始化",
            status=503,
        )
    return store


def _service(request: Request) -> PortalService:
    service = getattr(request.app.state, "portal_service", None)
    if service is None:
        raise ToolError(
            "PORTAL_UNAVAILABLE",
            "用户中心服务不可用",
            status=503,
        )
    return service


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _cookie_secure(request: Request) -> bool:
    return request.url.scheme == "https"


async def _portal_user(request: Request) -> dict[str, Any]:
    cached = getattr(request.state, "portal_user", None)
    if isinstance(cached, dict):
        return cached
    token = request.cookies.get(PORTAL_COOKIE_NAME)
    if not token:
        raise ToolError(
            "PORTAL_UNAUTHORIZED", "请先使用 Telegram 登录", status=401
        )
    store = _store(request)
    session = await store.get_portal_session(_token_hash(token), int(time.time()))
    if session is None:
        raise ToolError(
            "PORTAL_UNAUTHORIZED", "登录已过期，请重新登录", status=401
        )
    user = await store.get_portal_user(int(session["user_id"]))
    if user is None:
        raise ToolError("PORTAL_UNAUTHORIZED", "用户不存在", status=401)
    if user.get("is_blocked"):
        raise ToolError(
            "PORTAL_USER_BLOCKED", "该账号已被停用，请联系管理员", status=403
        )
    request.state.portal_user = user
    return user


async def _optional_portal_user(request: Request) -> dict[str, Any] | None:
    try:
        return await _portal_user(request)
    except ToolError:
        return None


async def _set_portal_session(
    request: Request, response: Response, user: dict[str, Any]
) -> None:
    token = secrets.token_urlsafe(32)
    ttl = int(request.app.state.settings.portal_session_ttl_days) * 86400
    expires_at = int(time.time()) + ttl
    store = _store(request)
    await store.create_portal_session(
        _token_hash(token), int(user["id"]), expires_at
    )
    try:
        await store.delete_expired_portal_sessions(int(time.time()))
    except Exception:  # noqa: BLE001 - cleanup is best effort
        pass
    response.set_cookie(
        PORTAL_COOKIE_NAME,
        token,
        max_age=ttl,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        path="/",
    )


def _portal_stats(user: dict[str, Any]) -> dict[str, Any]:
    return PortalService.public_user(user)


async def _logged_in_user(
    request: Request,
) -> dict[str, Any]:
    return await _portal_user(request)


def _financial_actor(request: Request) -> str:
    actor = str(request.state.admin_actor)
    if (
        request.app.state.settings.channel_tool_require_secure_transport
        and not actor.startswith("telegram:")
    ):
        raise ToolError(
            "ADMIN_IDENTITY_REQUIRED", "请使用管理员 Telegram 账号登录后处理资金", status=403,
        )
    return actor


def register_portal_routes(app: FastAPI) -> None:
    # ---- public pages ----------------------------------------------------

    @app.get("/portal/login", include_in_schema=False)
    async def portal_login_page(request: Request) -> Response:
        if await _optional_portal_user(request) is not None:
            return RedirectResponse("/portal", status_code=303)
        if not getattr(request.app.state, "portal_service", None):
            return HTMLResponse(
                "<h1>用户中心暂未启用</h1>", status_code=503
            )
        return render_page(_STATIC_DIR / "portal_login.html")

    @app.get("/portal", include_in_schema=False)
    async def portal_home(request: Request) -> Response:
        if await _optional_portal_user(request) is None:
            # Serve the login page directly at the Mini App URL.  A redirect
            # to /portal/login can drop the WebApp hash/state on some clients,
            # which makes initData unavailable and breaks direct login.
            if not getattr(request.app.state, "portal_service", None):
                return HTMLResponse(
                    "<h1>用户中心暂未启用</h1>", status_code=503
                )
            return render_page(_STATIC_DIR / "portal_login.html")
        return render_page(_STATIC_DIR / "portal.html")

    @app.get("/portal.css", include_in_schema=False)
    async def portal_css() -> Response:
        return FileResponse(
            _STATIC_DIR / "portal.css",
            media_type="text/css; charset=utf-8",
        )

    @app.get("/portal.js", include_in_schema=False)
    async def portal_js() -> Response:
        return FileResponse(
            _STATIC_DIR / "portal.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/portal-login.js", include_in_schema=False)
    async def portal_login_js() -> Response:
        return FileResponse(
            _STATIC_DIR / "portal-login.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/telegram-web-app.js", include_in_schema=False)
    async def telegram_web_app_sdk() -> Response:
        return FileResponse(
            _STATIC_DIR / "telegram-web-app.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/version-check.js", include_in_schema=False)
    async def frontend_version_check() -> Response:
        return FileResponse(
            _STATIC_DIR / "version-check.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/portal-callback.js", include_in_schema=False)
    async def portal_callback_js() -> Response:
        return FileResponse(
            _STATIC_DIR / "portal-callback.js",
            media_type="application/javascript; charset=utf-8",
        )

    @app.get("/landing.css", include_in_schema=False)
    async def landing_css() -> Response:
        return FileResponse(
            _STATIC_DIR / "landing.css",
            media_type="text/css; charset=utf-8",
        )

    @app.get("/landing.js", include_in_schema=False)
    async def landing_js() -> Response:
        return FileResponse(
            _STATIC_DIR / "landing.js",
            media_type="application/javascript; charset=utf-8",
        )

    # ---- portal auth -----------------------------------------------------

    @app.get("/portal/api/auth/status")
    async def portal_auth_status(request: Request) -> dict[str, Any]:
        user = await _optional_portal_user(request)
        try:
            telegram_config = await request.app.state.telegram_login.config()
        except Exception:  # noqa: BLE001
            telegram_config = {"configured": False}
        service = getattr(request.app.state, "portal_service", None)
        config = (
            await service.public_config()
            if service is not None
            else {"enabled": False}
        )
        return {
            "ok": True,
            "data": {
                "authenticated": user is not None,
                "user": _portal_stats(user) if user else None,
                "telegram_configured": bool(
                    telegram_config.get("configured")
                ),
                "config": config,
            },
        }

    @app.get("/portal/api/auth/telegram/start")
    async def portal_telegram_start(request: Request) -> Response:
        try:
            return await request.app.state.telegram_login.start_response(
                request, "/portal/api/auth/telegram/callback",
            )
        except ToolError as exc:
            return RedirectResponse(
                f"/portal/login?telegram_error={exc.code}", status_code=303
            )

    @app.get("/portal/api/auth/telegram/callback")
    async def portal_telegram_callback(request: Request) -> Response:
        query = dict(request.query_params)
        query.pop("state", None)
        if not query.get("hash"):
            return HTMLResponse(_PORTAL_CALLBACK_HTML)
        try:
            tg_user = await request.app.state.telegram_login.complete_browser_login(
                request, query, require_allowed=False
            )
        except ToolError as exc:
            return RedirectResponse(
                f"/portal/login?telegram_error={exc.code}", status_code=303
            )
        user = await _store(request).upsert_portal_user(
            tg_user_id=int(tg_user["id"]),
            username=str(tg_user.get("username") or ""),
            first_name=str(tg_user.get("first_name") or ""),
            last_name=str(tg_user.get("last_name") or ""),
            photo_url=str(tg_user.get("photo_url") or ""),
        )
        response = RedirectResponse("/portal", status_code=303)
        await _set_portal_session(request, response, user)
        return response

    @app.post("/portal/api/auth/telegram/webapp")
    async def portal_telegram_webapp(
        request: Request, body: PortalWebAppAuthBody
    ) -> Response:
        tg_user = await request.app.state.telegram_login.complete_webapp_login(body.init_data)
        user = await _store(request).upsert_portal_user(
            tg_user_id=int(tg_user["id"]),
            username=str(tg_user.get("username") or ""),
            first_name=str(tg_user.get("first_name") or ""),
            last_name=str(tg_user.get("last_name") or ""),
            photo_url=str(tg_user.get("photo_url") or ""),
        )
        response = JSONResponse(
            {"ok": True, "data": {"user": _portal_stats(user)}}
        )
        await _set_portal_session(request, response, user)
        return response

    @app.post("/portal/api/auth/telegram/complete")
    async def portal_telegram_complete(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = None
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, dict) or len(data) > 32:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram 登录返回的数据不合法",
                status=400,
            )
        clean: dict[str, str] = {}
        for key, value in data.items():
            if not isinstance(value, (str, int, float)):
                raise ToolError(
                    "TELEGRAM_LOGIN_INVALID",
                    "Telegram 登录返回的数据不合法",
                    status=400,
                )
            text = str(value)
            if len(str(key)) > 64 or len(text) > 4096:
                raise ToolError(
                    "TELEGRAM_LOGIN_INVALID",
                    "Telegram 登录返回的数据不合法",
                    status=400,
                )
            clean[str(key)] = text
        tg_user = await request.app.state.telegram_login.complete_browser_login(
            request, clean, require_allowed=False
        )
        user = await _store(request).upsert_portal_user(
            tg_user_id=int(tg_user["id"]),
            username=str(tg_user.get("username") or ""),
            first_name=str(tg_user.get("first_name") or ""),
            last_name=str(tg_user.get("last_name") or ""),
            photo_url=str(tg_user.get("photo_url") or ""),
        )
        response = JSONResponse(
            {"ok": True, "data": {"user": _portal_stats(user)}}
        )
        await _set_portal_session(request, response, user)
        return response

    @app.post("/portal/api/auth/logout")
    async def portal_logout(request: Request) -> JSONResponse:
        token = request.cookies.get(PORTAL_COOKIE_NAME)
        if token:
            try:
                await _store(request).delete_portal_session(_token_hash(token))
            except Exception:  # noqa: BLE001
                pass
        response = JSONResponse(
            {"ok": True, "data": {"authenticated": False}}
        )
        response.delete_cookie(PORTAL_COOKIE_NAME, path="/")
        return response

    # ---- portal API ------------------------------------------------------

    @app.get("/portal/api/dashboard")
    async def portal_dashboard(
        request: Request, user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008
    ) -> dict[str, Any]:
        data = await _service(request).dashboard(int(user["id"]))
        return {"ok": True, "data": data}

    @app.get("/portal/api/links")
    async def portal_links(
        request: Request, user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008
    ) -> dict[str, Any]:
        data = await _service(request).list_links(int(user["id"]))
        return {"ok": True, "data": {"links": data}}

    @app.post("/portal/api/links/parse")
    async def portal_parse_link(
        request: Request,
        body: PortalLinkBody,
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        data = await _service(request).parse_user_link(
            int(user["id"]), body.url
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/links/purchase")
    async def portal_purchase_link(
        request: Request,
        body: PortalLinkBody,
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        data = await _service(request).purchase_user_link(
            int(user["id"]), body.url
        )
        return {"ok": True, "data": data}

    @app.get("/portal/api/links/{link_id}/avatar")
    async def portal_link_avatar(
        request: Request,
        link_id: int,
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008,
    ) -> Response:
        data, media_type = await _service(request).link_avatar(
            int(user["id"]), link_id
        )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @app.post("/portal/api/targets/resolve")
    async def portal_resolve_targets(
        request: Request,
        body: PortalTargetsBody,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).resolve_targets(
            body.targets,
            user_id=int(user["id"]),
            for_excluding=body.for_excluding,
            kind=body.kind,
        )
        return {"ok": True, "data": data}

    @app.get("/portal/api/targets/options")
    async def portal_target_options(
        request: Request,
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        del user
        data = await _service(request).target_options()
        return {"ok": True, "data": data}

    @app.get("/portal/api/targets/locations")
    async def portal_target_locations(
        request: Request,
        country: str = Query(min_length=2, max_length=2),
        q: str = Query(min_length=1, max_length=80),
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        del user
        data = await _service(request).search_target_locations(country, q)
        return {"ok": True, "data": data}

    @app.get("/portal/api/transactions")
    async def portal_transactions(
        request: Request,
        days: int = Query(30, ge=0, le=3650),
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        data = await _service(request).list_transactions(
            int(user["id"]), days=days
        )
        return {"ok": True, "data": {"transactions": data}}

    @app.get("/portal/api/recharge")
    async def portal_recharge(
        request: Request,
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        data = await _service(request).recharge_overview(int(user["id"]))
        return {"ok": True, "data": data}

    @app.post("/portal/api/recharge/orders")
    async def portal_recharge_create(
        request: Request,
        body: PortalRechargeBody,
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        order = await _service(request).create_recharge_order(
            int(user["id"]), body.amount_usdt
        )
        return {"ok": True, "data": {"order": order}}

    @app.get("/portal/api/recharge/orders/{order_id}")
    async def portal_recharge_order(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        order = await _service(request).get_recharge_order(
            int(user["id"]), order_id
        )
        return {"ok": True, "data": {"order": order}}

    @app.get("/portal/api/ai/config")
    async def portal_ai_config(
        request: Request, user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008
    ) -> dict[str, Any]:
        del user
        config = await _service(request).public_config()
        return {"ok": True, "data": config}

    @app.post("/portal/api/ai/generate")
    async def portal_ai_generate(
        request: Request,
        body: PortalAIGenerateBody,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).generate_ai_image(
            int(user["id"]),
            title=body.title,
            subtitle=body.subtitle,
            style=body.style,
            theme_color=body.theme_color,
            layout=body.layout,
            scene=body.scene,
            variation=body.variation,
        )
        return {"ok": True, "data": data}

    @app.get("/portal/api/orders")
    async def portal_orders(
        request: Request,
        before_id: int | None = Query(None, gt=0),
        limit: int = Query(30, ge=1, le=100),
        user: dict[str, Any] = Depends(_logged_in_user),  # noqa: B008
    ) -> dict[str, Any]:
        data = await _service(request).list_orders(
            int(user["id"]), limit=limit + 1, before_id=before_id,
        )
        return {"ok": True, "data": {
            "orders": data[:limit],
            "next_before_id": data[limit - 1]["id"] if len(data) > limit else None,
        }}

    @app.post("/portal/api/orders")
    async def portal_create_order(
        request: Request,
        link_id: Annotated[int, Form(gt=0)],
        title: Annotated[str, Form(min_length=1, max_length=128)],
        text: Annotated[str, Form(min_length=1, max_length=160)],
        cpm: Annotated[str, Form(min_length=1, max_length=32)],
        budget: Annotated[str, Form(min_length=1, max_length=32)],
        target_type: Annotated[str, Form(max_length=16)] = "channels",
        target_config: Annotated[str, Form(max_length=20000)] = "{}",
        target_channels: Annotated[str, Form(max_length=20000)] = "",
        impression_frequency: Annotated[int | None, Form()] = None,
        photo_asset_id: Annotated[int | None, Form()] = None,
        show_userpic: Annotated[bool, Form()] = True,
        is_paused: Annotated[bool, Form()] = False,
        request_key: Annotated[str | None, Form(min_length=16, max_length=64)] = None,
        photo: Annotated[UploadFile | None, File()] = None,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        photo_data = (
            await photo.read(_MAX_PHOTO_BYTES + 1) if photo is not None else None
        )
        data = await _service(request).create_order(
            int(user["id"]),
            link_id=link_id,
            title=title,
            text=text,
            cpm=cpm,
            budget=budget,
            target_type=target_type,
            target_config=target_config,
            target_channels=target_channels,
            impression_frequency=impression_frequency,
            photo_asset_id=photo_asset_id,
            photo_data=photo_data,
            show_userpic=show_userpic,
            is_paused=is_paused,
            request_key=request_key,
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/from-shared/{order_id}")
    async def portal_order_from_shared(
        request: Request,
        order_id: int,
        body: PortalOrderCopyBody,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).create_order_from_shared(
            int(user["id"]),
            order_id,
            link_id=body.link_id,
            title=body.title,
            cpm=body.cpm,
            budget=body.budget,
            target_type=body.target_type,
            target_config=body.target_config,
            target_channels=body.target_channels,
            impression_frequency=body.impression_frequency,
            is_paused=body.is_paused,
            request_key=body.request_key,
        )
        return {"ok": True, "data": data}

    @app.get("/portal/api/orders/{order_id}")
    async def portal_order_detail(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).get_order(int(user["id"]), order_id, sync=False)
        return {"ok": True, "data": data}

    @app.get("/portal/api/orders/{order_id}/photo")
    async def portal_order_photo(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> Response:
        data, media_type = await _service(request).order_photo(
            int(user["id"]), order_id
        )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.post("/portal/api/orders/{order_id}/pause")
    async def portal_order_pause(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).order_action(
            int(user["id"]), order_id, "pause"
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/{order_id}/resume")
    async def portal_order_resume(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).order_action(
            int(user["id"]), order_id, "resume"
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/{order_id}/delete")
    async def portal_order_delete(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).order_action(
            int(user["id"]), order_id, "delete"
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/{order_id}/remove_share")
    async def portal_order_remove_share(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).order_action(
            int(user["id"]), order_id, "remove_share"
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/{order_id}/budget")
    async def portal_order_budget(
        request: Request,
        order_id: int,
        body: PortalOrderBudgetBody,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).add_order_budget(
            int(user["id"]), order_id, body.budget
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/{order_id}/refresh")
    async def portal_order_refresh(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).order_action(
            int(user["id"]), order_id, "refresh"
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/{order_id}/submit_review")
    async def portal_order_submit_review(
        request: Request,
        order_id: int,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).order_action(
            int(user["id"]), order_id, "submit_review"
        )
        return {"ok": True, "data": data}

    @app.post("/portal/api/orders/{order_id}/edit")
    async def portal_order_edit(
        request: Request,
        order_id: int,
        body: PortalOrderEditBody,
        user: dict[str, Any] = Depends(_logged_in_user)  # noqa: B008,
    ) -> dict[str, Any]:
        data = await _service(request).update_order(
            int(user["id"]),
            order_id,
            title=body.title,
            text=body.text,
            cpm=body.cpm,
            impression_frequency=body.impression_frequency,
            link_id=body.link_id,
        )
        return {"ok": True, "data": data}

    # ---- admin portal management ----------------------------------------

    @app.get("/api/admin/portal/overview")
    async def admin_portal_overview(request: Request) -> dict[str, Any]:
        data = await _service(request).admin_overview()
        return {"ok": True, "data": data}

    @app.get("/api/admin/portal/users/{user_id}")
    async def admin_portal_user(
        request: Request, user_id: int
    ) -> dict[str, Any]:
        data = await _service(request).admin_user_detail(user_id)
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/users/{user_id}/balance")
    async def admin_portal_balance(
        request: Request, user_id: int, body: AdminBalanceBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_adjust_balance(
            user_id, body.amount, body.note, actor=_financial_actor(request),
        )
        return {"ok": True, "data": data}

    @app.put("/api/admin/portal/users/{user_id}/links")
    async def admin_portal_user_links(
        request: Request, user_id: int, body: AdminLinksBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_set_user_links(
            user_id, body.link_ids
        )
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/users/{user_id}/links")
    async def admin_portal_assign_link(
        request: Request, user_id: int, body: AdminAssignLinkBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_assign_link(
            user_id, body.url, description=body.description
        )
        return {"ok": True, "data": data}

    @app.delete("/api/admin/portal/users/{user_id}/links/{link_id}")
    async def admin_portal_unassign_link(
        request: Request, user_id: int, link_id: int
    ) -> dict[str, Any]:
        data = await _service(request).admin_unassign_link(user_id, link_id)
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/links/parse")
    async def admin_portal_parse_link(
        request: Request, body: AdminLinkParseBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_parse_link(body.url)
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/users/{user_id}/blocked")
    async def admin_portal_user_blocked(
        request: Request, user_id: int, body: AdminBlockBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_set_user_blocked(
            user_id, body.blocked
        )
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/links")
    async def admin_portal_create_link(
        request: Request, body: AdminLinkBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_create_link(body.model_dump())
        return {"ok": True, "data": data}

    @app.patch("/api/admin/portal/links/{link_id}")
    async def admin_portal_update_link(
        request: Request, link_id: int, body: AdminLinkBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_update_link(
            link_id, body.model_dump(exclude_unset=True)
        )
        return {"ok": True, "data": data}

    @app.delete("/api/admin/portal/links/{link_id}")
    async def admin_portal_delete_link(
        request: Request, link_id: int
    ) -> dict[str, Any]:
        deleted = await _service(request).admin_delete_link(link_id)
        if not deleted:
            raise ToolError(
                "PORTAL_LINK_NOT_FOUND", "推广链接不存在", status=404
            )
        return {"ok": True, "data": {"deleted": True, "id": link_id}}

    @app.get("/api/admin/portal/orders")
    async def admin_portal_orders(
        request: Request,
        user_id: int | None = Query(default=None, ge=1),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        data = await _service(request).admin_list_orders(
            user_id=user_id, limit=limit
        )
        return {"ok": True, "data": {"orders": data}}

    @app.post("/api/admin/portal/orders/share")
    async def admin_portal_share_order(
        request: Request, body: AdminShareBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_share_ad(
            account_id=body.account_id,
            ad_id=body.ad_id,
            user_id=body.user_id,
            note=body.note,
        )
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/orders/{order_id}/reconcile")
    async def admin_portal_reconcile_order(
        request: Request, order_id: int, body: AdminOrderReconcileBody,
    ) -> dict[str, Any]:
        data = await _service(request).admin_reconcile_order(
            order_id, action=body.action, note=body.note, ad_id=body.ad_id,
            returned_budget=body.returned_budget, actor=_financial_actor(request),
        )
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/orders/{order_id}/delete")
    async def admin_portal_delete_order(
        request: Request, order_id: int,
    ) -> dict[str, Any]:
        data = await _service(request).admin_delete_order(order_id, actor=_financial_actor(request))
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/recharge/orders/{order_id}/rescan")
    async def admin_portal_rescan_recharge(
        request: Request, order_id: int,
    ) -> dict[str, Any]:
        data = await _service(request).admin_rescan_recharge(
            order_id, actor=_financial_actor(request)
        )
        return {"ok": True, "data": data}

    @app.get("/api/admin/portal/orders/transfer-quote")
    async def admin_portal_transfer_quote(
        request: Request,
        account_id: str = Query(min_length=1, max_length=128),
        ad_id: int = Query(gt=0),
        user_id: int = Query(gt=0),
    ) -> dict[str, Any]:
        data = await _service(request).admin_transfer_quote(
            account_id, ad_id, user_id
        )
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/orders/transfer")
    async def admin_portal_transfer_order(
        request: Request, body: AdminTransferBody
    ) -> dict[str, Any]:
        data = await _service(request).admin_transfer_ad(
            account_id=body.account_id,
            ad_id=body.ad_id,
            user_id=body.user_id,
            note=body.note,
            actor=_financial_actor(request),
        )
        return {"ok": True, "data": data}

    @app.post("/api/admin/portal/orders/{order_id}/revoke")
    async def admin_portal_revoke_order(
        request: Request, order_id: int
    ) -> dict[str, Any]:
        data = await _service(request).admin_revoke_share(order_id, actor=_financial_actor(request))
        return {"ok": True, "data": data}

    @app.get("/api/admin/portal/orders/{order_id}/photo")
    async def admin_portal_order_photo(
        request: Request, order_id: int
    ) -> Response:
        data, media_type = await _service(request).admin_order_photo(order_id)
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.post("/api/admin/portal/sync")
    async def admin_portal_sync(request: Request) -> dict[str, Any]:
        synced = await _service(request).admin_sync_all()
        return {"ok": True, "data": {"synced": synced}}


__all__ = [
    "PORTAL_COOKIE_NAME",
    "register_portal_routes",
]
