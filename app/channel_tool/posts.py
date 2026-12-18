"""Read-only helpers for previewing a channel's recent posts.

Everything here is pure (no network): grouping fetched Telethon messages
into posts/albums, describing their media, and rendering message text as
safe HTML for the web UI.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from telethon.extensions import html as telegram_html
from telethon.helpers import add_surrogate, del_surrogate
from telethon.tl import types
from telethon.tl.custom.file import File

DEFAULT_POST_LIMIT = 10
MAX_POST_LIMIT = 30
MAX_SCAN_MESSAGES = 200

_ALLOWED_ENTITY_TYPES = (
    types.MessageEntityBold,
    types.MessageEntityItalic,
    types.MessageEntityUnderline,
    types.MessageEntityStrike,
    types.MessageEntityCode,
    types.MessageEntityPre,
    types.MessageEntityBlockquote,
    types.MessageEntityUrl,
    types.MessageEntityTextUrl,
    types.MessageEntityEmail,
)
_SAFE_PRE_LANGUAGE_RE = re.compile(r"^[A-Za-z0-9_+#.\-]{0,32}$")
_SAFE_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$"
)
_SAFE_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")
_UNSAFE_URL_CHARS = frozenset("\"'<>`\\")


async def collect_post_groups(
    messages: AsyncIterator[Any],
    limit: int = DEFAULT_POST_LIMIT,
) -> list[list[Any]]:
    """Group newest-first messages into posts, counting albums as one post.

    An album (consecutive messages sharing ``grouped_id``) is only complete
    once a message with a different ``grouped_id`` arrives, so scanning
    continues past the limit until the current album ends.
    """
    limit = max(1, min(int(limit), MAX_POST_LIMIT))
    groups: list[list[Any]] = []
    current: list[Any] | None = None
    current_grouped_id: int | None = None
    scanned = 0
    async for message in messages:
        scanned += 1
        if scanned > MAX_SCAN_MESSAGES:
            break
        if getattr(message, "action", None) is not None:
            continue
        grouped_id = getattr(message, "grouped_id", None)
        if (
            grouped_id is not None
            and current is not None
            and grouped_id == current_grouped_id
        ):
            current.append(message)
            continue
        if len(groups) >= limit:
            break
        current = [message]
        current_grouped_id = grouped_id
        groups.append(current)
    return groups


def build_posts(
    groups: Iterable[Sequence[Any]],
    *,
    username: str | None = None,
    channel_id: int | None = None,
) -> list[dict[str, Any]]:
    posts: list[dict[str, Any]] = []
    for group in groups:
        members = sorted(group, key=lambda item: int(getattr(item, "id", 0) or 0))
        if not members:
            continue
        first = members[0]
        message_id = int(getattr(first, "id", 0) or 0)
        caption = next(
            (
                member
                for member in members
                if (getattr(member, "message", None) or "").strip()
            ),
            first,
        )
        media = [
            descriptor
            for member in members
            if (descriptor := describe_media(member)) is not None
        ]
        url = post_web_url(username, channel_id, message_id)
        posts.append(
            {
                "id": message_id,
                "message_ids": [int(getattr(m, "id", 0) or 0) for m in members],
                "date": _unix_seconds(getattr(first, "date", None)),
                "views": _first_int(members, "views"),
                "forwards": _first_int(members, "forwards"),
                "edited": any(
                    getattr(member, "edit_date", None) is not None
                    for member in members
                ),
                "album": len(members) > 1,
                "text_html": render_post_html(
                    getattr(caption, "message", None) or "",
                    getattr(caption, "entities", None),
                ),
                "url": url,
                "order_links": build_order_links(
                    media,
                    url,
                    username=username,
                    channel_id=channel_id,
                ),
                "media": media,
            }
        )
    return posts


def render_post_html(text: str, entities: Iterable[Any] | None) -> str:
    """Render message text with Telegram entities as sanitized HTML."""
    text = text or ""
    return telegram_html.unparse(text, sanitize_entities(text, entities))


def sanitize_entities(
    text: str, entities: Iterable[Any] | None
) -> list[Any]:
    """Keep only entities that are safe to feed into Telethon's unparse.

    Telethon escapes the message body but inserts entity URLs, email
    addresses and pre-block languages into attributes verbatim, so those
    values are validated (or the entity is dropped) before rendering.
    """
    if not entities:
        return []
    text16 = add_surrogate(text or "")
    clean: list[Any] = []
    for entity in entities:
        if not isinstance(entity, _ALLOWED_ENTITY_TYPES):
            continue
        try:
            offset = int(entity.offset)
            length = int(entity.length)
        except (AttributeError, TypeError, ValueError):
            continue
        end = offset + length
        if offset < 0 or length <= 0 or end > len(text16):
            continue
        if isinstance(entity, types.MessageEntityUrl):
            if not _safe_url(del_surrogate(text16[offset:end])):
                continue
        elif isinstance(entity, types.MessageEntityTextUrl):
            if not _safe_url(str(getattr(entity, "url", "") or "")):
                continue
        elif isinstance(entity, types.MessageEntityEmail):
            value = del_surrogate(text16[offset:end]).strip()
            if not _SAFE_EMAIL_RE.match(value):
                continue
        elif isinstance(entity, types.MessageEntityPre):
            language = str(getattr(entity, "language", "") or "")
            if not _SAFE_PRE_LANGUAGE_RE.match(language):
                entity = types.MessageEntityPre(
                    offset=offset, length=length, language=""
                )
        clean.append(entity)
    return clean


def describe_media(message: Any) -> dict[str, Any] | None:
    """Describe a message's media for the post viewer (no webpage previews)."""
    media = getattr(message, "media", None)
    message_id = int(getattr(message, "id", 0) or 0)
    if isinstance(media, types.MessageMediaPhoto):
        photo = getattr(media, "photo", None)
        if not isinstance(photo, types.Photo):
            return None
        info = File(photo)
        return {
            "kind": "photo",
            "message_id": message_id,
            "width": info.width,
            "height": info.height,
            "duration": None,
            "mime_type": info.mime_type or "image/jpeg",
            "file_name": None,
            "size": info.size,
            "has_thumb": bool(photo.sizes),
        }
    if isinstance(media, types.MessageMediaDocument):
        document = getattr(media, "document", None)
        if not isinstance(document, types.Document):
            return None
        attributes = document.attributes or []
        sticker = any(
            isinstance(attr, types.DocumentAttributeSticker)
            for attr in attributes
        )
        animated = any(
            isinstance(attr, types.DocumentAttributeAnimated)
            for attr in attributes
        )
        video = any(
            isinstance(attr, types.DocumentAttributeVideo)
            for attr in attributes
        )
        if sticker:
            kind = "sticker"
        elif animated:
            kind = "gif"
        elif video:
            kind = "video"
        else:
            kind = "document"
        info = File(document)
        return {
            "kind": kind,
            "message_id": message_id,
            "width": info.width,
            "height": info.height,
            "duration": info.duration,
            "mime_type": info.mime_type,
            "file_name": info.name,
            "size": info.size,
            "has_thumb": pick_image_thumb(document.thumbs) is not None,
        }
    return None


