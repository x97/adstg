from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import Request
from fastapi.responses import RedirectResponse

from app.channel_tool.bot_api import BotApiService
from app.channel_tool.service import ToolError

LOGIN_TOKEN_SETTING = "telegram_login_bot_token"
LOGIN_USERNAME_SETTING = "telegram_login_bot_username"
LOGIN_LEGACY_BOT_SETTING = "telegram_login_bot_row_id"
LOGIN_ALLOWED_SETTING = "telegram_login_allowed_ids"
_MAX_AUTH_AGE = 300
_WEBAPP_MAX_AUTH_AGE = 3600
_STATE_COOKIE = "tg_login_state"
_MAX_ALLOWED_IDS = 50
_TOKEN_PATTERN = re.compile(r"^(\d+):[A-Za-z0-9_-]{20,}$")


class TelegramLoginService:
    """Telegram OAuth login bound to a BotFather bot token."""

    def __init__(
        self,
        manager: Any,
        settings: Any = None,
        bot_api: Any = None,
    ) -> None:
        self._manager = manager
        self._settings = settings
        self._bot_api = bot_api
        if self._bot_api is None and settings is not None:
            self._bot_api = BotApiService(settings)

    @property
    def store(self) -> Any:
        return getattr(self._manager, "store", None)

    async def _legacy_bot(self) -> dict[str, Any] | None:
        store = self.store
        if store is None:
            return None
        raw = await store.get_web_setting(LOGIN_LEGACY_BOT_SETTING)
        if not raw:
            return None
        try:
            bot_row_id = int(raw)
        except ValueError:
            return None
        bot = await store.get_managed_bot(bot_row_id)
        if bot is None or bot.get("transferred_at"):
            return None
        token = str(bot.get("token") or "")
        bot_id = int(bot.get("bot_id") or 0) or self._bot_id_from_token(token)
        if not token or not bot_id:
            return None
        return {
            "token": token,
            "bot_id": bot_id,
            "username": str(bot.get("username") or ""),
            "legacy": True,
        }

    async def _bot(self) -> dict[str, Any] | None:
        store = self.store
        if store is None:
            return None
        token = await store.get_web_secret(LOGIN_TOKEN_SETTING)
        if not token:
            return await self._legacy_bot()
        bot_id = self._bot_id_from_token(token)
        if not bot_id:
            return None
        username = await store.get_web_setting(LOGIN_USERNAME_SETTING)
        return {
            "token": token,
            "bot_id": bot_id,
            "username": str(username or ""),
            "legacy": False,
        }

    @staticmethod
    def _bot_id_from_token(token: str) -> int:
        match = _TOKEN_PATTERN.match(token)
        if not match:
            return 0
        try:
            return int(match.group(1))
        except ValueError:
            return 0

    async def bot_credentials(self) -> dict[str, Any] | None:
        """Return the active login bot token/username for the portal bot."""
        return await self._bot()

    async def _allowed_ids(self) -> set[int]:
        store = self.store
        if store is None:
            return set()
        raw = await store.get_web_setting(LOGIN_ALLOWED_SETTING)
        allowed: set[int] = set()
        for part in str(raw or "").replace(",", " ").split():
            try:
                value = int(part)
            except ValueError:
                continue
            if value > 0:
                allowed.add(value)
        return allowed

    async def config(self) -> dict[str, Any]:
        bot = await self._bot()
        allowed_ids = await self._allowed_ids()
        return {
            "configured": bot is not None,
            "active": bot is not None and bool(allowed_ids),
            "bot_id": bot.get("bot_id") if bot else None,
            "bot_username": (bot.get("username") or None) if bot else None,
            "legacy": bool(bot.get("legacy")) if bot else False,
            "allowed_ids": sorted(allowed_ids),
        }

    @staticmethod
    def _parse_allowed_ids(raw: str) -> set[int]:
        parsed: set[int] = set()
        for part in raw.replace(",", " ").split():
            try:
                value = int(part)
            except ValueError:
                raise ToolError(
                    "TELEGRAM_LOGIN_IDS_INVALID",
                    "允许登录的用户 ID 必须是数字，用逗号或空格分隔",
                    status=400,
                ) from None
            if value <= 0:
                raise ToolError(
                    "TELEGRAM_LOGIN_IDS_INVALID",
                    "允许登录的用户 ID 必须是正整数",
                    status=400,
                )
            parsed.add(value)
        if len(parsed) > _MAX_ALLOWED_IDS:
            raise ToolError(
                "TELEGRAM_LOGIN_IDS_INVALID",
                f"最多允许 {_MAX_ALLOWED_IDS} 个用户 ID",
                status=400,
            )
        return parsed

    async def set_config(
        self,
        *,
        bot_token: str | None = None,
        allowed_ids: str | None = None,
        clear_token: bool = False,
    ) -> dict[str, Any]:
        store = self.store
        if store is None:
            raise ToolError(
                "TELEGRAM_LOGIN_UNAVAILABLE",
                "本机数据库尚未初始化",
                status=503,
            )
        if clear_token:
            await store.delete_web_setting(LOGIN_TOKEN_SETTING)
            await store.delete_web_setting(LOGIN_USERNAME_SETTING)
            await store.delete_web_setting(LOGIN_LEGACY_BOT_SETTING)
        elif bot_token is not None and bot_token.strip():
            token = bot_token.strip()
            if not _TOKEN_PATTERN.match(token):
                raise ToolError(
                    "TELEGRAM_LOGIN_TOKEN_INVALID",
                    "Bot Token 格式不正确，应为 123456789:AA... 的形式",
                    status=400,
                )
            if self._bot_api is None:
                raise ToolError(
                    "TELEGRAM_LOGIN_UNAVAILABLE",
                    "Bot API 服务不可用",
                    status=503,
                )
            info = await self._bot_api.get_me(token)
            token_bot_id = self._bot_id_from_token(token)
            if int(info.get("id") or 0) != token_bot_id:
                raise ToolError(
                    "TELEGRAM_LOGIN_TOKEN_INVALID",
                    "Bot Token 与机器人信息不一致",
                    status=400,
                )
            await store.set_web_secret(LOGIN_TOKEN_SETTING, token)
            await store.set_web_setting(
                LOGIN_USERNAME_SETTING, str(info.get("username") or "")
            )
            await store.delete_web_setting(LOGIN_LEGACY_BOT_SETTING)

        if allowed_ids is not None:
            parsed = self._parse_allowed_ids(allowed_ids)
            if parsed:
                await store.set_web_setting(
                    LOGIN_ALLOWED_SETTING,
                    " ".join(str(value) for value in sorted(parsed)),
                )
            else:
                await store.delete_web_setting(LOGIN_ALLOWED_SETTING)
        return await self.config()

    @staticmethod
    def origin(request: Request) -> str:
        configured = str(
            getattr(request.app.state.settings, "channel_tool_public_url", "")
        ).strip()
        if configured:
            parsed = urlsplit(configured)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
        return str(request.base_url).rstrip("/")

    async def start_url(
        self,
        request: Request,
        *,
        callback_path: str = "/api/auth/telegram/callback",
        state: str = "",
    ) -> str:
        bot = await self._bot()
        if bot is None:
            raise ToolError(
                "TELEGRAM_LOGIN_NOT_CONFIGURED",
                "尚未配置 Telegram 登录机器人",
                status=409,
            )
        origin = self.origin(request)
        callback = f"{origin}{callback_path}"
        if state:
            callback += "?" + urlencode({"state": state})
        params = {
            "bot_id": str(bot.get("bot_id") or ""),
            "origin": origin,
            "embed": "1",
            "return_to": callback,
        }
        return "https://oauth.telegram.org/auth?" + urlencode(params)

    async def start_response(self, request: Request, callback_path: str) -> RedirectResponse:
        state = secrets.token_urlsafe(32)
        response = RedirectResponse(
            await self.start_url(request, callback_path=callback_path, state=state),
            status_code=303,
        )
        response.set_cookie(
            _STATE_COOKIE, state, max_age=_MAX_AUTH_AGE, httponly=True, samesite="lax",
            secure=request.url.scheme == "https", path=callback_path.rsplit("/", 1)[0],
        )
        return response

    async def complete_browser_login(
        self, request: Request, data: dict[str, str], *, require_allowed: bool = True,
    ) -> dict[str, Any]:
        state = request.query_params.get("state", "")
        expected = request.cookies.get(_STATE_COOKIE, "")
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{43}", state)
            or not expected.isascii() or not hmac.compare_digest(state, expected)
        ):
            raise ToolError("TELEGRAM_LOGIN_INVALID", "登录请求已失效，请重新发起登录", status=400)
        user = await self.verify(data, require_allowed=require_allowed)
        now = int(time.time())
        state_key = hashlib.sha256(f"state:{state}".encode()).hexdigest()
        payload_key = hashlib.sha256(f"payload:{data['hash']}".encode()).hexdigest()
        if self.store is None or not await self.store.consume_telegram_login(
            state_key, payload_key, max(now, int(user["auth_date"])) + _MAX_AUTH_AGE, now,
        ):
            raise ToolError("TELEGRAM_LOGIN_INVALID", "登录请求已使用，请重新发起登录", status=400)
        return user

    async def complete_webapp_login(self, init_data: str) -> dict[str, Any]:
        user = await self.verify_webapp(init_data, require_allowed=False)
        payload_hash = dict(parse_qsl(init_data, keep_blank_values=True))["hash"]
        key = hashlib.sha256(f"webapp:{payload_hash}".encode()).hexdigest()
        now = int(time.time())
        # The store consumes a pair to distinguish the browser challenge and the
        # credential. Mini Apps only have a signed credential.
        if self.store is None or not await self.store.consume_telegram_login(
            key, key, max(now, int(user["auth_date"])) + _WEBAPP_MAX_AUTH_AGE, now,
        ):
            raise ToolError("TELEGRAM_LOGIN_INVALID", "请重新从 Telegram 打开小程序", status=400)
        return user

    async def verify(
        self, query: dict[str, str], *, require_allowed: bool = True
    ) -> dict[str, Any]:
        bot = await self._bot()
        if bot is None:
            raise ToolError(
                "TELEGRAM_LOGIN_NOT_CONFIGURED",
                "尚未配置 Telegram 登录机器人",
                status=409,
            )
        received_hash = str(query.get("hash") or "").strip()
        if not received_hash:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram 登录缺少签名",
                status=400,
            )
        data = {
            key: value
            for key, value in query.items()
            if key != "hash" and value is not None
        }
        check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
        token = str(bot.get("token") or "")
        secret = hashlib.sha256(token.encode("utf-8")).digest()
        expected = hmac.new(
            secret, check_string.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, received_hash):
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram 登录签名校验失败",
                status=400,
            )
        try:
            auth_date = int(data.get("auth_date") or "0")
        except ValueError:
            auth_date = 0
        now = int(time.time())
        if auth_date <= 0 or now - auth_date > _MAX_AUTH_AGE or auth_date > now + 60:
            raise ToolError(
                "TELEGRAM_LOGIN_EXPIRED",
                "Telegram 登录已过期，请重新登录",
                status=400,
            )
        try:
            tg_user_id = int(data.get("id") or "0")
        except ValueError:
            tg_user_id = 0
        if tg_user_id <= 0:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram 登录用户信息不完整",
                status=400,
            )
        if require_allowed:
            allowed_ids = await self._allowed_ids()
            if not allowed_ids or tg_user_id not in allowed_ids:
                raise ToolError(
                    "TELEGRAM_LOGIN_FORBIDDEN",
                    "该 Telegram 用户未被允许登录",
                    status=403,
                )
        return {
            "id": tg_user_id,
            "first_name": str(data.get("first_name") or ""),
            "last_name": str(data.get("last_name") or ""),
            "username": str(data.get("username") or ""),
            "photo_url": str(data.get("photo_url") or ""),
            "auth_date": auth_date,
        }

    async def verify_webapp(
        self, init_data: str, *, require_allowed: bool = True
    ) -> dict[str, Any]:
        """Validate Telegram Mini App ``initData`` and return its user.

        Telegram signs WebApp initData with a secret key derived from the bot
        token: ``HMAC_SHA256(bot_token, key="WebAppData")``.  The check string
        is the sorted ``key=value`` list excluding ``hash``.
        """
        bot = await self._bot()
        if bot is None:
            raise ToolError(
                "TELEGRAM_LOGIN_NOT_CONFIGURED",
                "尚未配置 Telegram 登录机器人",
                status=409,
            )
        raw = (init_data or "").strip()
        if not raw:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram Mini App 登录数据为空",
                status=400,
            )
        if len(raw) > 8192:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram Mini App 登录数据过大",
                status=400,
            )
        try:
            pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram Mini App 登录数据不合法",
                status=400,
            ) from None
        data: dict[str, str] = {}
        for key, value in pairs:
            if key in data:
                raise ToolError(
                    "TELEGRAM_LOGIN_INVALID",
                    "Telegram Mini App 登录数据不合法",
                    status=400,
                )
            data[key] = value
        received_hash = str(data.pop("hash", "")).strip()
        if not received_hash:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram Mini App 登录缺少签名",
                status=400,
            )
        check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
        token = str(bot.get("token") or "")
        secret = hmac.new(
            b"WebAppData", token.encode("utf-8"), hashlib.sha256
        ).digest()
        expected = hmac.new(
            secret, check_string.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, received_hash):
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram Mini App 登录签名校验失败",
                status=400,
            )
        try:
            auth_date = int(data.get("auth_date") or "0")
        except ValueError:
            auth_date = 0
        now = int(time.time())
        if auth_date <= 0 or now - auth_date > _WEBAPP_MAX_AUTH_AGE or auth_date > now + 60:
            raise ToolError(
                "TELEGRAM_LOGIN_EXPIRED",
                "Telegram Mini App 登录已过期，请重新打开",
                status=400,
            )
        try:
            profile = json.loads(str(data.get("user") or ""))
        except (TypeError, ValueError):
            profile = None
        if not isinstance(profile, dict):
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram Mini App 登录用户信息不完整",
                status=400,
            )
        try:
            tg_user_id = int(profile.get("id") or 0)
        except (TypeError, ValueError):
            tg_user_id = 0
        if tg_user_id <= 0:
            raise ToolError(
                "TELEGRAM_LOGIN_INVALID",
                "Telegram Mini App 登录用户信息不完整",
                status=400,
            )
        if require_allowed:
            allowed_ids = await self._allowed_ids()
            if not allowed_ids or tg_user_id not in allowed_ids:
                raise ToolError(
                    "TELEGRAM_LOGIN_FORBIDDEN",
                    "该 Telegram 用户未被允许登录",
                    status=403,
                )
        return {
            "id": tg_user_id,
            "first_name": str(profile.get("first_name") or ""),
            "last_name": str(profile.get("last_name") or ""),
            "username": str(profile.get("username") or ""),
            "photo_url": str(profile.get("photo_url") or ""),
            "auth_date": auth_date,
        }
