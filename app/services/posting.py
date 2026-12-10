"""Transport-neutral posting primitives.

The sender owns content selection, scheduling and delivery bookkeeping.  A
transport owns the Telegram-specific send call.  Keeping these types free of
aiogram and Telethon lets the same scheduling code serve the legacy Bot API
runtime and the channel tool's Telethon runtime during the migration.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ChannelRef:
    id: int
    tg_chat_id: int
    title: str


@dataclass(frozen=True, slots=True)
class OutgoingPost:
    text: str
    media: list[Path]
    button_label: str | None = None
    button_url: str | None = None


@dataclass(frozen=True, slots=True)
class PostResult:
    message_ids: list[int]


class PostingError(Exception):
    """Base class for expected transport failures."""

    code = "posting_error"


class PostingRetryAfter(PostingError):
    code = "posting_retry_after"

    def __init__(self, seconds: float | int, message: str | None = None) -> None:
        self.seconds = max(0, int(seconds))
        super().__init__(message or f"Telegram asks to retry after {self.seconds}s")


class PostingTransient(PostingError):
    code = "posting_transient"


class PostingPermissionDenied(PostingError):
    code = "posting_permission_denied"


class PostingAuthExpired(PostingError):
    code = "posting_auth_expired"


class PostingContentRejected(PostingError):
    code = "posting_content_rejected"


class PostingUnknown(PostingError):
    code = "posting_unknown"


class PostingTransport(Protocol):
    async def send(self, channel: ChannelRef, post: OutgoingPost) -> PostResult:
        """Send to a channel."""

    async def send_to_chat(self, chat_id: int, post: OutgoingPost) -> PostResult:
        """Send to an arbitrary chat (legacy Bot previews)."""