def pick_image_thumb(thumbs: Iterable[Any] | None) -> Any | None:
    """Largest downloadable image thumbnail, ignoring video/SVG thumbs.

    Returns the photo-size object itself so it can be passed straight to
    ``client.download_media(..., thumb=<object>)``; integer indices would
    depend on Telethon's internal sort order.
    """
    candidates = [
        thumb
        for thumb in (thumbs or [])
        if isinstance(
            thumb,
            (
                types.PhotoSize,
                types.PhotoSizeProgressive,
                types.PhotoCachedSize,
                types.PhotoStrippedSize,
            ),
        )
    ]
    if not candidates:
        return None
    return max(candidates, key=_thumb_sort_key)


def thumbnail_arg_for(message: Any) -> Any | None:
    media = getattr(message, "media", None)
    if isinstance(media, types.MessageMediaPhoto):
        photo = getattr(media, "photo", None)
        if isinstance(photo, types.Photo) and photo.sizes:
            return -1
        return None
    if isinstance(media, types.MessageMediaDocument):
        document = getattr(media, "document", None)
        if isinstance(document, types.Document):
            return pick_image_thumb(document.thumbs)
    return None


def build_order_links(
    media: Sequence[dict[str, Any]],
    url: str | None,
    *,
    username: str | None = None,
    channel_id: int | None = None,
) -> list[str]:
    """Public post links used for traffic orders.

    A single/media-less post uses its own link; an album orders both the
    first and the last media item's public post link.
    """
    if len(media) > 1:
        links: list[str] = []
        for item in (media[0], media[-1]):
            try:
                message_id = int(item.get("message_id") or 0)
            except (TypeError, ValueError):
                continue
            link = post_web_url(username, channel_id, message_id)
            if link and link not in links:
                links.append(link)
        if links:
            return links
    return [url] if url else []


def post_web_url(
    username: str | None, channel_id: int | None, message_id: int
) -> str | None:
    if message_id <= 0:
        return None
    clean_username = str(username or "").strip()
    if clean_username and _SAFE_USERNAME_RE.match(clean_username):
        return f"https://t.me/{clean_username}/{message_id}"
    if channel_id:
        return f"https://t.me/c/{int(channel_id)}/{message_id}"
    return None


def _thumb_sort_key(thumb: Any) -> int:
    if isinstance(thumb, (types.PhotoStrippedSize, types.PhotoCachedSize)):
        return len(thumb.bytes)
    if isinstance(thumb, types.PhotoSizeProgressive):
        return max(thumb.sizes)
    return int(getattr(thumb, "size", 0) or 0)


def _safe_url(value: str) -> bool:
    value = str(value or "").strip()
    if not value or len(value) > 4096:
        return False
    if any(ch.isspace() or ch in _UNSAFE_URL_CHARS for ch in value):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme in {"http", "https"}:
        return bool(parsed.netloc)
    if scheme == "tg":
        return bool(parsed.netloc)
    if scheme == "mailto":
        return bool(parsed.path or parsed.netloc)
    return False


def _first_int(members: Sequence[Any], attribute: str) -> int | None:
    for member in members:
        value = getattr(member, attribute, None)
        if value is None:
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _unix_seconds(value: Any) -> int | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return int(value.timestamp())
