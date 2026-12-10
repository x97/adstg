from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.session import build_engine, build_session_factory
from app.services.clone_catalog import ContentCatalog
from app.services.clone_manager import CloneManager
from app.services.clone_tokens import CloneTokenCipher
from app.services.clones import CloneService


class CloneUnavailable(RuntimeError):
    """The web clone runtime could not be initialized."""


@dataclass
class CloneStack:
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    service: CloneService
    catalog: ContentCatalog
    manager: CloneManager
    cipher_enabled: bool


async def build_clone_stack(settings: Settings) -> CloneStack:
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
            await connection.execute(text("SELECT id FROM clone_bots LIMIT 1"))

        cipher = CloneTokenCipher(settings.clone_token_key.get_secret_value())
        service = CloneService(
            cipher,
            max_global=settings.max_clones_global,
            max_per_user=settings.max_clones_per_user,
            proxy=settings.telegram_proxy,
        )
        catalog = ContentCatalog.load(settings.clone_content_dir)
        manager = CloneManager(
            master_bot=None,
            session_factory=session_factory,
            clones=service,
            catalog=catalog,
            notifications=None,
            proxy=settings.telegram_proxy,
        )
        stack = CloneStack(
            engine=engine,
            session_factory=session_factory,
            service=service,
            catalog=catalog,
            manager=manager,
            cipher_enabled=cipher.enabled,
        )
        if cipher.enabled:
            await manager.start_all_active()
        return stack
    except Exception as exc:
        await engine.dispose()
        raise CloneUnavailable(
            "克隆机器人不可用：请检查 DATABASE_URL、clone_bots 表、"
            "CLONE_TOKEN_KEY 和 CLONE_CONTENT_DIR"
        ) from exc
