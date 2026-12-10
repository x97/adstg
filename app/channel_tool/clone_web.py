from __future__ import annotations

from datetime import datetime
from typing import Any

import structlog
from fastapi import FastAPI, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channel_tool.clone_stack import CloneStack
from app.channel_tool.service import ToolError
from app.db.models import CloneBot, User
from app.domain.enums import CloneStatus
from app.domain.theme_labels import theme_short_label

logger = structlog.get_logger(__name__)

WEB_OWNER_TG_ID = 0


class CloneCreateBody(BaseModel):
    token: str = Field(min_length=20, max_length=256)
    themes: list[str] = Field(min_length=1, max_length=7)
    auto_start: bool = True


class CloneThemesBody(BaseModel):
    themes: list[str] = Field(min_length=1, max_length=7)


def _stack(request: Request) -> CloneStack:
    stack = getattr(request.app.state, "clone_stack", None)
    if stack is None:
        raise ToolError(
            "CLONE_UNAVAILABLE",
            "克隆机器人服务不可用；请检查 DATABASE_URL，并运行 "
            "python scripts/apply_migrations.py",
            status=503,
        )
    return stack


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status) or "stopped")


def _theme_payload(stack: CloneStack) -> list[dict[str, Any]]:
    themes: list[dict[str, Any]] = []
    for key in stack.catalog.keys():
        theme = stack.catalog.get(key)
        themes.append(
            {
                "key": key,
                "label": theme_short_label(key),
                "title": theme.title if theme else key,
                "post_count": theme.post_count if theme else 0,
            }
        )
    return themes


def _clone_payload(
    clone: CloneBot,
    owner: User | None,
    *,
    running: bool = False,
    start_error: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": clone.id,
        "bot_username": clone.bot_username,
        "bot_name": clone.bot_name,
        "status": _status_value(clone.status),
        "theme_keys": list(clone.theme_keys or []),
        "last_error": clone.last_error,
        "started_at": _iso(clone.started_at),
        "stopped_at": _iso(clone.stopped_at),
        "conflict_at": _iso(clone.conflict_at),
        "created_at": _iso(clone.created_at),
        "running": running,
        "owner": {
            "tg_user_id": owner.tg_user_id if owner else None,
            "name": (
                owner.first_name
                or owner.username
                or "网页控制台"
                if owner
                else "网页控制台"
            ),
            "username": owner.username if owner else None,
        },
    }
    if start_error:
        payload["start_error"] = start_error
    return payload


async def _web_owner(session: AsyncSession) -> User:
    owner = await session.scalar(
        select(User).where(User.tg_user_id == WEB_OWNER_TG_ID)
    )
    if owner is None:
        owner = User(
            tg_user_id=WEB_OWNER_TG_ID,
            username=None,
            first_name="网页控制台",
            language_code="zh",
            dm_open=False,
        )
        session.add(owner)
        await session.flush()
    return owner


async def _get_clone(
    stack: CloneStack, clone_id: int, *, with_owner: bool = False
) -> tuple[CloneBot, User | None]:
    async with stack.session_factory() as session:
        clone = await session.get(CloneBot, clone_id)
        if clone is None:
            raise ToolError("CLONE_NOT_FOUND", "克隆机器人不存在", status=404)
        owner = await session.get(User, clone.owner_user_id)
        return clone, owner


async def _reload_clone(stack: CloneStack, clone_id: int) -> dict[str, Any]:
    async with stack.session_factory() as session:
        clone = await session.get(CloneBot, clone_id)
        if clone is None:
            raise ToolError("CLONE_NOT_FOUND", "克隆机器人不存在", status=404)
        owner = await session.get(User, clone.owner_user_id)
        return _clone_payload(
            clone,
            owner,
            running=stack.manager.is_running(clone.id),
        )


async def stop_clone_for_bot(
    stack: CloneStack, bot_username: str
) -> int:
    """Stop clone runtimes linked to a managed bot username."""
    username = (bot_username or "").strip().lstrip("@")
    if not username:
        return 0
    async with stack.session_factory() as session:
        clone_ids = list(
            (
                await session.scalars(
                    select(CloneBot.id).where(
                        CloneBot.bot_username == username
                    )
                )
            ).all()
        )
    for clone_id in clone_ids:
        await stack.manager.stop(clone_id)
    if clone_ids:
        async with stack.session_factory() as session:
            for clone_id in clone_ids:
                clone = await session.get(CloneBot, clone_id)
                if clone is not None:
                    clone.last_error = "机器人已转让，克隆已停止"
                    clone.status = CloneStatus.STOPPED
            await session.commit()
    return len(clone_ids)


