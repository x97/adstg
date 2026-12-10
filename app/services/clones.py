from __future__ import annotations

import re
from dataclasses import dataclass

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CloneBot, User
from app.domain.enums import CloneStatus
from app.domain.errors import NotFound, ValidationError
from app.services.clone_tokens import CloneTokenCipher

TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")


@dataclass(frozen=True, slots=True)
class CloneBotInfo:
    bot_id: int
    username: str
    name: str


class CloneService:
    def __init__(
        self,
        cipher: CloneTokenCipher,
        *,
        max_global: int,
        max_per_user: int,
        proxy: str = "",
    ) -> None:
        self.cipher = cipher
        self.max_global = max_global
        self.max_per_user = max_per_user
        self.proxy = proxy

    @staticmethod
    def validate_token_format(token: str) -> str:
        token = token.strip()
        if not TOKEN_RE.match(token):
            raise ValidationError("token 格式不正确，请发送 BotFather 生成的完整 token")
        return token

    async def fetch_bot_info(self, token: str) -> CloneBotInfo:
        session = (
            AiohttpSession(proxy=self.proxy) if self.proxy.strip() else AiohttpSession()
        )
        bot = Bot(token=token, session=session)
        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError as exc:
            raise ValidationError("token 无效或已被撤销") from exc
        except TelegramAPIError as exc:
            raise ValidationError(f"无法验证 token：{exc}") from exc
        finally:
            await bot.session.close()
        username = me.username or ""
        if not username:
            raise ValidationError("这个机器人没有设置 username，无法生成入口链接")
        return CloneBotInfo(bot_id=me.id, username=username, name=me.first_name)

    async def count_global(self, session: AsyncSession) -> int:
        return int(await session.scalar(select(func.count(CloneBot.id))) or 0)

    async def count_for_owner(self, session: AsyncSession, owner_user_id: int) -> int:
        return int(
            await session.scalar(
                select(func.count(CloneBot.id)).where(
                    CloneBot.owner_user_id == owner_user_id
                )
            )
            or 0
        )

    async def fingerprint_taken(
        self,
        session: AsyncSession,
        fingerprint: str,
        *,
        exclude_id: int = 0,
    ) -> bool:
        stmt = select(CloneBot.id).where(CloneBot.token_fingerprint == fingerprint)
        if exclude_id:
            stmt = stmt.where(CloneBot.id != exclude_id)
        return await session.scalar(stmt) is not None

    async def create(
        self,
        session: AsyncSession,
        *,
        owner: User,
        token: str,
        info: CloneBotInfo,
        theme_keys: list[str],
    ) -> CloneBot:
        if not theme_keys:
            raise ValidationError("请至少选择一个主题")
        fingerprint = self.cipher.fingerprint(token)
        duplicate = await session.scalar(
            select(CloneBot.id).where(CloneBot.token_fingerprint == fingerprint)
        )
        if duplicate is not None:
            raise ValidationError("这个 token 已经创建过克隆")

        if await self.count_global(session) >= self.max_global:
            raise ValidationError(f"全局克隆数量已达上限（{self.max_global}）")
        if await self.count_for_owner(session, owner.id) >= self.max_per_user:
            raise ValidationError(f"你的克隆数量已达上限（{self.max_per_user}）")

        clone = CloneBot(
            owner_user_id=owner.id,
            token_ciphertext=self.cipher.encrypt(token),
            token_fingerprint=fingerprint,
            bot_id=info.bot_id,
            bot_username=info.username,
            bot_name=info.name,
            status=CloneStatus.STOPPED,
            theme_keys=theme_keys,
        )
        session.add(clone)
        await session.flush()
        return clone

    async def list_for_owner(
        self,
        session: AsyncSession,
        owner_user_id: int,
    ) -> list[CloneBot]:
        stmt = (
            select(CloneBot)
            .where(CloneBot.owner_user_id == owner_user_id)
            .order_by(CloneBot.created_at.desc(), CloneBot.id.desc())
        )
        return list((await session.scalars(stmt)).all())

    async def list_all(self, session: AsyncSession) -> list[CloneBot]:
        return list((await session.scalars(select(CloneBot))).all())

    async def get_for_owner(
        self,
        session: AsyncSession,
        clone_id: int,
        owner_user_id: int,
    ) -> CloneBot:
        clone = await session.scalar(
            select(CloneBot).where(
                CloneBot.id == clone_id,
                CloneBot.owner_user_id == owner_user_id,
            )
        )
        if clone is None:
            raise NotFound("克隆不存在")
        return clone

    async def get(self, session: AsyncSession, clone_id: int) -> CloneBot | None:
        return await session.get(CloneBot, clone_id)

    async def set_status(
        self,
        session: AsyncSession,
        clone: CloneBot,
        status: CloneStatus,
        *,
        error: str | None = None,
    ) -> None:
        from datetime import UTC, datetime

        clone.status = status
        clone.last_error = error
        now = datetime.now(UTC)
        if status == CloneStatus.RUNNING:
            clone.started_at = now
            clone.stopped_at = None
        elif status == CloneStatus.CONFLICT:
            clone.conflict_at = now
            clone.stopped_at = now
        elif status in (CloneStatus.STOPPED, CloneStatus.INVALID):
            clone.stopped_at = now
