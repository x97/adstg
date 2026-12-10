from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable

import structlog
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatType
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramConflictError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Update

from app.domain.enums import CloneStatus
from app.services.clone_catalog import CatalogPost, CatalogTheme, ContentCatalog

logger = structlog.get_logger(__name__)

StatusCallback = Callable[[CloneStatus, str | None], Awaitable[None]]
PAGE_SIZE = 10
# Long polling returns as soon as an update arrives; a shorter idle window
# keeps proxies from cutting stale connections and shortens recovery time.
POLL_TIMEOUT = 10
POLL_REQUEST_TIMEOUT = 15
MAX_POLL_BACKOFF = 15


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


class CloneRuntime:
    """One lightweight long-polling bot serving in-memory preset content."""

    def __init__(
        self,
        *,
        clone_id: int,
        token: str,
        bot_name: str,
        theme_keys: list[str],
        catalog: ContentCatalog,
        proxy: str,
        on_status: StatusCallback,
    ) -> None:
        self.clone_id = clone_id
        self._token = token
        self._bot_name = bot_name
        self._theme_keys = [key for key in theme_keys if catalog.available(key)]
        self._catalog = catalog
        self._proxy = proxy
        self._on_status = on_status
        self._bot: Bot | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._offset = 0
        self._rng = random.Random()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        session = (
            AiohttpSession(proxy=self._proxy) if self._proxy.strip() else AiohttpSession()
        )
        self._bot = Bot(token=self._token, session=session)
        await self._bot.get_me()
        self._task = asyncio.create_task(self._poll(), name=f"clone-{self.clone_id}")
        logger.info("clone_started", clone_id=self.clone_id, themes=self._theme_keys)

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        if self._bot is not None:
            await self._bot.session.close()
            self._bot = None
        logger.info("clone_stopped", clone_id=self.clone_id)

    async def _poll(self) -> None:
        assert self._bot is not None
        backoff = 2
        try:
            while not self._stopping:
                try:
                    updates = await self._bot.get_updates(
                        offset=self._offset,
                        timeout=POLL_TIMEOUT,
                        allowed_updates=["message", "callback_query"],
                        request_timeout=POLL_REQUEST_TIMEOUT,
                    )
                except TelegramConflictError as exc:
                    await self._on_status(CloneStatus.CONFLICT, str(exc))
                    return
                except TelegramUnauthorizedError as exc:
                    await self._on_status(CloneStatus.INVALID, str(exc))
                    return
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after)
                    continue
                except (TelegramNetworkError, TelegramServerError) as exc:
                    logger.warning(
                        "clone_poll_network_error",
                        clone_id=self.clone_id,
                        error=str(exc),
                        backoff=backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, MAX_POLL_BACKOFF)
                    continue
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("clone_poll_failed", clone_id=self.clone_id)
                    await asyncio.sleep(5)
                    continue

                backoff = 2
                for update in updates:
                    self._offset = update.update_id + 1
                    try:
                        await self._handle_update(update)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "clone_update_failed",
                            clone_id=self.clone_id,
                            update_id=update.update_id,
                        )
        finally:
            if self._bot is not None:
                await self._bot.session.close()
                self._bot = None

    async def _handle_update(self, update: Update) -> None:
        if update.message is not None and update.message.from_user is not None:
            if update.message.chat.type != ChatType.PRIVATE:
                return
            bot = self._bot
            if bot is None:
                return
            await bot.send_message(
                update.message.chat.id,
                self._main_text(),
                reply_markup=self._main_keyboard(),
                parse_mode=None,
            )
            return
        if update.callback_query is not None:
            await self._handle_callback(update.callback_query)

    async def _handle_callback(self, callback: CallbackQuery) -> None:
        bot = self._bot
        if bot is None:
            return
        if callback.message is not None and callback.message.chat.type != ChatType.PRIVATE:
            return
        # Answer and edit in parallel: the spinner clears immediately while
        # the (usually slower) message edit is still in flight.
        answer_task = asyncio.create_task(self._answer_callback(callback.id))
        data = callback.data or "main"
        parts = data.split(":")
        try:
            if parts[0] == "main":
                await self._edit(callback, self._main_text(), self._main_keyboard())
            elif parts[0] == "about":
                await self._edit(callback, self._about_text(), self._back_keyboard())
            elif parts[0] == "t" and len(parts) == 2:
                await self._show_theme(callback, int(parts[1]))
            elif parts[0] == "s" and len(parts) == 3:
                await self._show_subtopic(callback, int(parts[1]), int(parts[2]))
            elif parts[0] == "r":
                await self._show_random(callback, parts)
            elif parts[0] == "l" and len(parts) == 4:
                await self._show_list(
                    callback, int(parts[1]), int(parts[2]), int(parts[3])
                )
            elif parts[0] == "p" and len(parts) == 5:
                await self._show_post(
                    callback,
                    int(parts[1]),
                    int(parts[2]),
                    int(parts[3]),
                    int(parts[4]),
                )
            else:
                await self._edit(callback, self._main_text(), self._main_keyboard())
        except (ValueError, IndexError):
            await self._edit(callback, self._main_text(), self._main_keyboard())
        finally:
            await answer_task

    async def _answer_callback(self, callback_id: str) -> None:
        bot = self._bot
        if bot is None:
            return
        try:
            await bot.answer_callback_query(callback_id)
        except TelegramBadRequest:
            pass

    def _themes(self) -> list[CatalogTheme]:
        return [
            theme
            for key in self._theme_keys
            if (theme := self._catalog.get(key)) is not None
        ]

    def _main_text(self) -> str:
        return f"👋 欢迎使用 {self._bot_name}\n\n请选择一个主题："

    def _main_keyboard(self) -> InlineKeyboardMarkup:
        from app.domain.theme_labels import theme_label

        themes = self._themes()
        rows: list[list[InlineKeyboardButton]] = []
        row: list[InlineKeyboardButton] = []
        for index, theme in enumerate(themes):
            row.append(_button(theme_label(theme.key), f"t:{index}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([_button("ℹ️ 关于", "about")])
        return _markup(rows)

    def _about_text(self) -> str:
        return (
            f"ℹ️ 关于 {self._bot_name}\n\n"
            "本机器人提供预设主题内容，点击按钮发送对应文字。\n"
            "虚拟货币主题仅作科普，不构成投资建议。"
        )

    def _back_keyboard(self) -> InlineKeyboardMarkup:
        return _markup([[_button("🏠 返回主菜单", "main")]])

    async def _show_theme(self, callback: CallbackQuery, theme_index: int) -> None:
        themes = self._themes()
        if not 0 <= theme_index < len(themes):
            await self._edit(callback, self._main_text(), self._main_keyboard())
            return
        theme = themes[theme_index]
        text = (
            f"📚 {theme.title}\n"
            f"{theme.description}\n"
            f"共 {theme.post_count} 条内容 · {len(theme.subtopics)} 个子话题"
        )
        rows: list[list[InlineKeyboardButton]] = [
            [_button("🎲 随机一条", f"r:{theme_index}")]
        ]
        row: list[InlineKeyboardButton] = []
        for sub_index, subtopic in enumerate(theme.subtopics):
            row.append(_button(subtopic, f"s:{theme_index}:{sub_index}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([_button("🏠 返回主菜单", "main")])
        await self._edit(callback, text, _markup(rows))

    def _subtopic_at(
        self, theme_index: int, sub_index: int
    ) -> tuple[CatalogTheme, str] | None:
        themes = self._themes()
        if not 0 <= theme_index < len(themes):
            return None
        theme = themes[theme_index]
        subtopics = list(theme.subtopics)
        if not 0 <= sub_index < len(subtopics):
            return None
        return theme, subtopics[sub_index]

    async def _show_subtopic(
        self, callback: CallbackQuery, theme_index: int, sub_index: int
    ) -> None:
        found = self._subtopic_at(theme_index, sub_index)
        if found is None:
            await self._edit(callback, self._main_text(), self._main_keyboard())
            return
        theme, subtopic = found
        posts = theme.subtopics[subtopic]
        text = f"📂 {theme.title} / {subtopic}\n共 {len(posts)} 条内容"
        rows = [
            [_button("🎲 随机一条", f"r:{theme_index}:{sub_index}")],
            [_button("📋 查看列表", f"l:{theme_index}:{sub_index}:0")],
            [
                _button("⬅️ 返回主题", f"t:{theme_index}"),
                _button("🏠 返回主菜单", "main"),
            ],
        ]
        await self._edit(callback, text, _markup(rows))

    async def _show_random(
        self, callback: CallbackQuery, parts: list[str]
    ) -> None:
        theme_index = int(parts[1])
        themes = self._themes()
        if not 0 <= theme_index < len(themes):
            await self._edit(callback, self._main_text(), self._main_keyboard())
            return
        theme = themes[theme_index]
        sub_index = int(parts[2]) if len(parts) >= 3 else None
        if sub_index is None:
            posts = theme.all_posts()
            return_data = f"t:{theme_index}"
            return_label = "⬅️ 返回主题"
        else:
            subtopics = list(theme.subtopics)
            if not 0 <= sub_index < len(subtopics):
                await self._edit(callback, self._main_text(), self._main_keyboard())
                return
            subtopic = subtopics[sub_index]
            posts = theme.subtopics[subtopic]
            return_data = f"s:{theme_index}:{sub_index}"
            return_label = "⬅️ 返回子话题"
        if not posts:
            await self._send(callback, "⚠️ 内容暂时不可用", self._back_keyboard())
            return
        post = self._rng.choice(posts)
        await self._send_post(
            callback,
            post,
            random_data=f"r:{theme_index}"
            if sub_index is None
            else f"r:{theme_index}:{sub_index}",
            return_label=return_label,
            return_data=return_data,
        )

    async def _show_list(
        self,
        callback: CallbackQuery,
        theme_index: int,
        sub_index: int,
        page: int,
    ) -> None:
        found = self._subtopic_at(theme_index, sub_index)
        if found is None:
            await self._edit(callback, self._main_text(), self._main_keyboard())
            return
        theme, subtopic = found
        posts = theme.subtopics[subtopic]
        pages = max(1, (len(posts) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        start = page * PAGE_SIZE
        window = posts[start : start + PAGE_SIZE]
        lines = [
            f"📋 {theme.title} / {subtopic} · 第 {page + 1}/{pages} 页",
            "",
        ]
        for index, post in enumerate(window):
            snippet = " ".join(post.text.split())
            if len(snippet) > 24:
                snippet = f"{snippet[:23]}…"
            lines.append(f"{index + 1}. {snippet}")
        number_row = [
            _button(str(index + 1), f"p:{theme_index}:{sub_index}:{page}:{index}")
            for index in range(len(window))
        ]
        rows: list[list[InlineKeyboardButton]] = []
        if number_row[:5]:
            rows.append(number_row[:5])
        if number_row[5:]:
            rows.append(number_row[5:])
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(_button("⬅️ 上一页", f"l:{theme_index}:{sub_index}:{page - 1}"))
        if page + 1 < pages:
            nav.append(_button("下一页 ➡️", f"l:{theme_index}:{sub_index}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append(
            [
                _button("⬅️ 返回子话题", f"s:{theme_index}:{sub_index}"),
                _button("🏠 返回主菜单", "main"),
            ]
        )
        await self._edit(callback, "\n".join(lines), _markup(rows))

    async def _show_post(
        self,
        callback: CallbackQuery,
        theme_index: int,
        sub_index: int,
        page: int,
        post_index: int,
    ) -> None:
        found = self._subtopic_at(theme_index, sub_index)
        if found is None:
            await self._edit(callback, self._main_text(), self._main_keyboard())
            return
        theme, subtopic = found
        posts = theme.subtopics[subtopic]
        start = page * PAGE_SIZE
        absolute = start + post_index
        if not 0 <= absolute < len(posts):
            await self._edit(callback, self._main_text(), self._main_keyboard())
            return
        await self._send_post(
            callback,
            posts[absolute],
            random_data=f"r:{theme_index}:{sub_index}",
            return_label="📋 返回列表",
            return_data=f"l:{theme_index}:{sub_index}:{page}",
        )

    async def _send_post(
        self,
        callback: CallbackQuery,
        post: CatalogPost,
        *,
        random_data: str,
        return_label: str,
        return_data: str,
    ) -> None:
        text = post.text
        if post.hashtags:
            text = f"{text}\n\n{' '.join(post.hashtags)}"
        rows = [
            [_button("🎲 再来一条", random_data)],
            [
                _button(return_label, return_data),
                _button("🏠 返回主菜单", "main"),
            ],
        ]
        await self._send(callback, text, _markup(rows))

    async def _edit(
        self,
        callback: CallbackQuery,
        text: str,
        markup: InlineKeyboardMarkup,
    ) -> None:
        bot = self._bot
        if bot is None:
            return
        if callback.message is not None:
            try:
                await bot.edit_message_text(
                    text=text,
                    chat_id=callback.message.chat.id,
                    message_id=callback.message.message_id,
                    reply_markup=markup,
                    parse_mode=None,
                )
                return
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc):
                    return
        await self._send(callback, text, markup)

    async def _send(
        self,
        callback: CallbackQuery,
        text: str,
        markup: InlineKeyboardMarkup,
    ) -> None:
        chat_id = callback.message.chat.id if callback.message is not None else None
        if chat_id is None and callback.from_user is not None:
            chat_id = callback.from_user.id
        bot = self._bot
        if chat_id is None or bot is None:
            return
        await bot.send_message(chat_id, text, reply_markup=markup, parse_mode=None)
