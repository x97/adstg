from __future__ import annotations

import asyncio
from html import escape
from typing import Any

import structlog
from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import CloneBot, User
from app.domain.enums import CloneStatus
from app.services.clone_catalog import ContentCatalog
from app.services.clone_runtime import CloneRuntime
from app.services.clones import CloneService

logger = structlog.get_logger(__name__)


class CloneManager:
    """Owns clone runtime tasks in a single event loop/process."""

    def __init__(
        self,
        *,
        master_bot: Bot | None,
        session_factory: async_sessionmaker[AsyncSession],
        clones: CloneService,
        catalog: ContentCatalog,
        notifications: Any | None,
        proxy: str = "",
    ) -> None:
        self._master_bot = master_bot
        self._session_factory = session_factory
        self._clones = clones
        self._catalog = catalog
        self._notifications = notifications
        self._proxy = proxy
        self._runtimes: dict[int, CloneRuntime] = {}

    async def start_all_active(self) -> int:
        async with self._session_factory() as session:
            rows = list(
                (
                    await session.scalars(
                        select(CloneBot).where(CloneBot.status == CloneStatus.RUNNING)
                    )
                ).all()
            )
        started = 0
        for clone in rows:
            try:
                await self.start(clone)
                started += 1
            except Exception as exc:  # noqa: BLE001 - one bad clone must not stop others
                logger.warning(
                    "clone_restore_failed",
                    clone_id=clone.id,
                    error=str(exc),
                )
        return started

    def is_running(self, clone_id: int) -> bool:
        runtime = self._runtimes.get(clone_id)
        return bool(runtime and runtime.running)

    async def start(self, clone: CloneBot) -> None:
        if clone.id in self._runtimes and self._runtimes[clone.id].running:
            return
        try:
            token = self._clones.cipher.decrypt(clone.token_ciphertext)
            runtime = CloneRuntime(
                clone_id=clone.id,
                token=token,
                bot_name=clone.bot_name,
                theme_keys=list(clone.theme_keys or []),
                catalog=self._catalog,
                proxy=self._proxy,
                on_status=lambda status, error: self._on_runtime_status(
                    clone.id, status, error
                ),
            )
            await runtime.start()
        except Exception as exc:
            logger.warning("clone_start_failed", clone_id=clone.id, error=str(exc))
            await self._mark_status(clone.id, CloneStatus.INVALID, str(exc))
            raise
        self._runtimes[clone.id] = runtime
        await self._mark_status(clone.id, CloneStatus.RUNNING, None)

    async def stop(self, clone_id: int) -> None:
        runtime = self._runtimes.pop(clone_id, None)
        if runtime is not None:
            await runtime.stop()
        await self._mark_status(clone_id, CloneStatus.STOPPED, None)

    async def delete(self, clone_id: int) -> None:
        await self.stop(clone_id)
        async with self._session_factory() as session:
            clone = await session.get(CloneBot, clone_id)
            if clone is not None:
                await session.delete(clone)
                await session.commit()

    async def shutdown(self) -> None:
        ids = list(self._runtimes)
        for clone_id in ids:
            runtime = self._runtimes.pop(clone_id, None)
            if runtime is not None:
                await runtime.stop()
        logger.info("clone_manager_stopped", clones=len(ids))

    async def _on_runtime_status(
        self,
        clone_id: int,
        status: CloneStatus,
        error: str | None,
    ) -> None:
        self._runtimes.pop(clone_id, None)
        await self._mark_status(clone_id, status, error)
        await self._notify_owner(clone_id, status, error)

    async def _mark_status(
        self,
        clone_id: int,
        status: CloneStatus,
        error: str | None,
    ) -> None:
        async with self._session_factory() as session:
            clone = await session.get(CloneBot, clone_id)
            if clone is None:
                return
            await self._clones.set_status(session, clone, status, error=error)
            await session.commit()

    async def _notify_owner(
        self,
        clone_id: int,
        status: CloneStatus,
        error: str | None,
    ) -> None:
        if self._notifications is None:
            return
        async with self._session_factory() as session:
            clone = await session.get(CloneBot, clone_id)
            if clone is None:
                return
            owner = await session.get(User, clone.owner_user_id)
            if owner is None:
                return
            username = escape(clone.bot_username)
            if status == CloneStatus.CONFLICT:
                text = (
                    f"⚠️ 克隆机器人 @{username} 已被其他程序启动。\n"
                    "Telegram 返回 409 Conflict，为避免抢消息，克隆已关闭。\n"
                    "请先关闭其他程序，再到克隆列表点“重试启动”。"
                )
            elif status == CloneStatus.INVALID:
                detail = f"\n原因：{escape(error)}" if error else ""
                text = (
                    f"❌ 克隆机器人 @{username} 的 token 已失效，克隆已关闭。"
                    f"{detail}\n请重新输入 token。"
                )
            else:
                return
            await self._notifications.notify_user(session, owner.tg_user_id, text)
            await session.commit()

    async def wait_forever(self) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self.shutdown()
            raise
