"""Telethon implementation of the posting transport."""

from __future__ import annotations

import time

import structlog
from telethon.errors import (
    AuthKeyDuplicatedError,
    AuthKeyUnregisteredError,
    ChannelInvalidError,
    ChannelPrivateError,
    ChatAdminRequiredError,
    ChatForbiddenError,
    ChatWriteForbiddenError,
    FloodWaitError,
    MediaCaptionTooLongError,
    MediaInvalidError,
    MessageTooLongError,
    PhotoInvalidDimensionsError,
    RPCError,
    ServerError,
    SessionRevokedError,
    SlowModeWaitError,
    TimedOutError,
    UserBannedInChannelError,
    UserDeactivatedBanError,
    UserDeactivatedError,
)

from app.channel_tool.accounts import AccountManager
from app.channel_tool.bridge import to_tool_channel_id
from app.channel_tool.service import ToolError
from app.services.posting import (
    ChannelRef,
    OutgoingPost,
    PostingAuthExpired,
    PostingContentRejected,
    PostingError,
    PostingPermissionDenied,
    PostingRetryAfter,
    PostingTransient,
    PostingUnknown,
    PostResult,
)

logger = structlog.get_logger(__name__)

_AUTH_TOOL_CODES = frozenset(
    {
        "SESSION_EXPIRED",
        "SESSION_INVALID",
        "SESSION_DUPLICATED",
        "NOT_AUTHORIZED",
        "USER_DEACTIVATED",
        "API_CREDENTIALS_REQUIRED",
        "PASSWORD_REQUIRED",
        "INVALID_STATE",
    }
)
_PERMISSION_TOOL_CODES = frozenset(
    {
        "PERMISSION_MISSING",
        "ADMIN_REQUIRED",
        "CHANNEL_PRIVATE",
        "CHANNEL_NOT_FOUND",
        "NOT_A_CHANNEL",
    }
)
_TRANSIENT_TOOL_CODES = frozenset(
    {
        "TIMEOUT",
        "NETWORK_ERROR",
        "ACCOUNT_CONNECT_FAILED",
    }
)
_CONTENT_TOOL_CODES = frozenset(
    {
        "ALBUM_BUTTON_UNSUPPORTED",
        "INVALID_ARGUMENT",
    }
)


def map_tool_error(exc: ToolError) -> PostingError:
    code = exc.code
    if code == "FLOOD_WAIT":
        return PostingRetryAfter(exc.wait_seconds or 60, exc.message)
    if code in _AUTH_TOOL_CODES:
        return PostingAuthExpired(exc.message)
    if code in _PERMISSION_TOOL_CODES:
        return PostingPermissionDenied(exc.message)
    if code in _TRANSIENT_TOOL_CODES:
        return PostingTransient(exc.message)
    if code in _CONTENT_TOOL_CODES:
        return PostingContentRejected(exc.message)
    return PostingUnknown(exc.message)


def map_posting_exception(exc: BaseException) -> PostingError:
    if isinstance(exc, PostingError):
        return exc
    if isinstance(exc, ToolError):
        return map_tool_error(exc)
    if isinstance(exc, (FloodWaitError, SlowModeWaitError)):
        return PostingRetryAfter(int(getattr(exc, "seconds", 0) or 0) or 60)
    if isinstance(
        exc,
        (
            AuthKeyDuplicatedError,
            AuthKeyUnregisteredError,
            SessionRevokedError,
            UserDeactivatedBanError,
            UserDeactivatedError,
        ),
    ):
        return PostingAuthExpired(str(exc))
    if isinstance(
        exc,
        (
            ChatAdminRequiredError,
            ChatForbiddenError,
            ChatWriteForbiddenError,
            ChannelPrivateError,
            ChannelInvalidError,
            UserBannedInChannelError,
        ),
    ):
        return PostingPermissionDenied(str(exc))
    if isinstance(
        exc,
        (
            MessageTooLongError,
            MediaCaptionTooLongError,
            PhotoInvalidDimensionsError,
            MediaInvalidError,
        ),
    ):
        return PostingContentRejected(str(exc))
    if isinstance(exc, (TimeoutError, TimedOutError, OSError, ServerError)):
        return PostingTransient(str(exc))
    if isinstance(exc, RPCError):
        code = getattr(exc, "code", None)
        if isinstance(code, int) and code >= 500:
            return PostingTransient(str(exc))
        return PostingContentRejected(str(exc))
    return PostingUnknown(str(exc))


class TelethonPoster:
    def __init__(self, manager: AccountManager) -> None:
        self._manager = manager
        self._flood_until: dict[str, float] = {}

    async def send(self, channel: ChannelRef, post: OutgoingPost) -> PostResult:
        tool_channel_id = to_tool_channel_id(channel.tg_chat_id)
        if tool_channel_id is None:
            raise PostingPermissionDenied(
                "该频道不是频道工具管理的 -100 频道"
            )
        try:
            candidates = await self._manager.channel_sender_candidates(tool_channel_id)
        except ToolError as exc:
            raise map_tool_error(exc) from exc
        except Exception as exc:
            raise map_posting_exception(exc) from exc
        if not candidates:
            raise PostingPermissionDenied(
                "没有可用的已管理管理员账号，无法发帖"
            )

        last_auth: PostingError | None = None
        last_permission: PostingError | None = None
        last_retry: PostingError | None = None
        for session_name in candidates:
            remaining = self._flood_until.get(session_name, 0.0) - time.time()
            if remaining > 0:
                last_retry = PostingRetryAfter(int(remaining) + 1)
                continue
            try:
                service = await self._manager.ensure_authorized(session_name)
            except Exception as exc:
                mapped = map_posting_exception(exc)
                if isinstance(mapped, PostingRetryAfter):
                    self._flood_until[session_name] = time.time() + mapped.seconds
                    self._manager.record_cooldown(session_name, mapped.seconds)
                    last_retry = mapped
                    continue
                if isinstance(mapped, PostingPermissionDenied):
                    last_permission = mapped
                    continue
                if isinstance(mapped, (PostingAuthExpired, PostingTransient)):
                    last_auth = mapped
                    continue
                raise mapped from exc

            try:
                message_ids = await service.send_post(tool_channel_id, post)
            except Exception as exc:
                mapped = map_posting_exception(exc)
                if isinstance(mapped, PostingRetryAfter):
                    self._flood_until[session_name] = time.time() + mapped.seconds
                    self._manager.record_cooldown(session_name, mapped.seconds)
                    last_retry = mapped
                    continue
                if isinstance(mapped, PostingPermissionDenied):
                    last_permission = mapped
                    continue
                # Any other error from send_post may have happened after
                # Telegram accepted the message; never retry it with another
                # account in this attempt.
                raise mapped from exc
            logger.info(
                "telethon_post_sent",
                channel_id=channel.id,
                tool_channel_id=tool_channel_id,
                session=session_name,
                message_ids=message_ids,
            )
            return PostResult(message_ids=message_ids)

        if last_permission is not None and last_auth is None and last_retry is None:
            raise last_permission
        if last_auth is not None:
            raise last_auth
        if last_retry is not None:
            raise last_retry
        if last_permission is not None:
            raise last_permission
        raise PostingPermissionDenied("没有可用的发帖账号")

    async def send_to_chat(self, chat_id: int, post: OutgoingPost) -> PostResult:
        raise PostingUnknown("Telethon transport does not send DM previews")