def register_clone_routes(app: FastAPI) -> None:
    @app.get("/api/clones")
    async def list_clones(request: Request) -> dict[str, Any]:
        stack = _stack(request)
        async with stack.session_factory() as session:
            rows = (
                await session.execute(
                    select(CloneBot, User)
                    .join(User, CloneBot.owner_user_id == User.id)
                    .order_by(CloneBot.created_at.desc(), CloneBot.id.desc())
                )
            ).all()
        clones = [
            _clone_payload(
                clone,
                owner,
                running=stack.manager.is_running(clone.id),
            )
            for clone, owner in rows
        ]
        return {
            "ok": True,
            "data": {
                "clones": clones,
                "themes": _theme_payload(stack),
                "cipher_enabled": stack.cipher_enabled,
                "max_global": stack.service.max_global,
                "max_per_user": stack.service.max_per_user,
            },
        }

    @app.post("/api/clones")
    async def create_clone(
        request: Request, body: CloneCreateBody
    ) -> dict[str, Any]:
        stack = _stack(request)
        if not stack.cipher_enabled:
            raise ToolError(
                "CLONE_KEY_MISSING",
                "未配置 CLONE_TOKEN_KEY，无法保存克隆 token",
                status=503,
            )
        clean_token = stack.service.validate_token_format(body.token)
        valid_themes = stack.catalog.validate_keys(body.themes)
        if not valid_themes:
            raise ToolError(
                "CLONE_THEMES_REQUIRED",
                "请至少选择一个可用主题",
                status=400,
            )
        info = await stack.service.fetch_bot_info(clean_token)
        start_error: str | None = None
        async with stack.session_factory() as session:
            duplicate = await session.scalar(
                select(CloneBot.id).where(
                    CloneBot.bot_username == info.username
                )
            )
            if duplicate is not None:
                raise ToolError(
                    "CLONE_EXISTS",
                    "这个机器人已经创建过克隆；一个机器人只能克隆一次",
                    status=409,
                )
            owner = await _web_owner(session)
            clone = await stack.service.create(
                session,
                owner=owner,
                token=clean_token,
                info=info,
                theme_keys=valid_themes,
            )
            await session.commit()
            await session.refresh(clone)
            clone_id = clone.id
        if body.auto_start:
            clone, _ = await _get_clone(stack, clone_id)
            try:
                await stack.manager.start(clone)
            except Exception as exc:  # noqa: BLE001 - surface start failure
                logger.warning(
                    "web_clone_start_failed",
                    clone_id=clone_id,
                    error_type=type(exc).__name__,
                )
                start_error = str(exc)[:300]
        payload = await _reload_clone(stack, clone_id)
        payload["start_error"] = start_error
        return {"ok": True, "data": payload}

    @app.post("/api/clones/{clone_id}/start")
    async def start_clone(request: Request, clone_id: int) -> dict[str, Any]:
        stack = _stack(request)
        if not stack.cipher_enabled:
            raise ToolError(
                "CLONE_KEY_MISSING",
                "未配置 CLONE_TOKEN_KEY，无法启动克隆 token",
                status=503,
            )
        clone, _ = await _get_clone(stack, clone_id)
        try:
            await stack.manager.start(clone)
        except Exception as exc:  # noqa: BLE001 - surface friendly error
            raise ToolError(
                "CLONE_START_FAILED",
                f"克隆启动失败：{str(exc)[:200]}",
                status=409,
            ) from None
        return {"ok": True, "data": await _reload_clone(stack, clone_id)}

    @app.post("/api/clones/{clone_id}/stop")
    async def stop_clone(request: Request, clone_id: int) -> dict[str, Any]:
        stack = _stack(request)
        await _get_clone(stack, clone_id)
        await stack.manager.stop(clone_id)
        return {"ok": True, "data": await _reload_clone(stack, clone_id)}

    @app.patch("/api/clones/{clone_id}")
    async def update_clone_themes(
        request: Request, clone_id: int, body: CloneThemesBody
    ) -> dict[str, Any]:
        stack = _stack(request)
        valid_themes = stack.catalog.validate_keys(body.themes)
        if not valid_themes:
            raise ToolError(
                "CLONE_THEMES_REQUIRED",
                "请至少选择一个可用主题",
                status=400,
            )
        clone, _ = await _get_clone(stack, clone_id)
        was_running = stack.manager.is_running(clone_id)
        if was_running:
            await stack.manager.stop(clone_id)
        async with stack.session_factory() as session:
            current = await session.get(CloneBot, clone_id)
            if current is None:
                raise ToolError("CLONE_NOT_FOUND", "克隆机器人不存在", status=404)
            current.theme_keys = valid_themes
            await session.commit()
        if was_running:
            fresh, _ = await _get_clone(stack, clone_id)
            try:
                await stack.manager.start(fresh)
            except Exception as exc:  # noqa: BLE001
                raise ToolError(
                    "CLONE_START_FAILED",
                    f"主题已保存，但重启克隆失败：{str(exc)[:200]}",
                    status=409,
                ) from None
        return {"ok": True, "data": await _reload_clone(stack, clone_id)}

    @app.delete("/api/clones/{clone_id}")
    async def delete_clone(request: Request, clone_id: int) -> dict[str, Any]:
        stack = _stack(request)
        await _get_clone(stack, clone_id)
        await stack.manager.delete(clone_id)
        return {"ok": True, "data": {"id": clone_id, "deleted": True}}
