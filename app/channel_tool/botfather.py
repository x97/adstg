"""BotFather automation for creating, re-tokening and transferring bots.

BotFather exposes no API.  These operations are performed by the same Telethon
user account that owns the bot, by driving the BotFather chat.  This is
inherently more fragile than the Bot API; every step has a timeout and errors
are surfaced to the operator.
"""

from __future__ import annotations

import asyncio
import re
from io import BytesIO
from typing import Any

from app.channel_tool.service import ChannelToolService, ToolError

BOT_TOKEN_RE = re.compile(r"\b(\d{8,12}:[A-Za-z0-9_-]{30,})\b")
BOT_USERNAME_RE = re.compile(
    r"^(?=.{5,32}$)[A-Za-z][A-Za-z0-9_]*bot$", re.IGNORECASE
)
DESCRIPTION_PICTURE_SIZE = (640, 360)
_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)
_ERROR_HINTS = (
    "sorry",
    "taken",
    "already",
    "invalid",
    "error",
    "can't",
    "cannot",
    "not started",
    "hasn't started",
    "has not started",
    "failed",
    "must",
    "need",
    "two-step",
    "2fa",
    "24 hour",
    "7 day",
)
_YES_RE = re.compile(r"yes|sure|confirm|revoke|ok|agree", re.IGNORECASE)
_NEXT_PAGE_RE = re.compile(r"^(?:>>|»|next(?:\s+page)?)$", re.IGNORECASE)
_PREV_PAGE_RE = re.compile(r"^(?:<<|«|<|previous(?:\s+page)?)$", re.IGNORECASE)
_NON_BOT_LABELS = frozenset(
    {
        "cancel",
        "back",
        "back to bots",
        "back to bot list",
        "back to bots list",
        "add bot",
        "new bot",
        "create bot",
    }
)


def image_dimensions(data: bytes) -> tuple[int, int, str]:
    """Read the pixel size from a JPEG or PNG header without decoding it."""
    if data.startswith(b"\xff\xd8\xff"):
        index = 2
        while index + 4 <= len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            index += 2
            if marker == 0xFF:
                index -= 1
                continue
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if index + 2 > len(data):
                break
            length = int.from_bytes(data[index : index + 2], "big")
            if length < 2:
                break
            if marker in _JPEG_SOF_MARKERS:
                if index + 7 > len(data):
                    break
                height = int.from_bytes(data[index + 3 : index + 5], "big")
                width = int.from_bytes(data[index + 5 : index + 7], "big")
                return width, height, "jpeg"
            index += length
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) >= 24 and data[12:16] == b"IHDR":
            width = int.from_bytes(data[16:20], "big")
            height = int.from_bytes(data[20:24], "big")
            return width, height, "png"
    raise ValueError("unsupported image format")


def validate_description_picture(data: bytes) -> tuple[int, int, str]:
    if not data:
        raise ToolError(
            "BOT_DESCRIPTION_PICTURE_REQUIRED",
            "请选择落地页图图片",
            status=400,
        )
    try:
        width, height, image_type = image_dimensions(data)
    except ValueError:
        raise ToolError(
            "BOT_DESCRIPTION_PICTURE_FORMAT",
            "落地页图必须是 JPG 或 PNG",
            status=400,
        ) from None
    if (width, height) != DESCRIPTION_PICTURE_SIZE:
        raise ToolError(
            "BOT_DESCRIPTION_PICTURE_SIZE",
            f"落地页图尺寸必须是 640×360，当前图片为 {width}×{height}",
            status=400,
        )
    return width, height, image_type



def validate_bot_name(value: str) -> str:
    name = (value or "").strip()
    if not name:
        raise ToolError("BOT_NAME_REQUIRED", "机器人名称不能为空")
    if len(name) > 64:
        raise ToolError("BOT_NAME_TOO_LONG", "机器人名称不能超过 64 个字符")
    return name


