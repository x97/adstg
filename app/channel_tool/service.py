"""Telethon-backed service for the local channel tool.

The service owns exactly one Telegram user session and serialises every
Telethon call with a single asyncio lock.  It only handles one channel
operation at a time, which matches the operator workflow this tool targets.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import re
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import structlog
from telethon import TelegramClient, functions, utils
from telethon.errors import (
    ApiIdInvalidError,
    AuthKeyDuplicatedError,
    AuthKeyUnregisteredError,
    ChannelPrivateError,
    ChatAdminRequiredError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberBannedError,
    PhoneNumberInvalidError,
    RPCError,
    SessionPasswordNeededError,
    SessionRevokedError,
    UserAlreadyParticipantError,
    UserDeactivatedError,
    UsernameInvalidError,
    UsernameNotModifiedError,
    UsernameNotOccupiedError,
    UsernameOccupiedError,
    UserNotParticipantError,
    UserPrivacyRestrictedError,
)
from telethon.password import compute_check
from telethon.sessions import MemorySession, Session, StringSession
from telethon.tl.custom.button import Button
from telethon.tl.types import (
    Channel,
    ChannelParticipantBanned,
    ChannelParticipantLeft,
    ChatAdminRights,
    ChatPhotoEmpty,
    InputChatUploadedPhoto,
    InputCheckPasswordEmpty,
    PeerChannel,
    PeerUser,
    PhotoEmpty,
    UpdateChannel,
    User,
    UserProfilePhotoEmpty,
)

from app.channel_tool import posts
from app.channel_tool.proxy import parse_proxy_url
from app.channel_tool.store import ChannelStore
from app.config import Settings
from app.services.posting import OutgoingPost

logger = structlog.get_logger(__name__)

_SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_PHONE_RE = re.compile(r"^\+[1-9]\d{5,14}$")
_CHANNEL_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
MAX_PHOTO_BYTES = 10 * 1024 * 1024
_DIALOG_CACHE_SECONDS = 30.0
_THUMB_CACHE_SECONDS = 300.0
_THUMB_CACHE_MAX_ITEMS = 64
_THUMB_CACHE_MAX_BYTES = 2 * 1024 * 1024


# ---- shared session helpers (used by ChannelToolService and AccountManager) ----


def session_dir(settings: Settings) -> Path:
    path = Path(settings.channel_tool_session_dir).expanduser()
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise ToolError(
            "SESSION_DIR_ERROR", f"无法创建会话目录：{exc}", status=500
        ) from exc
    with suppress(OSError):
        path.chmod(0o700)
    return path


def session_path(settings: Settings, name: str) -> Path:
    clean_name = validate_session_name(name)
    base = session_dir(settings).resolve()
    path = (base / f"{clean_name}.session").resolve()
    if path.parent != base:
        raise ToolError("INVALID_SESSION_NAME", "会话名非法")
    return path


def list_session_names(settings: Settings) -> list[str]:
    base = session_dir(settings)
    names: list[str] = []
    for path in base.glob("*.session"):
        if not path.is_file() or path.is_symlink():
            continue
        name = path.name[: -len(".session")]
        if _SESSION_NAME_RE.fullmatch(name) and name not in names:
            names.append(name)
    return sorted(names)


def chmod_session_files(settings: Settings, name: str) -> None:
    base = session_dir(settings)
    for path in base.glob(f"{name}.session*"):
        if path.is_file():
            with suppress(OSError):
                path.chmod(0o600)


def delete_session_files(settings: Settings, name: str) -> None:
    base = session_dir(settings)
    for path in base.glob(f"{name}.session*"):
        if path.is_file():
            with suppress(OSError):
                path.unlink()


class ToolError(Exception):
    """An expected tool error with a safe, user-facing Chinese message."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        wait_seconds: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.wait_seconds = wait_seconds
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.wait_seconds is not None:
            payload["wait_seconds"] = self.wait_seconds
        if self.details:
            payload["details"] = self.details
        return payload


def translate_exception(exc: Exception) -> ToolError:
    """Map Telethon/network errors to safe Chinese messages."""
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, FloodWaitError):
        seconds = int(getattr(exc, "seconds", 0) or 0)
        return ToolError(
            "FLOOD_WAIT",
            f"操作过于频繁，请等待 {seconds} 秒后重试",
            status=429,
            wait_seconds=seconds,
        )
    if isinstance(exc, PhoneCodeInvalidError):
        return ToolError("PHONE_CODE_INVALID", "验证码错误，请重新输入")
    if isinstance(exc, PhoneCodeExpiredError):
        return ToolError("PHONE_CODE_EXPIRED", "验证码已过期，请重新发送")
    if isinstance(exc, PhoneNumberInvalidError):
        return ToolError(
            "PHONE_INVALID",
            "手机号格式不正确，请使用国际格式（例如 +8613800138000）",
        )
    if isinstance(exc, PhoneNumberBannedError):
        return ToolError("PHONE_BANNED", "该手机号已被 Telegram 封禁", status=403)
    if isinstance(exc, PasswordHashInvalidError):
        return ToolError("PASSWORD_INVALID", "Telegram 两步验证密码错误，请重试")
    if isinstance(exc, SessionPasswordNeededError):
        return ToolError("PASSWORD_REQUIRED", "该账号开启了两步验证，请输入密码", status=409)
    if isinstance(exc, UserPrivacyRestrictedError):
        return ToolError(
            "TARGET_PRIVACY_RESTRICTED",
            "对方隐私设置不允许被拉入频道；请让对方先联系登录账号或调整隐私设置",
            status=403,
        )
    if isinstance(exc, ChatAdminRequiredError):
        return ToolError("ADMIN_REQUIRED", "当前账号没有执行该操作的权限", status=403)
    if isinstance(exc, ChannelPrivateError):
        return ToolError(
            "CHANNEL_PRIVATE",
            "无法访问该频道，请确认账号仍是成员或管理员",
            status=403,
        )
    if isinstance(exc, UsernameOccupiedError):
        return ToolError("USERNAME_TAKEN", "该公开链接已被其他账号占用", status=400)
    if isinstance(exc, UsernameNotModifiedError):
        return ToolError("USERNAME_UNCHANGED", "新公开链接与当前相同")
    if isinstance(exc, (UsernameNotOccupiedError, UsernameInvalidError)):
        return ToolError("USERNAME_NOT_FOUND", "用户名不存在或无效", status=404)
    if isinstance(exc, UserAlreadyParticipantError):
        return ToolError("ALREADY_PARTICIPANT", "目标用户已经在频道内")
    if isinstance(exc, ApiIdInvalidError):
        return ToolError(
            "API_ID_INVALID",
            "API ID / API Hash 无效，请检查该账号的登录信息（从 my.telegram.org 获取）",
            status=400,
        )
    if isinstance(exc, AuthKeyDuplicatedError):
        return ToolError(
            "SESSION_DUPLICATED",
            "同一会话在别处被使用，Telegram 已使其失效；请重新登录，且不要多开",
            status=409,
        )
    if isinstance(exc, (AuthKeyUnregisteredError, SessionRevokedError)):
        return ToolError("SESSION_INVALID", "Telegram 会话已失效，请重新登录", status=409)
    if isinstance(exc, UserDeactivatedError):
        return ToolError("USER_DEACTIVATED", "该 Telegram 账号已停用或注销")
    if isinstance(exc, TimeoutError):
        return ToolError("TIMEOUT", "操作超时，请检查网络/代理后重试", status=504)
    if isinstance(exc, OSError):
        return ToolError(
            "NETWORK_ERROR",
            "无法连接 Telegram，请检查网络或 TELEGRAM_PROXY",
            status=502,
        )
    if isinstance(exc, RPCError):
        # Do not echo arbitrary RPC details (they can include request data);
        # the exception class name is safe and useful for troubleshooting.
        return ToolError(
            "TELEGRAM_ERROR",
            f"Telegram 返回错误（{type(exc).__name__}），请稍后重试",
            status=502,
        )
    if isinstance(exc, ValueError):
        message = str(exc)
        if "Request was unsuccessful" in message:
            # Telethon's generic wrapper for a request-level Telegram/network
            # failure.  It is NOT an invalid phone/API credential.
            return ToolError(
                "TELEGRAM_TEMPORARY",
                "Telegram 暂时无法完成请求（网络或频率限制），请稍后重试；"
                "如果持续失败，请检查代理/网络，或等待 FloodWait 结束",
                status=503,
            )
        if "API ID or Hash cannot be empty" in message:
            return ToolError(
                "API_CREDENTIALS_REQUIRED",
                "请填写该账号的 API ID / API Hash",
                status=400,
            )
        return ToolError(
            "INVALID_REQUEST",
            "请求参数无效，请检查输入",
            status=400,
        )
    return ToolError("INTERNAL", "操作失败，请查看服务端日志", status=500)


