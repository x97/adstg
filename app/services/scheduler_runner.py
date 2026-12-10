from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.scheduling import ScheduleService
from app.services.sender import SenderService

logger = structlog.get_logger(__name__)

BeforeTick = Callable[[AsyncSession, datetime], Awaitable[None]]


class SchedulerRunner:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        schedule: ScheduleService,
        sender: SenderService,
        interval_seconds: int = 15,
        before_tick: BeforeTick | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.schedule = schedule
        self.sender = sender
        self.interval_seconds = interval_seconds
        self.before_tick = before_tick
        self._stop = asyncio.Event()

    def request_stop(self) -> None:
        """Ask the loop to exit after the current tick finishes."""
        self._stop.set()

    async def run_once(self, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        async with self.session_factory() as session:
            if self.before_tick is not None:
                await self.before_tick(session, now)
            await self.schedule.ensure_all_active(session, now)
            return await self.sender.run_once(session, now)

    async def run_forever(self) -> None:
        logger.info("scheduler_started", interval_seconds=self.interval_seconds)
        try:
            while not self._stop.is_set():
                try:
                    processed = await self.run_once()
                    if processed:
                        logger.info("scheduler_processed_plans", count=processed)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("scheduler_tick_failed")
                try:
                    await asyncio.wait_for(
                        self._stop.wait(),
                        timeout=self.interval_seconds,
                    )
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            logger.info("scheduler_stopped")
            raise
        logger.info("scheduler_stopped")