def validate_bot_username(value: str) -> str:
    raw = (value or "").strip()
    lower = raw.lower()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if lower.startswith(prefix):
            raw = raw[len(prefix):]
            break
    raw = raw.split("/", 1)[0].split("?", 1)[0].strip().lstrip("@")
    if not BOT_USERNAME_RE.fullmatch(raw):
        raise ToolError(
            "BOT_USERNAME_INVALID",
            "机器人 username 必须以字母开头、只含字母/数字/下划线，"
            "长度 5–32，并以 bot 结尾",
            status=400,
        )
    return raw


def _sanitize(text: str) -> str:
    return BOT_TOKEN_RE.sub("[token]", (text or "").strip())[:300]


class BotFatherService:
    def __init__(self, timeout_seconds: float = 35.0) -> None:
        self._timeout = timeout_seconds
        self._poll = 0.7

    async def create_bot(
        self,
        service: ChannelToolService,
        name: str,
        username: str,
    ) -> dict[str, str]:
        clean_name = validate_bot_name(name)
        clean_username = validate_bot_username(username)
        async with service.client_session() as client:
            try:
                baseline = await self._latest(client)
                await client.send_message("BotFather", "/newbot")
                prompt = await self._wait_change(client, baseline)
                if self._looks_like_error(prompt.raw_text):
                    raise ToolError(
                        "BOT_CREATE_FAILED",
                        f"BotFather: {_sanitize(prompt.raw_text)}",
                        status=502,
                    )

                baseline = prompt
                await client.send_message("BotFather", clean_name)
                await self._wait_change(client, baseline)

                baseline = await self._latest(client)
                await client.send_message("BotFather", clean_username)
                reply = await self._wait_for_token_or_error(client, baseline)
                token_match = BOT_TOKEN_RE.search(reply.raw_text)
                if token_match is None:
                    raise ToolError(
                        "BOT_CREATE_FAILED",
                        f"BotFather 没有返回 token：{_sanitize(reply.raw_text)}",
                        status=502,
                    )
                return {
                    "token": token_match.group(1),
                    "username": clean_username,
                }
            except Exception:
                try:
                    await client.send_message("BotFather", "/cancel")
                except Exception:
                    pass
                raise

    async def _open_description_picture_menu(
        self,
        client: Any,
        username: str,
        name: str,
    ) -> Any:
        """Navigate /mybots → bot → Edit Bot → Edit Description Picture."""
        baseline = await self._latest(client)
        await client.send_message("BotFather", "/mybots")
        bots = await self._wait_change(client, baseline)
        button = self._find_button(
            bots,
            rf"{re.escape(username)}|{re.escape(name)}",
        )
        if button is None:
            bots = await self._wait_for_button(
                client, bots, rf"{re.escape(username)}|{re.escape(name)}"
            )
            button = self._find_button(
                bots,
                rf"{re.escape(username)}|{re.escape(name)}",
            )
        if button is None:
            raise ToolError(
                "BOT_NOT_FOUND",
                "BotFather 列表中找不到该机器人；可能已经转让",
                status=404,
            )
        i, j, _ = button
        baseline = bots
        await bots.click(i, j)

        menu = await self._wait_for_button(client, baseline, "edit bot")
        edit_button = self._find_button(menu, r"edit bot")
        if edit_button is None:
            raise ToolError(
                "BOT_EDIT_MENU_MISSING",
                "BotFather 没有显示编辑入口",
                status=502,
            )
        i, j, _ = edit_button
        baseline = menu
        await menu.click(i, j)

        edit_menu = await self._wait_for_button(
            client, baseline, "description picture"
        )
        picture_button = self._find_button(edit_menu, "description picture")
        if picture_button is None:
            raise ToolError(
                "BOT_DESCRIPTION_PICTURE_UNSUPPORTED",
                "当前 BotFather 没有“Edit Description Picture”入口",
                status=502,
            )
        i, j, _ = picture_button
        baseline = edit_menu
        await edit_menu.click(i, j)
        return await self._wait_change(client, baseline)

    async def set_description_picture(
        self,
        service: ChannelToolService,
        username: str,
        name: str,
        image: bytes,
    ) -> str:
        """Replace the BotFather 'Description Picture' (640×360).

        Telegram has no Bot API method for this image; it is available only in
        BotFather's Edit Bot menu.  The uploaded image must be sent as a photo.
        """
        clean_username = validate_bot_username(username)
        _, _, image_type = validate_description_picture(image)
        async with service.client_session() as client:
            prompt = await self._open_description_picture_menu(
                client, clean_username, name
            )
            upload = BytesIO(image)
            upload.name = (
                "description.png" if image_type == "png" else "description.jpg"
            )
            baseline = prompt
            await client.send_file(
                "BotFather",
                upload,
                force_document=False,
                mime_type="image/png" if image_type == "png" else "image/jpeg",
            )
            reply = await self._wait_change(client, baseline)
            if self._looks_like_error(reply.raw_text):
                raise ToolError(
                    "BOT_DESCRIPTION_PICTURE_FAILED",
                    f"BotFather 拒绝落地页图：{_sanitize(reply.raw_text)}",
                    status=409,
                )
            return _sanitize(reply.raw_text) or "落地页图已更新"

    async def clear_description_picture(
        self,
        service: ChannelToolService,
        username: str,
        name: str,
    ) -> str:
        clean_username = validate_bot_username(username)
        async with service.client_session() as client:
            prompt = await self._open_description_picture_menu(
                client, clean_username, name
            )
            baseline = prompt
            await client.send_message("BotFather", "/empty")
            reply = await self._wait_change(client, baseline)
            if self._looks_like_error(reply.raw_text):
                raise ToolError(
                    "BOT_DESCRIPTION_PICTURE_CLEAR_FAILED",
                    f"BotFather 拒绝移除落地页图：{_sanitize(reply.raw_text)}",
                    status=409,
                )
            return _sanitize(reply.raw_text) or "落地页图已移除"

    async def regenerate_token(
        self,
        service: ChannelToolService,
        username: str,
        name: str,
        password: str | None = None,
    ) -> str:
        clean_username = validate_bot_username(username)
        async with service.client_session() as client:
            baseline = await self._latest(client)
            await client.send_message("BotFather", "/token")
            bots = await self._wait_change(client, baseline)
            button = self._find_button(
                bots,
                rf"{re.escape(clean_username)}|{re.escape(name)}",
            )
            if button is None:
                bots = await self._wait_for_button(
                    client, bots, rf"{re.escape(clean_username)}|{re.escape(name)}"
                )
                button = self._find_button(
                    bots,
                    rf"{re.escape(clean_username)}|{re.escape(name)}",
                )
            if button is None:
                raise ToolError(
                    "BOT_NOT_FOUND",
                    "BotFather 列表中找不到该机器人；可能已经转让",
                    status=404,
                )
            i, j, _ = button
            baseline = bots
            await bots.click(i, j, password=password)
            reply = await self._wait_change(client, baseline)
            token_match = BOT_TOKEN_RE.search(reply.raw_text)
            if token_match is not None:
                return token_match.group(1)

            confirm = self._find_button(reply, _YES_RE.pattern)
            if confirm is None:
                raise ToolError(
                    "BOT_TOKEN_FAILED",
                    f"BotFather 未返回新 token：{_sanitize(reply.raw_text)}",
                    status=502,
                )
            i, j, _ = confirm
            baseline = reply
            await reply.click(i, j, password=password)
            reply = await self._wait_change(client, baseline)
            token_match = BOT_TOKEN_RE.search(reply.raw_text)
            if token_match is None:
                raise ToolError(
                    "BOT_TOKEN_FAILED",
                    f"BotFather 未返回新 token：{_sanitize(reply.raw_text)}",
                    status=502,
                )
            return token_match.group(1)

    async def transfer_bot(
        self,
        service: ChannelToolService,
        username: str,
        name: str,
        target: str,
        password: str,
    ) -> str:
        clean_username = validate_bot_username(username)
        clean_target = (target or "").strip().lstrip("@")
        if not clean_target:
            raise ToolError("BOT_TARGET_REQUIRED", "请输入目标用户 @username")
        if not password:
            raise ToolError(
                "TWOFA_REQUIRED",
                "转让机器人必须填写所有者账号的两步验证密码",
                status=400,
            )
        async with service.client_session() as client:
            baseline = await self._latest(client)
            await client.send_message("BotFather", "/mybots")
            bots = await self._wait_change(client, baseline)
            button = self._find_button(
                bots,
                rf"{re.escape(clean_username)}|{re.escape(name)}",
            )
            if button is None:
                bots = await self._wait_for_button(
                    client, bots, rf"{re.escape(clean_username)}|{re.escape(name)}"
                )
                button = self._find_button(
                    bots,
                    rf"{re.escape(clean_username)}|{re.escape(name)}",
                )
            if button is None:
                raise ToolError(
                    "BOT_NOT_FOUND",
                    "BotFather 列表中找不到该机器人；可能已经转让",
                    status=404,
                )
            i, j, _ = button
            baseline = bots
            await bots.click(i, j)

            menu = await self._wait_for_button(client, baseline, "transfer")
            transfer_button = self._find_button(menu, "transfer")
            if transfer_button is None:
                raise ToolError(
                    "BOT_TRANSFER_FAILED",
                    f"BotFather 没有显示转让入口：{_sanitize(menu.raw_text)}",
                    status=502,
                )
            i, j, _ = transfer_button
            baseline = menu
            await menu.click(i, j)

            prompt = await self._wait_change(client, baseline)
            baseline = prompt
            await client.send_message("BotFather", f"@{clean_target}")
            reply = await self._wait_change(client, baseline)
            if (
                self._looks_like_error(reply.raw_text)
                and self._find_button(reply, _YES_RE.pattern) is None
            ):
                raise ToolError(
                    "BOT_TRANSFER_FAILED",
                    f"BotFather 拒绝转让：{_sanitize(reply.raw_text)}",
                    status=409,
                )

            # BotFather asks the owner to confirm with a 2FA callback.
            for _ in range(3):
                confirm = self._find_button(reply, _YES_RE.pattern)
                if confirm is None:
                    if self._looks_like_success(reply.raw_text):
                        return _sanitize(reply.raw_text)
                    raise ToolError(
                        "BOT_TRANSFER_FAILED",
                        f"BotFather 没有返回成功结果：{_sanitize(reply.raw_text)}",
                        status=502,
                    )
                i, j, _ = confirm
                baseline = reply
                await reply.click(i, j, password=password)
                reply = await self._wait_change(client, baseline)
                if self._looks_like_success(reply.raw_text):
                    return _sanitize(reply.raw_text)
                if self._looks_like_error(reply.raw_text) and not reply.buttons:
                    raise ToolError(
                        "BOT_TRANSFER_FAILED",
                        f"BotFather 拒绝转让：{_sanitize(reply.raw_text)}",
                        status=409,
                    )
            raise ToolError(
                "BOT_TRANSFER_FAILED",
                f"BotFather 转让未完成：{_sanitize(reply.raw_text)}",
                status=502,
            )

    # ---- owned bot discovery -------------------------------------------

    async def list_owned_bots(
        self,
        service: ChannelToolService,
    ) -> list[dict[str, Any]]:
        """List every bot in BotFather's paginated /mybots menu.

        BotFather has no API for this: it shows a paginated inline keyboard
        (``<<`` / ``>>``). Tokens are fetched from each bot's API Token menu so
        the caller can validate the bot with getMe and store it.
        """
        async with service.client_session() as client:
            pages = await self._collect_bot_pages(client)
            if not pages:
                return []
            results: list[dict[str, Any]] = []
            seen: set[str] = set()
            for page_index, buttons in enumerate(pages):
                for _, _, label in buttons:
                    key = label.casefold()
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        token = await self._fetch_bot_token(
                            client, page_index, label
                        )
                    except ToolError as exc:
                        results.append(
                            {
                                "label": label,
                                "page": page_index,
                                "token": None,
                                "error": exc.message,
                            }
                        )
                        continue
                    results.append(
                        {
                            "label": label,
                            "page": page_index,
                            "token": token,
                        }
                    )
            return results

    async def _collect_bot_pages(self, client: Any) -> list[list[tuple[int, int, str]]]:
        message = await self._open_mybots(client)
        pages: list[list[tuple[int, int, str]]] = []
        seen_signatures: set[tuple[tuple[str, ...], ...]] = set()
        while message is not None and len(pages) < 50:
            signature = self._button_signature(message)
            if signature in seen_signatures:
                break
            seen_signatures.add(signature)
            bots = self._bot_buttons(message)
            if bots:
                pages.append(bots)
            next_button = self._find_button(message, _NEXT_PAGE_RE.pattern)
            if next_button is None:
                break
            i, j, _ = next_button
            baseline = message
            await message.click(i, j)
            message = await self._wait_change(client, baseline)
        return pages

    async def _fetch_bot_token(
        self,
        client: Any,
        page_index: int,
        label: str,
    ) -> str:
        message = await self._open_mybots(client)
        for _ in range(page_index):
            next_button = self._find_button(message, _NEXT_PAGE_RE.pattern)
            if next_button is None:
                raise ToolError(
                    "BOT_NOT_FOUND",
                    "BotFather 列表页数不足，找不到该机器人",
                    status=404,
                )
            i, j, _ = next_button
            baseline = message
            await message.click(i, j)
            message = await self._wait_change(client, baseline)

        button = self._find_button(message, rf"^{re.escape(label)}$")
        if button is None:
            button = self._find_button(message, re.escape(label))
        if button is None:
            raise ToolError(
                "BOT_NOT_FOUND",
                f"BotFather 列表中找不到 {label}",
                status=404,
            )
        i, j, _ = button
        baseline = message
        await message.click(i, j)
        menu = await self._wait_for_button(
            client, baseline, r"api token|bot settings|edit bot"
        )

        api_button = self._find_button(menu, r"api token")
        if api_button is None:
            settings_button = self._find_button(menu, r"bot settings")
            if settings_button is None:
                raise ToolError(
                    "BOT_TOKEN_MENU_MISSING",
                    f"BotFather 没有显示 {label} 的 API Token 入口",
                    status=502,
                )
            i, j, _ = settings_button
            baseline = menu
            await menu.click(i, j)
            menu = await self._wait_for_button(client, baseline, r"api token")
            api_button = self._find_button(menu, r"api token")
            if api_button is None:
                raise ToolError(
                    "BOT_TOKEN_MENU_MISSING",
                    f"BotFather 没有显示 {label} 的 API Token 入口",
                    status=502,
                )

        i, j, _ = api_button
        baseline = menu
        await menu.click(i, j)
        return await self._wait_for_token(client, baseline)

    async def _open_mybots(self, client: Any) -> Any:
        baseline = await self._latest(client)
        await client.send_message("BotFather", "/mybots")
        message = await self._wait_change(client, baseline)
        if message is None:
            raise ToolError(
                "BOTFATHER_TIMEOUT",
                "BotFather 没有返回机器人列表",
                status=504,
            )
        return message

    async def _wait_for_token(self, client: Any, baseline: Any) -> str:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        while loop.time() < deadline:
            latest = await self._latest(client)
            if latest is not None and (
                baseline is None
                or latest.id > baseline.id
                or (latest.raw_text or "") != (baseline.raw_text or "")
                or self._button_signature(latest)
                != self._button_signature(baseline)
            ):
                text = latest.raw_text or ""
                match = BOT_TOKEN_RE.search(text)
                if match is not None:
                    return match.group(1)
                if self._looks_like_error(text):
                    raise ToolError(
                        "BOT_TOKEN_FAILED",
                        f"BotFather 没有返回 API Token：{_sanitize(text)}",
                        status=502,
                    )
                baseline = latest
            await asyncio.sleep(self._poll)
        raise ToolError(
            "BOTFATHER_TIMEOUT",
            "等待 BotFather 返回 API Token 超时",
            status=504,
        )

    @classmethod
    def _bot_buttons(cls, message: Any) -> list[tuple[int, int, str]]:
        buttons: list[tuple[int, int, str]] = []
        for i, row in enumerate(message.buttons or []):
            for j, button in enumerate(row):
                text = (getattr(button, "text", "") or "").strip()
                if not text:
                    continue
                if _NEXT_PAGE_RE.match(text) or _PREV_PAGE_RE.match(text):
                    continue
                if text.casefold() in _NON_BOT_LABELS:
                    continue
                buttons.append((i, j, text))
        return buttons

    # ---- BotFather message helpers --------------------------------------

    @staticmethod
    async def _latest(client: Any) -> Any:
        messages = await client.get_messages("BotFather", limit=10)
        incoming = [
            message
            for message in messages
            if not message.out and (message.raw_text or message.buttons)
        ]
        if not incoming:
            return None
        return max(incoming, key=lambda message: message.id)

    async def _wait_change(
        self,
        client: Any,
        baseline: Any,
    ) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        while loop.time() < deadline:
            latest = await self._latest(client)
            if latest is not None and (
                baseline is None
                or latest.id > baseline.id
                or (latest.raw_text or "") != (baseline.raw_text or "")
                or self._button_signature(latest)
                != self._button_signature(baseline)
            ):
                return latest
            await asyncio.sleep(self._poll)
        raise ToolError(
            "BOTFATHER_TIMEOUT",
            "等待 BotFather 响应超时，请稍后重试",
            status=504,
        )

    async def _wait_for_token_or_error(
        self,
        client: Any,
        baseline: Any,
    ) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        while loop.time() < deadline:
            latest = await self._latest(client)
            if latest is not None and (
                baseline is None
                or latest.id > baseline.id
                or (latest.raw_text or "") != (baseline.raw_text or "")
            ):
                text = latest.raw_text or ""
                if BOT_TOKEN_RE.search(text):
                    return latest
                if self._looks_like_error(text):
                    raise ToolError(
                        "BOT_CREATE_FAILED",
                        f"BotFather: {_sanitize(text)}",
                        status=409,
                    )
                baseline = latest
            await asyncio.sleep(self._poll)
        raise ToolError(
            "BOTFATHER_TIMEOUT",
            "等待 BotFather 返回 token 超时",
            status=504,
        )

    async def _wait_for_button(
        self,
        client: Any,
        baseline: Any,
        pattern: str,
    ) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        while loop.time() < deadline:
            latest = await self._latest(client)
            if (
                latest is not None
                and self._find_button(latest, pattern) is not None
                and (
                    baseline is None
                    or latest.id >= baseline.id
                    or (latest.raw_text or "") != (baseline.raw_text or "")
                )
            ):
                return latest
            await asyncio.sleep(self._poll)
        raise ToolError(
            "BOTFATHER_TIMEOUT",
            "等待 BotFather 按钮超时，请稍后重试",
            status=504,
        )

    @staticmethod
    def _find_button(message: Any, pattern: str) -> tuple[int, int, str] | None:
        regex = re.compile(pattern, re.IGNORECASE)
        for i, row in enumerate(message.buttons or []):
            for j, button in enumerate(row):
                text = getattr(button, "text", "") or ""
                if text and regex.search(text):
                    return i, j, text
        return None

    @staticmethod
    def _button_signature(message: Any) -> tuple[tuple[str, ...], ...]:
        return tuple(
            tuple(getattr(button, "text", "") or "" for button in row)
            for row in (message.buttons or [])
        )

    @staticmethod
    def _looks_like_error(text: str) -> bool:
        lowered = (text or "").lower()
        return any(hint in lowered for hint in _ERROR_HINTS)

    @staticmethod
    def _looks_like_success(text: str) -> bool:
        lowered = (text or "").lower()
        return any(
            word in lowered
            for word in ("transferred", "successfully", "success", "done!")
        )