def validate_session_name(value: str) -> str:
    name = (value or "").strip()
    if not _SESSION_NAME_RE.fullmatch(name):
        raise ToolError(
            "INVALID_SESSION_NAME",
            "会话名只能包含字母、数字、下划线和短横线，长度 1-32",
        )
    return name


def normalize_phone(value: str) -> str:
    phone = re.sub(r"[\s\-()]", "", value or "")
    if not _PHONE_RE.fullmatch(phone):
        raise ToolError(
            "INVALID_PHONE",
            "手机号格式不正确，请使用国际格式（例如 +8613800138000）",
        )
    return phone


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    if len(phone) <= 7:
        return f"{phone[:2]}****"
    return f"{phone[:3]}****{phone[-4:]}"


def build_creator_request(channel: Any, user: Any, password: Any) -> Any:
    """Use the channel request on older Telethon, the messages request on 1.45."""
    channels_request = getattr(functions.channels, "EditCreatorRequest", None)
    if channels_request is not None:
        return channels_request(channel=channel, user_id=user, password=password)
    return functions.messages.EditChatCreatorRequest(
        peer=channel, user_id=user, password=password
    )


def build_about_request(channel: Any, about: str) -> Any:
    """Use channels.EditAbout on older Telethon, messages.EditChatAbout on 1.45."""
    channels_request = getattr(functions.channels, "EditAboutRequest", None)
    if channels_request is not None:
        return channels_request(channel=channel, about=about)
    return functions.messages.EditChatAboutRequest(peer=channel, about=about)


def full_admin_rights() -> ChatAdminRights:
    rights: dict[str, bool] = {
        "change_info": True,
        "post_messages": True,
        "edit_messages": True,
        "delete_messages": True,
        "ban_users": True,
        "invite_users": True,
        "pin_messages": True,
        "add_admins": True,
        "manage_call": True,
        "other": True,
    }
    try:
        return ChatAdminRights(**rights, manage_topics=True)
    except TypeError:  # pragma: no cover - very old Telethon
        return ChatAdminRights(**rights)


def _validate_title(value: str) -> str:
    title = (value or "").strip()
    if not title:
        raise ToolError("TITLE_REQUIRED", "频道名称不能为空")
    if len(title) > 128:
        raise ToolError("TITLE_TOO_LONG", "频道名称不能超过 128 个字符")
    return title


def _validate_about(value: str) -> str:
    about = (value or "").strip()
    if len(about) > 255:
        raise ToolError("ABOUT_TOO_LONG", "频道简介不能超过 255 个字符")
    return about


def normalize_channel_username(value: str) -> str:
    raw = (value or "").strip()
    lower = raw.lower()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if lower.startswith(prefix):
            raw = raw[len(prefix):]
            break
    raw = raw.split("/", 1)[0].split("?", 1)[0].strip().lstrip("@")
    if not _CHANNEL_USERNAME_RE.fullmatch(raw):
        raise ToolError(
            "USERNAME_INVALID",
            "频道公开链接必须是 5–32 位字母、数字或下划线，并以字母开头",
            status=400,
        )
    return raw


def _looks_like_image(data: bytes) -> bool:
    if data.startswith(b"\xff\xd8\xff"):
        return True
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def _image_media_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _profile_photo_missing(entity: Any) -> bool:
    photo = getattr(entity, "photo", None)
    return photo is None or isinstance(
        photo, (PhotoEmpty, ChatPhotoEmpty, UserProfilePhotoEmpty)
    )


def _validate_photo(data: bytes) -> None:
    if not data:
        raise ToolError("PHOTO_EMPTY", "头像文件为空")
    if len(data) > MAX_PHOTO_BYTES:
        raise ToolError("PHOTO_TOO_LARGE", "头像不能超过 10 MB")
    if not _looks_like_image(data):
        raise ToolError("PHOTO_INVALID", "头像必须是 JPEG、PNG 或 WebP 图片")


def _safe_filename(name: str | None) -> str:
    base = Path(name or "photo.jpg").name
    if not base or base in {".", ".."}:
        base = "photo.jpg"
    return base[:100]


def _normalize_channel_id(value: int) -> int:
    if value < 0:
        text = str(value)
        if text.startswith("-100"):
            return int(text[4:])
        raise ToolError("CHANNEL_INVALID", "频道数字 ID 格式不正确")
    if value == 0:
        raise ToolError("CHANNEL_INVALID", "频道数字 ID 格式不正确")
    return value


def _channel_from_updates(updates: Any) -> Channel | None:
    for chat in getattr(updates, "chats", None) or []:
        if isinstance(chat, Channel):
            return chat
    return None


def _channel_id_from_updates(updates: Any) -> int | None:
    for update in getattr(updates, "updates", None) or []:
        if isinstance(update, UpdateChannel):
            channel_id = getattr(update, "channel_id", None)
            if channel_id:
                return int(channel_id)
    return None


@dataclass(frozen=True)
class AccountInfo:
    id: int
    first_name: str
    last_name: str
    username: str | None
    phone_masked: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "username": self.username,
            "phone_masked": self.phone_masked,
        }


@dataclass(frozen=True)
class ChannelInfo:
    id: int
    title: str
    username: str | None
    megagroup: bool
    is_owner: bool

    @property
    def kind(self) -> str:
        return "supergroup" if self.megagroup else "channel"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "username": self.username,
            "kind": self.kind,
            "is_owner": self.is_owner,
        }


class ChannelToolService:
    """One Telethon user session, one lock, one active channel operation."""

    def __init__(self, settings: Settings, store: ChannelStore | None = None) -> None:
        self._settings = settings
        self._store = store
        self._client: TelegramClient | None = None
        self._me: AccountInfo | None = None
        self._me_entity: User | None = None
        self._step = "disconnected"
        self._phone: str | None = None
        self._phone_code_hash: str | None = None
        self._session_name: str | None = None
        self._has_2fa: bool | None = None
        self._api_id: int | None = None
        self._api_hash: str | None = None
        self._lock = asyncio.Lock()
        self._dialogs_cache: tuple[float, list[Any]] | None = None
        self._photo_cache: dict[int, tuple[float, bytes]] = {}
        self._thumb_cache: dict[tuple[int, int], tuple[float, bytes]] = {}

    # ---- sessions / config ------------------------------------------------

    def _session_dir(self) -> Path:
        return session_dir(self._settings)

    def _session_path(self, name: str) -> Path:
        return session_path(self._settings, name)

    def list_sessions(self) -> list[str]:
        return list_session_names(self._settings)

    def set_credentials(self, api_id: int, api_hash: str) -> None:
        try:
            clean_id = int(api_id)
        except (TypeError, ValueError) as exc:
            raise ToolError(
                "INVALID_API_CREDENTIALS", "API ID 必须是数字", status=400
            ) from exc
        clean_hash = str(api_hash or "").strip()
        if clean_id <= 0 or not clean_hash:
            raise ToolError(
                "INVALID_API_CREDENTIALS",
                "请填写有效的 API ID 和 API Hash（从 my.telegram.org 获取）",
                status=400,
            )
        self._api_id = clean_id
        self._api_hash = clean_hash

    def has_credentials(self) -> bool:
        return bool(self._api_id and self._api_hash)

    def _api_credentials(self) -> tuple[int, str]:
        if not self._api_id or not self._api_hash:
            raise ToolError(
                "API_CREDENTIALS_REQUIRED",
                "请先输入该账号的 API ID / API Hash（从 my.telegram.org 获取）",
                status=400,
            )
        return self._api_id, self._api_hash

    def _config_ready(self) -> bool:
        return self.has_credentials()

    def _build_client(
        self,
        session: str | Path | Session,
        *,
        request_retries: int = 0,
    ) -> TelegramClient:
        api_id, api_hash = self._api_credentials()
        try:
            proxy = parse_proxy_url(self._settings.telegram_proxy)
        except ValueError as exc:
            raise ToolError(
                "PROXY_INVALID", f"TELEGRAM_PROXY 配置无效：{exc}", status=500
            ) from exc
        session_value: str | Session = (
            str(session) if isinstance(session, Path) else session
        )
        return TelegramClient(
            session_value,
            api_id,
            api_hash,
            proxy=proxy,
            timeout=20,
            request_retries=request_retries,
            connection_retries=3,
            flood_sleep_threshold=0,
            device_model="AutoTgPost Channel Tool",
            system_version="1.0",
            app_version="1.0",
        )

    # ---- helpers ----------------------------------------------------------

    async def _with_timeout(self, awaitable: Any, seconds: float = 60.0) -> Any:
        try:
            return await asyncio.wait_for(awaitable, timeout=seconds)
        except TimeoutError as exc:
            raise ToolError(
                "TIMEOUT", "操作超时，请检查网络/代理后重试", status=504
            ) from exc

    @staticmethod
    async def _safe_disconnect(client: TelegramClient | None) -> None:
        if client is None:
            return
        with suppress(Exception):
            await client.disconnect()

    def _chmod_session(self, name: str) -> None:
        chmod_session_files(self._settings, name)

    def _delete_session_files(self, name: str) -> None:
        delete_session_files(self._settings, name)

    @asynccontextmanager
    async def client_session(self) -> Any:
        """Yield the authorized client while holding the account lock."""
        async with self._lock:
            yield self._require_authorized()

    async def public_profile(self, ref: str) -> dict[str, Any]:
        """Resolve any public channel or bot for a promotion preview.

        Unlike Ads targeting, this does not require the object to be eligible
        for ad placement, so a small channel or a bot can still provide its
        name and avatar.  The avatar is returned as an inline data URL because
        it is displayed only in the local preview.
        """
        async with self._lock:
            client = self._require_authorized()
            value = (ref or "").strip()
            if value.startswith(
                ("https://t.me/", "http://t.me/", "t.me/")
            ):
                value = self._parse_tme_link(value)
            if not value:
                raise ToolError(
                    "PROMOTE_LINK_REQUIRED",
                    "请填写推广链接",
                    status=400,
                )
            if not value.startswith("@") and not value.lstrip("-").isdigit():
                value = f"@{value}"
            try:
                entity = await self._with_timeout(
                    client.get_entity(value), 30
                )
            except (
                UsernameNotOccupiedError,
                UsernameInvalidError,
                ValueError,
            ) as exc:
                raise ToolError(
                    "PROMOTE_PROFILE_NOT_FOUND",
                    "找不到该推广频道或机器人，请确认链接是公开的",
                    status=404,
                ) from exc

            if isinstance(entity, Channel):
                if getattr(entity, "megagroup", False) or getattr(
                    entity, "gigagroup", False
                ):
                    raise ToolError(
                        "PROMOTE_NOT_CHANNEL_OR_BOT",
                        "推广链接仅支持公开频道或机器人，不支持群组链接",
                        status=400,
                    )
                kind = "channel"
                title = str(getattr(entity, "title", "") or "")
            elif isinstance(entity, User) and getattr(entity, "bot", False):
                kind = "bot"
                title = " ".join(
                    part
                    for part in (
                        getattr(entity, "first_name", "") or "",
                        getattr(entity, "last_name", "") or "",
                    )
                    if part
                )
            elif isinstance(entity, User):
                raise ToolError(
                    "PROMOTE_NOT_CHANNEL_OR_BOT",
                    "推广链接仅支持公开频道或机器人，不支持个人账号",
                    status=400,
                )
            else:
                raise ToolError(
                    "PROMOTE_NOT_CHANNEL_OR_BOT",
                    "推广链接仅支持公开频道或机器人，不支持群组、私密频道或个人账号",
                    status=400,
                )
            username = str(getattr(entity, "username", "") or "")
            if not username:
                raise ToolError(
                    "PROMOTE_NOT_CHANNEL_OR_BOT",
                    "推广链接仅支持公开频道或机器人，不支持私密频道",
                    status=400,
                )
            photo_data = b""
            if getattr(entity, "photo", None) is not None:
                buffer = BytesIO()
                try:
                    await self._with_timeout(
                        client.download_profile_photo(
                            entity,
                            file=buffer,
                            download_big=False,
                        ),
                        60,
                    )
                except (RPCError, OSError):
                    photo_data = b""
                else:
                    photo_data = buffer.getvalue()
            photo_url = ""
            if 0 < len(photo_data) <= 512 * 1024:
                media_type = (
                    "image/png"
                    if photo_data.startswith(b"\x89PNG\r\n\x1a\n")
                    else "image/jpeg"
                )
                encoded = base64.b64encode(photo_data).decode("ascii")
                photo_url = f"data:{media_type};base64,{encoded}"
            return {
                "id": int(getattr(entity, "id", 0) or 0),
                "kind": kind,
                "title": title or username or ref,
                "username": username,
                "photo_url": photo_url,
            }

    async def bot_photos(self, username: str) -> dict[str, Any]:
        """Fetch a bot's avatar and BotFather description picture in one pass."""
        result: dict[str, Any] = {
            "avatar": None,
            "avatar_media_type": None,
            "avatar_fetched": False,
            "description_picture": None,
            "description_picture_media_type": None,
            "description_picture_fetched": False,
            "description_picture_animated": False,
            "warnings": [],
        }
        async with self._lock:
            client = self._require_authorized()
            entity = await self._with_timeout(client.get_entity(username), 30)

            if _profile_photo_missing(entity):
                result["avatar_fetched"] = True
            else:
                buffer = BytesIO()
                try:
                    await self._with_timeout(
                        client.download_profile_photo(
                            entity,
                            file=buffer,
                            download_big=False,
                        ),
                        60,
                    )
                except FloodWaitError:
                    raise
                except (RPCError, OSError):
                    result["warnings"].append("无法读取机器人头像")
                else:
                    data = buffer.getvalue()
                    result["avatar"] = data or None
                    result["avatar_media_type"] = (
                        _image_media_type(data) if data else None
                    )
                    result["avatar_fetched"] = True

            try:
                full = await self._with_timeout(
                    client(
                        functions.users.GetFullUserRequest(
                            utils.get_input_user(entity)
                        )
                    ),
                    30,
                )
            except FloodWaitError:
                raise
            except Exception:  # noqa: BLE001 - landing picture is optional
                result["warnings"].append("无法读取机器人落地页图")
            else:
                bot_info = getattr(full.full_user, "bot_info", None)
                photo = getattr(bot_info, "description_photo", None)
                if photo is None:
                    result["description_picture_animated"] = (
                        getattr(bot_info, "description_document", None)
                        is not None
                    )
                    result["description_picture_fetched"] = True
                else:
                    buffer = BytesIO()
                    try:
                        await self._with_timeout(
                            client.download_media(photo, file=buffer),
                            60,
                        )
                    except FloodWaitError:
                        raise
                    except Exception:  # noqa: BLE001
                        result["warnings"].append(
                            "无法读取机器人落地页图"
                        )
                    else:
                        data = buffer.getvalue()
                        result["description_picture"] = data or None
                        result["description_picture_media_type"] = (
                            _image_media_type(data) if data else None
                        )
                        result["description_picture_fetched"] = True
        return result

    async def bot_photo(self, username: str) -> bytes:
        async with self._lock:
            client = self._require_authorized()
            entity = await self._with_timeout(client.get_entity(username), 30)
            buffer = BytesIO()
            await self._with_timeout(
                client.download_profile_photo(
                    entity,
                    file=buffer,
                    download_big=False,
                ),
                60,
            )
            data = buffer.getvalue()
            if not data:
                raise ToolError("NO_PHOTO", "该机器人没有头像", status=404)
            return data

    async def bot_description_picture(self, username: str) -> bytes:
        """Fetch the BotFather description picture shown above the bot bio."""
        async with self._lock:
            client = self._require_authorized()
            entity = await self._with_timeout(client.get_entity(username), 30)
            full = await self._with_timeout(
                client(
                    functions.users.GetFullUserRequest(utils.get_input_user(entity))
                ),
                30,
            )
            bot_info = getattr(full.full_user, "bot_info", None)
            photo = getattr(bot_info, "description_photo", None)
            if photo is None:
                if getattr(bot_info, "description_document", None) is not None:
                    raise ToolError(
                        "DESCRIPTION_PICTURE_ANIMATED",
                        "当前机器人落地页图是动图/视频，暂不支持预览",
                        status=415,
                    )
                raise ToolError(
                    "NO_DESCRIPTION_PICTURE",
                    "该机器人还没有落地页图",
                    status=404,
                )
            buffer = BytesIO()
            await self._with_timeout(
                client.download_media(photo, file=buffer),
                60,
            )
            data = buffer.getvalue()
            if not data:
                raise ToolError(
                    "NO_DESCRIPTION_PICTURE",
                    "该机器人还没有落地页图",
                    status=404,
                )
            return data

    async def _is_user_authorized(self, client: TelegramClient) -> bool:
        """Telethon <=1.45 returns bool; 1.46+ returns an awaitable."""
        result = client.is_user_authorized()
        if inspect.isawaitable(result):
            return bool(await result)
        return bool(result)

    async def _existing_session(
        self,
        name: str,
    ) -> tuple[str | Path | Session | None, bool]:
        if self._store is not None:
            session_string = await self._store.get_session_string(name)
            if session_string:
                return StringSession(session_string), True
        path = self._session_path(name)
        if path.exists():
            return path, True
        return None, False

    async def _persist_session(
        self,
        client: TelegramClient,
        name: str,
    ) -> None:
        """Save the authorized session string only after a successful login."""
        if self._store is None:
            # Compatibility for unit tests / callers without the SQLite store.
            self._chmod_session(name)
            return
        try:
            session_string = StringSession.save(client.session)
        except Exception as exc:
            raise ToolError(
                "SESSION_SAVE_FAILED",
                "登录成功但生成会话失败，请重试",
                status=500,
            ) from exc
        if not session_string:
            raise ToolError(
                "SESSION_SAVE_FAILED",
                "登录成功但会话为空，请重试",
                status=500,
            )
        try:
            await self._store.save_session_string(name, session_string)
        except Exception as exc:
            raise ToolError(
                "SESSION_SAVE_FAILED",
                "登录成功但保存会话失败，请重试",
                status=500,
            ) from exc
        # A legacy file can now be removed; the database is authoritative.
        self._delete_session_files(name)
        # Login requests benefit from Telethon's internal retries; regular
        # channel operations keep the conservative single-attempt behaviour.
        client._request_retries = 0  # type: ignore[attr-defined]

    async def _drop_persisted_session(self, name: str) -> None:
        if self._store is not None:
            with suppress(Exception):
                await self._store.delete_session_string(name)
        self._delete_session_files(name)

    def _invalidate_dialogs(self) -> None:
        self._dialogs_cache = None

    def _require_authorized(self) -> TelegramClient:
        client = self._client
        if client is None or not client.is_connected() or self._me is None:
            raise ToolError("NOT_AUTHORIZED", "请先登录 Telegram 账号", status=409)
        return client

    def _ensure_can_start_login(self) -> None:
        if self._client is not None or self._step != "disconnected":
            raise ToolError("ALREADY_CONNECTED", "请先断开当前会话", status=409)

    async def _after_login(self, client: TelegramClient, session_name: str) -> None:
        me = await self._with_timeout(client.get_me())
        self._me_entity = me
        self._me = AccountInfo(
            id=int(me.id),
            first_name=me.first_name or "",
            last_name=me.last_name or "",
            username=me.username or None,
            phone_masked=mask_phone(me.phone),
        )
        self._session_name = session_name
        self._step = "authorized"
        self._phone = None
        self._phone_code_hash = None
        self._has_2fa = await self._detect_2fa(client)
        self._invalidate_dialogs()
        logger.info(
            "channel_tool_login",
            account_id=self._me.id,
            session=session_name,
        )

    async def _finish_login(self, client: TelegramClient) -> None:
        name = self._session_name
        if not name:
            raise ToolError("INVALID_STATE", "会话名丢失，请重新登录", status=409)
        try:
            await self._after_login(client, name)
            await self._persist_session(client, name)
        except Exception:
            await self._safe_disconnect(client)
            self._client = None
            self._me = None
            self._me_entity = None
            self._step = "disconnected"
            self._session_name = None
            self._phone = None
            self._phone_code_hash = None
            raise

    async def _detect_2fa(self, client: TelegramClient) -> bool | None:
        try:
            password = await self._with_timeout(
                client(functions.account.GetPasswordRequest()), 30
            )
            return bool(getattr(password, "has_password", False))
        except Exception as exc:
            logger.warning(
                "channel_tool_2fa_probe_failed",
                error_type=type(exc).__name__,
            )
            return None

    async def _load_dialogs(
        self, client: TelegramClient, *, force: bool = False
    ) -> list[Any]:
        now = time.monotonic()
        if (
            not force
            and self._dialogs_cache
            and now - self._dialogs_cache[0] < _DIALOG_CACHE_SECONDS
        ):
            return self._dialogs_cache[1]
        dialogs = await self._with_timeout(client.get_dialogs(), 60)
        self._dialogs_cache = (now, dialogs)
        return dialogs

    @staticmethod
    def _channel_info(entity: Channel) -> ChannelInfo:
        return ChannelInfo(
            id=int(entity.id),
            title=entity.title or "",
            username=entity.username or None,
            megagroup=bool(entity.megagroup),
            is_owner=bool(getattr(entity, "creator", False)),
        )

    async def _is_channel_creator(
        self, client: TelegramClient, entity: Channel
    ) -> bool:
        if bool(getattr(entity, "creator", False)):
            return True
        if self._me_entity is None:
            return False
        try:
            permissions = await self._with_timeout(
                client.get_permissions(entity, self._me_entity), 30
            )
        except Exception:
            return False
        return bool(permissions is not None and getattr(permissions, "is_creator", False))

    # ---- status -----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "config_ready": self._config_ready(),
            "saved_sessions": self.list_sessions(),
            "telegram": {
                "status": self._step,
                "session_name": self._session_name if self._client else None,
                "account": self._me.to_dict() if self._me else None,
                "has_2fa": self._has_2fa,
                "phone_masked": mask_phone(self._phone),
            },
        }

    # ---- login state machine ---------------------------------------------

    async def connect_saved(self, session_name: str) -> dict[str, Any]:
        async with self._lock:
            name = validate_session_name(session_name)
            if (
                self._client is not None
                and self._me is not None
                and self._session_name == name
            ):
                return self.status()
            if (
                self._step in {"awaiting_code", "awaiting_password"}
                and self._session_name == name
            ):
                return self.status()
            self._ensure_can_start_login()
            session, exists = await self._existing_session(name)
            if not exists or session is None:
                raise ToolError("SESSION_NOT_FOUND", "没有找到该会话，请先登录", status=404)
            client = self._build_client(session, request_retries=5)
            try:
                await self._with_timeout(client.connect())
                authorized = await self._is_user_authorized(client)
            except Exception:
                await self._safe_disconnect(client)
                raise
            if not authorized:
                # An unauthorized session is unusable; remove both the DB
                # copy and any legacy file so a failed/expired login does not
                # linger.
                await self._safe_disconnect(client)
                await self._drop_persisted_session(name)
                raise ToolError("SESSION_EXPIRED", "该会话已失效，请重新登录", status=409)
            self._client = client
            self._session_name = name
            await self._finish_login(client)
            return self.status()

    async def send_code(self, phone: str, session_name: str) -> dict[str, Any]:
        async with self._lock:
            if self._step == "authorized":
                raise ToolError("ALREADY_AUTHORIZED", "已登录，请先断开当前账号", status=409)
            if self._step == "awaiting_password":
                raise ToolError("INVALID_STATE", "请先完成两步验证", status=409)

            normalized = normalize_phone(phone)
            if self._step == "awaiting_code" and self._client is not None:
                if normalized != self._phone:
                    raise ToolError(
                        "INVALID_STATE",
                        "验证码已发送到另一个手机号，请先断开",
                        status=409,
                    )
                name = self._session_name or validate_session_name(session_name)
            else:
                name = validate_session_name(session_name)
                if self._client is not None:
                    await self._safe_disconnect(self._client)
                    self._client = None
                    self._session_name = None
                    self._step = "disconnected"
                session, exists = await self._existing_session(name)
                if exists and session is not None:
                    existing_client = self._build_client(
                        session, request_retries=5
                    )
                    try:
                        await self._with_timeout(existing_client.connect())
                        authorized = await self._is_user_authorized(existing_client)
                    finally:
                        await self._safe_disconnect(existing_client)
                    if authorized:
                        raise ToolError(
                            "SESSION_EXISTS",
                            "该会话已登录，请使用“连接已保存会话”或先退出",
                            status=409,
                        )
                    # The old session is not authorized. Remove it before a
                    # fresh login so failed attempts never accumulate.
                    await self._drop_persisted_session(name)
                client = self._build_client(
                    MemorySession(), request_retries=5
                )
                try:
                    await self._with_timeout(client.connect())
                except Exception:
                    await self._safe_disconnect(client)
                    raise
                self._client = client
                self._session_name = name

            client = self._client
            if client is None:  # pragma: no cover - defensive
                raise ToolError("INVALID_STATE", "客户端未初始化", status=409)
            try:
                sent = await self._with_timeout(client.send_code_request(normalized))
            except Exception:
                # A brand-new login that never sent a code should not leave a
                # half-connected client behind.  A failed resend keeps the
                # pending login so the operator can retry or cancel it.
                if self._step == "disconnected":
                    await self._safe_disconnect(client)
                    self._client = None
                    self._session_name = None
                    self._phone = None
                    self._phone_code_hash = None
                raise
            self._phone = normalized
            self._phone_code_hash = sent.phone_code_hash
            self._step = "awaiting_code"
            return self.status()

    async def verify_code(self, code: str) -> dict[str, Any]:
        async with self._lock:
            client = self._client
            phone = self._phone
            phone_code_hash = self._phone_code_hash
            if (
                self._step != "awaiting_code"
                or client is None
                or not phone
                or not phone_code_hash
            ):
                raise ToolError("INVALID_STATE", "当前没有待验证的登录", status=409)
            value = (code or "").strip()
            if not value:
                raise ToolError("CODE_REQUIRED", "请输入验证码")
            try:
                await self._with_timeout(
                    client.sign_in(
                        phone=phone,
                        code=value,
                        phone_code_hash=phone_code_hash,
                    )
                )
            except SessionPasswordNeededError:
                self._step = "awaiting_password"
                return self.status()
            await self._finish_login(client)
            return self.status()

    async def verify_password(self, password: str) -> dict[str, Any]:
        async with self._lock:
            client = self._client
            if self._step != "awaiting_password" or client is None:
                raise ToolError("INVALID_STATE", "当前没有待验证的两步验证", status=409)
            if not password:
                raise ToolError("PASSWORD_REQUIRED", "请输入 Telegram 两步验证密码")
            await self._with_timeout(client.sign_in(password=password))
            await self._finish_login(client)
            return self.status()

    async def disconnect(self, delete_session: bool = False) -> dict[str, Any]:
        async with self._lock:
            client = self._client
            name = self._session_name
            self._client = None
            self._me = None
            self._me_entity = None
            self._step = "disconnected"
            self._phone = None
            self._phone_code_hash = None
            self._has_2fa = None
            self._invalidate_dialogs()
            self._session_name = None

            if client is not None:
                if delete_session:
                    with suppress(Exception):
                        await self._with_timeout(client.log_out(), 30)
                await self._safe_disconnect(client)
            if delete_session and name:
                await self._drop_persisted_session(name)
            if delete_session and (client is not None or name):
                logger.info("channel_tool_logout", session=name)
            elif not delete_session and (client is not None or name):
                logger.info("channel_tool_disconnect", session=name)
            return self.status()

    # ---- channel resolution ----------------------------------------------

    @staticmethod
    def _parse_tme_link(value: str) -> str:
        if value.startswith("t.me/"):
            value = f"https://{value}"
        parsed = urlparse(value)
        parts = [part for part in parsed.path.split("/") if part]
        if not parts:
            raise ToolError("CHANNEL_INVALID", "无效的 t.me 链接")
        if parts[0] in {"+", "joinchat"} or parts[0].startswith("+"):
            raise ToolError(
                "CHANNEL_INVITE_LINK",
                "这是频道邀请链接；请先在 Telegram 加入频道，再从列表选择",
            )
        if parts[0] == "c" and len(parts) >= 2 and parts[1].isdigit():
            return parts[1]
        if parts[0] == "s" and len(parts) >= 2:
            return f"@{parts[1]}"
        return f"@{parts[0]}"

    async def _resolve_channel(self, client: TelegramClient, ref: str) -> Channel:
        value = (ref or "").strip()
        if not value:
            raise ToolError("CHANNEL_REQUIRED", "请选择或输入频道")

        if value.startswith(("https://t.me/", "http://t.me/", "t.me/")):
            value = self._parse_tme_link(value)

        if value.startswith("@"):
            try:
                entity = await self._with_timeout(client.get_entity(value))
            except (UsernameNotOccupiedError, UsernameInvalidError, ValueError) as exc:
                raise ToolError(
                    "CHANNEL_NOT_FOUND", "找不到该频道用户名", status=404
                ) from exc
            if not isinstance(entity, Channel):
                raise ToolError("NOT_A_CHANNEL", "该用户名不是频道")
            return entity

        if value.lstrip("-").isdigit():
            channel_id = _normalize_channel_id(int(value))
            dialogs = await self._load_dialogs(client)
            for dialog in dialogs:
                entity = dialog.entity
                if isinstance(entity, Channel) and int(entity.id) == channel_id:
                    return entity
            try:
                entity = await self._with_timeout(
                    client.get_entity(PeerChannel(channel_id))
                )
            except Exception as exc:
                raise ToolError(
                    "CHANNEL_NOT_FOUND",
                    "找不到该频道；请使用 @username 或从频道列表选择",
                    status=404,
                ) from exc
            if not isinstance(entity, Channel):
                raise ToolError("NOT_A_CHANNEL", "该 ID 不是频道")
            return entity

        try:
            entity = await self._with_timeout(client.get_entity(value))
        except (UsernameNotOccupiedError, UsernameInvalidError, ValueError) as exc:
            raise ToolError("CHANNEL_NOT_FOUND", "找不到该频道", status=404) from exc
        if not isinstance(entity, Channel):
            raise ToolError("NOT_A_CHANNEL", "该输入不是频道")
        return entity

    async def _find_participant(
        self, client: TelegramClient, channel: Channel, user_id: int
    ) -> User | None:
        async def search() -> User | None:
            async for participant in client.iter_participants(channel):
                if int(participant.id) == user_id:
                    return participant
            return None

        return await self._with_timeout(search(), 30)

    async def _resolve_user(
        self, client: TelegramClient, target: str, channel: Channel
    ) -> User:
        value = (target or "").strip()
        if not value:
            raise ToolError("TARGET_REQUIRED", "请输入目标用户")

        entity: Any = None
        if value.startswith("@"):
            try:
                entity = await self._with_timeout(client.get_entity(value))
            except (UsernameNotOccupiedError, UsernameInvalidError, ValueError) as exc:
                raise ToolError(
                    "TARGET_NOT_FOUND", "找不到目标用户", status=404
                ) from exc
        elif value.lstrip("-").isdigit():
            user_id = int(value)
            if user_id < 0:
                raise ToolError("TARGET_INVALID", "用户 ID 应为正数")
            dialogs = await self._load_dialogs(client)
            for dialog in dialogs:
                candidate = dialog.entity
                if isinstance(candidate, User) and int(candidate.id) == user_id:
                    entity = candidate
                    break
            if entity is None:
                entity = await self._find_participant(client, channel, user_id)
            if entity is None:
                with suppress(Exception):
                    entity = await self._with_timeout(
                        client.get_entity(PeerUser(user_id))
                    )
            if entity is None:
                raise ToolError(
                    "TARGET_NOT_FOUND",
                    "找不到该用户 ID；请改用 @username，或先让目标用户与登录账号建立会话",
                    status=404,
                )
        else:
            try:
                entity = await self._with_timeout(client.get_entity(value))
            except (UsernameNotOccupiedError, UsernameInvalidError, ValueError) as exc:
                raise ToolError(
                    "TARGET_NOT_FOUND", "找不到目标用户；请使用 @username 或数字 ID", status=404
                ) from exc

        if not isinstance(entity, User):
            raise ToolError("TARGET_NOT_USER", "目标必须是 Telegram 用户，不是频道或群组")
        if getattr(entity, "deleted", False):
            raise ToolError("TARGET_DELETED", "目标 Telegram 账号已注销")
        if entity.bot:
            raise ToolError("TARGET_IS_BOT", "不能把频道转让给机器人")
        if self._me is not None and int(entity.id) == self._me.id:
            raise ToolError("TARGET_IS_SELF", "不能把频道转让给自己")
        return entity

    # ---- channel operations ----------------------------------------------

    async def list_channels(self, *, force: bool = False) -> list[dict[str, Any]]:
        async with self._lock:
            client = self._require_authorized()
            dialogs = await self._load_dialogs(client, force=force)
            channels: list[ChannelInfo] = []
            for dialog in dialogs:
                entity = dialog.entity
                if not isinstance(entity, Channel):
                    continue
                is_admin = getattr(entity, "admin_rights", None) is not None
                if not (bool(getattr(entity, "creator", False)) or is_admin):
                    continue
                channels.append(self._channel_info(entity))
            channels.sort(key=lambda item: item.title.lower())
            return [item.to_dict() for item in channels]

    async def sync_channel_snapshots(
        self, *, force: bool = False
    ) -> list[dict[str, Any]]:
        """Return channel metadata plus about/avatar for a full sync."""
        async with self._lock:
            client = self._require_authorized()
            dialogs = await self._load_dialogs(client, force=force)
            entities: list[Channel] = []
            for dialog in dialogs:
                entity = dialog.entity
                if not isinstance(entity, Channel):
                    continue
                is_admin = getattr(entity, "admin_rights", None) is not None
                if not (bool(getattr(entity, "creator", False)) or is_admin):
                    continue
                entities.append(entity)

        snapshots: list[dict[str, Any]] = []
        for entity in entities:
            # Take the lock per channel so a long sync does not block every
            # other operation on this account.
            async with self._lock:
                client = self._require_authorized()
                try:
                    snapshots.append(
                        await self._channel_snapshot_locked(client, entity)
                    )
                except FloodWaitError:
                    raise
                except Exception as exc:  # noqa: BLE001 - one channel must not abort sync
                    logger.warning(
                        "channel_tool_snapshot_failed",
                        channel_id=int(getattr(entity, "id", 0) or 0),
                        error_type=type(exc).__name__,
                    )
                    snapshots.append(self._channel_info(entity).to_dict())
        snapshots.sort(key=lambda item: str(item.get("title") or "").lower())
        return snapshots

    async def _channel_snapshot_locked(
        self,
        client: TelegramClient,
        entity: Channel,
    ) -> dict[str, Any]:
        snapshot = self._channel_info(entity).to_dict()
        snapshot.update(
            {
                "about": None,
                "about_fetched": False,
                "avatar": None,
                "avatar_media_type": None,
                "avatar_fetched": False,
                "warnings": [],
            }
        )
        input_channel = await client.get_input_entity(entity)
        try:
            result = await self._with_timeout(
                client(
                    functions.channels.GetFullChannelRequest(
                        channel=input_channel
                    )
                ),
                30,
            )
        except FloodWaitError:
            raise
        except Exception as exc:  # noqa: BLE001 - metadata degrades gracefully
            snapshot["warnings"].append(f"无法读取频道简介：{type(exc).__name__}")
        else:
            full_chat = getattr(result, "full_chat", None)
            snapshot["about"] = str(getattr(full_chat, "about", "") or "")
            snapshot["about_fetched"] = True

        if _profile_photo_missing(entity):
            snapshot["avatar_fetched"] = True
        else:
            buffer = BytesIO()
            try:
                await self._with_timeout(
                    client.download_profile_photo(
                        entity,
                        file=buffer,
                        download_big=False,
                    ),
                    60,
                )
            except FloodWaitError:
                raise
            except (RPCError, OSError):
                snapshot["warnings"].append("无法读取频道头像")
            else:
                data = buffer.getvalue()
                snapshot["avatar"] = data or None
                snapshot["avatar_media_type"] = (
                    _image_media_type(data) if data else None
                )
                snapshot["avatar_fetched"] = True
                if data:
                    self._photo_cache[int(entity.id)] = (
                        time.monotonic(),
                        data,
                    )
        return snapshot

    async def send_post(self, channel_id: int, post: OutgoingPost) -> list[int]:
        """Post text/photo/album to a channel with the current account.

        Telethon errors are intentionally left for the caller to translate;
        the channel tool's poster owns the retry/permission taxonomy.
        """
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, str(channel_id))
            if self._me_entity is None:
                raise ToolError("NOT_AUTHORIZED", "请先登录 Telegram 账号", status=409)
            permissions = await self._with_timeout(
                client.get_permissions(entity, self._me_entity),
                30,
            )
            is_creator = bool(getattr(permissions, "is_creator", False))
            is_admin = bool(getattr(permissions, "is_admin", False))
            can_post = bool(getattr(permissions, "post_messages", False))
            if not (is_creator or (is_admin and can_post)):
                raise ToolError(
                    "PERMISSION_MISSING",
                    "当前账号没有该频道的发帖权限",
                    status=403,
                )

            buttons = None
            if post.button_label and post.button_url:
                buttons = Button.url(post.button_label, post.button_url)

            if len(post.media) > 1:
                if buttons is not None:
                    raise ToolError(
                        "ALBUM_BUTTON_UNSUPPORTED",
                        "相册帖子不支持按钮",
                        status=400,
                    )
                sent = await self._with_timeout(
                    client.send_file(
                        entity,
                        [str(path) for path in post.media],
                        caption=post.text,
                        parse_mode="html",
                    ),
                    300,
                )
            elif len(post.media) == 1:
                sent = await self._with_timeout(
                    client.send_file(
                        entity,
                        str(post.media[0]),
                        caption=post.text,
                        parse_mode="html",
                        buttons=buttons,
                    ),
                    300,
                )
            else:
                sent = await self._with_timeout(
                    client.send_message(
                        entity,
                        post.text,
                        parse_mode="html",
                        link_preview=False,
                        buttons=buttons,
                    ),
                    60,
                )

            messages = sent if isinstance(sent, list) else [sent]
            message_ids = [
                int(message.id)
                for message in messages
                if getattr(message, "id", None) is not None
            ]
            if not message_ids:
                raise ToolError(
                    "SEND_UNKNOWN",
                    "消息已提交但未返回消息 ID",
                    status=502,
                )
            logger.info(
                "channel_tool_post_sent",
                channel_id=channel_id,
                message_ids=message_ids,
                media=len(post.media),
            )
            return message_ids

    async def create_channel(
        self, title: str, about: str, kind: str = "channel"
    ) -> dict[str, Any]:
        async with self._lock:
            client = self._require_authorized()
            clean_title = _validate_title(title)
            clean_about = _validate_about(about)
            if kind not in {"channel", "group"}:
                raise ToolError("INVALID_KIND", "频道类型无效")
            result = await self._with_timeout(
                client(
                    functions.channels.CreateChannelRequest(
                        title=clean_title,
                        about=clean_about,
                        broadcast=kind == "channel",
                        megagroup=kind == "group",
                    )
                ),
                60,
            )
            channel = _channel_from_updates(result)
            if channel is None:
                channel_id = _channel_id_from_updates(result)
                if channel_id:
                    with suppress(Exception):
                        channel = await self._with_timeout(
                            client.get_entity(PeerChannel(channel_id))
                        )
            self._invalidate_dialogs()
            if not isinstance(channel, Channel):
                raise ToolError(
                    "CREATE_UNKNOWN",
                    "频道已提交创建，但未能读取返回信息；请刷新频道列表确认",
                    status=502,
                )
            info = self._channel_info(channel)
            if not info.is_owner:
                # The create response normally carries creator=True, but a
                # partial entity should not make the UI claim the wrong role.
                is_owner = await self._is_channel_creator(client, channel)
                info = ChannelInfo(
                    id=info.id,
                    title=info.title,
                    username=info.username,
                    megagroup=info.megagroup,
                    is_owner=is_owner,
                )
            logger.info(
                "channel_tool_create",
                channel_id=info.id,
                kind=info.kind,
            )
            message = (
                "创建成功：当前登录账号即该频道创建者（所有者，最高权限），无需再添加管理员。"
                if info.is_owner
                else "创建成功，但未能确认所有者状态；请在 Telegram 中检查。"
            )
            return {**info.to_dict(), "message": message}

    async def edit_channel(
        self,
        channel_ref: str,
        *,
        title: str | None = None,
        about: str | None = None,
        username: str | None = None,
        photo_data: bytes | None = None,
        photo_name: str | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            input_channel = await client.get_input_entity(entity)
            changed: list[str] = []

            if title is not None and title.strip():
                clean_title = _validate_title(title)
                await self._with_timeout(
                    client(functions.channels.EditTitleRequest(input_channel, clean_title))
                )
                changed.append("title")

            if about is not None and about.strip():
                clean_about = _validate_about(about)
                request = build_about_request(input_channel, clean_about)
                await self._with_timeout(client(request))
                changed.append("about")

            if username is not None and username.strip():
                clean_username = normalize_channel_username(username)
                if clean_username != (entity.username or ""):
                    available = await self._with_timeout(
                        client(
                            functions.channels.CheckUsernameRequest(
                                input_channel, clean_username
                            )
                        ),
                        30,
                    )
                    if not available:
                        raise ToolError(
                            "USERNAME_TAKEN",
                            f"公开链接 @{clean_username} 已被占用",
                            status=400,
                        )
                    await self._with_timeout(
                        client(
                            functions.channels.UpdateUsernameRequest(
                                input_channel, clean_username
                            )
                        ),
                        60,
                    )
                    entity.username = clean_username
                    changed.append("username")

            if photo_data is not None:
                _validate_photo(photo_data)
                filename = _safe_filename(photo_name)
                uploaded = await self._with_timeout(
                    client.upload_file(BytesIO(photo_data), file_name=filename),
                    120,
                )
                await self._with_timeout(
                    client(
                        functions.channels.EditPhotoRequest(
                            input_channel,
                            InputChatUploadedPhoto(file=uploaded),
                        )
                    ),
                    60,
                )
                self._photo_cache.pop(int(entity.id), None)
                changed.append("photo")

            if not changed:
                raise ToolError("NO_CHANGES", "没有需要修改的内容")

            self._invalidate_dialogs()
            logger.info(
                "channel_tool_edit",
                channel_id=int(entity.id),
                changed=changed,
            )
            return {
                "channel": self._channel_info(entity).to_dict(),
                "changed": changed,
                "message": "修改成功",
            }

    async def channel_snapshot(self, channel_ref: str) -> dict[str, Any]:
        """Fetch one channel's metadata, about and avatar for a manual refresh."""
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            return await self._channel_snapshot_locked(client, entity)

    async def channel_about(self, channel_ref: str) -> str:
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            input_channel = await client.get_input_entity(entity)
            result = await self._with_timeout(
                client(
                    functions.channels.GetFullChannelRequest(
                        channel=input_channel
                    )
                ),
                30,
            )
            full_chat = getattr(result, "full_chat", None)
            return str(getattr(full_chat, "about", "") or "")

    async def channel_photo(self, channel_ref: str) -> bytes:
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            channel_id = int(entity.id)
            now = time.monotonic()
            cached = self._photo_cache.get(channel_id)
            if cached is not None and now - cached[0] < 60:
                return cached[1]
            buffer = BytesIO()
            await self._with_timeout(
                client.download_profile_photo(
                    entity,
                    file=buffer,
                    download_big=False,
                ),
                60,
            )
            data = buffer.getvalue()
            if not data:
                raise ToolError("NO_PHOTO", "该频道没有头像", status=404)
            self._photo_cache[channel_id] = (now, data)
            return data

    async def list_recent_posts(
        self, channel_ref: str, *, limit: int = posts.DEFAULT_POST_LIMIT
    ) -> list[dict[str, Any]]:
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            messages = client.iter_messages(
                entity, limit=posts.MAX_SCAN_MESSAGES, wait_time=0
            )
            groups = await self._with_timeout(
                posts.collect_post_groups(messages, limit), 30
            )
            return posts.build_posts(
                groups,
                username=getattr(entity, "username", None),
                channel_id=int(getattr(entity, "id", 0) or 0),
            )

    async def post_thumbnail(self, channel_ref: str, message_id: int) -> bytes:
        message_id = int(message_id)
        if message_id <= 0:
            raise ToolError("POST_NOT_FOUND", "该帖子不存在或已删除", status=404)
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            cache_key = (int(getattr(entity, "id", 0) or 0), message_id)
            cached = self._thumb_cache.get(cache_key)
            if (
                cached is not None
                and time.monotonic() - cached[0] < _THUMB_CACHE_SECONDS
            ):
                return cached[1]
            message = await self._with_timeout(
                client.get_messages(entity, ids=message_id), 20
            )
            if message is None:
                raise ToolError(
                    "POST_NOT_FOUND", "该帖子不存在或已删除", status=404
                )
            thumb = posts.thumbnail_arg_for(message)
            if thumb is None:
                raise ToolError(
                    "NO_THUMB", "该帖子没有可预览的图片", status=404
                )
            buffer = BytesIO()
            await self._with_timeout(
                client.download_media(message, file=buffer, thumb=thumb), 30
            )
            data = buffer.getvalue()
            if not data or not _looks_like_image(data):
                raise ToolError(
                    "NO_THUMB", "该帖子没有可预览的图片", status=404
                )
            if len(data) <= _THUMB_CACHE_MAX_BYTES:
                if len(self._thumb_cache) >= _THUMB_CACHE_MAX_ITEMS:
                    self._thumb_cache.pop(next(iter(self._thumb_cache)))
                self._thumb_cache[cache_key] = (time.monotonic(), data)
            return data

    async def check_username(
        self,
        channel_ref: str,
        username: str,
    ) -> dict[str, Any]:
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            clean_username = normalize_channel_username(username)
            current = entity.username or ""
            if clean_username == current:
                return {
                    "username": clean_username,
                    "available": True,
                    "current": True,
                }
            input_channel = await client.get_input_entity(entity)
            available = await self._with_timeout(
                client(
                    functions.channels.CheckUsernameRequest(
                        input_channel, clean_username
                    )
                ),
                30,
            )
            return {
                "username": clean_username,
                "available": bool(available),
                "current": False,
            }

    async def _ensure_target_in_channel(
        self,
        client: TelegramClient,
        input_channel: Any,
        target_entity: User,
    ) -> None:
        try:
            result = await self._with_timeout(
                client(
                    functions.channels.GetParticipantRequest(
                        input_channel, target_entity
                    )
                ),
                30,
            )
        except UserNotParticipantError as exc:
            raise ToolError(
                "TARGET_NOT_IN_CHANNEL",
                "目标用户不在频道里，请先让对方加入频道",
            ) from exc
        participant = getattr(result, "participant", None)
        if isinstance(participant, (ChannelParticipantLeft, ChannelParticipantBanned)):
            raise ToolError(
                "TARGET_NOT_IN_CHANNEL",
                "目标用户不在频道里（已离开或被封禁），请先让对方加入频道",
            )

    async def transfer_channel(
        self, channel_ref: str, target: str, password: str | None = None
    ) -> dict[str, Any]:
        async with self._lock:
            client = self._require_authorized()
            entity = await self._resolve_channel(client, channel_ref)
            if not await self._is_channel_creator(client, entity):
                raise ToolError(
                    "NOT_OWNER",
                    "只有频道所有者可以转让该频道",
                    status=403,
                )

            target_entity = await self._resolve_user(client, target, entity)
            input_channel = await client.get_input_entity(entity)
            input_user = utils.get_input_user(
                await client.get_input_entity(target_entity)
            )

            # The target must already be a participant; the tool never invites
            # someone implicitly.
            await self._ensure_target_in_channel(client, input_channel, target_entity)

            # Check 2FA before promoting the target, so a missing password does
            # not leave an unintended administrator behind.
            pwd = await self._with_timeout(
                client(functions.account.GetPasswordRequest()), 30
            )
            if bool(getattr(pwd, "has_password", False)):
                if not password:
                    raise ToolError(
                        "TWOFA_REQUIRED",
                        "该账号开启了两步验证，请输入登录账号的 Telegram 两步验证密码",
                    )
                check = await asyncio.to_thread(compute_check, pwd, password)
            else:
                check = InputCheckPasswordEmpty()

            await self._with_timeout(
                client(
                    functions.channels.EditAdminRequest(
                        input_channel,
                        input_user,
                        full_admin_rights(),
                    )
                ),
                60,
            )

            request = build_creator_request(input_channel, input_user, check)
            try:
                await self._with_timeout(client(request), 120)
            except Exception as exc:
                translated = translate_exception(exc)
                if translated.code in {"TIMEOUT", "NETWORK_ERROR"}:
                    message = (
                        "目标已被设为管理员；转让请求结果未知（超时/网络错误），"
                        "请到目标账号确认，不要立即重试"
                    )
                elif translated.code == "PASSWORD_INVALID":
                    message = "目标已被设为管理员，但两步验证密码错误，频道未转让"
                else:
                    message = f"目标已被设为管理员，但频道转让失败：{translated.message}"
                raise ToolError(
                    "TRANSFER_PROMOTED_BUT_FAILED",
                    message,
                    status=translated.status,
                    wait_seconds=translated.wait_seconds,
                    details={
                        "promoted": True,
                        "underlying_code": translated.code,
                    },
                ) from exc

            self._invalidate_dialogs()
            logger.info(
                "channel_tool_transfer",
                channel_id=int(entity.id),
                target_id=int(target_entity.id),
            )
            channel = self._channel_info(entity).to_dict()
            channel["is_owner"] = False
            return {
                "channel": channel,
                "target": {
                    "id": int(target_entity.id),
                    "first_name": target_entity.first_name or "",
                    "last_name": target_entity.last_name or "",
                    "username": target_entity.username or None,
                },
                "transferred": True,
                "message": "转让成功：目标账号现已成为频道所有者。",
            }
