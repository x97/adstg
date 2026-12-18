from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from telethon.tl import types

from app.channel_tool import posts


def _message(
    message_id: int,
    *,
    text: str = "",
    entities: list[Any] | None = None,
    media: Any = None,
    date: datetime | None = None,
    views: int | None = None,
    forwards: int | None = None,
    edit_date: datetime | None = None,
    grouped_id: int | None = None,
    action: Any = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=message_id,
        message=text,
        entities=entities or [],
        media=media,
        date=date or datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        views=views,
        forwards=forwards,
        edit_date=edit_date,
        grouped_id=grouped_id,
        action=action,
    )


async def _iterator(items: list[Any]) -> Any:
    for item in items:
        yield item


async def test_collect_post_groups_counts_posts_and_keeps_albums() -> None:
    messages = [
        _message(106, grouped_id=9),
        _message(105, grouped_id=9),
        _message(104, grouped_id=9),
        _message(103, text="single"),
        _message(102, grouped_id=7),
        _message(101, grouped_id=7),
        _message(100, text="older"),
    ]
    groups = await posts.collect_post_groups(_iterator(messages), limit=3)
    assert [len(group) for group in groups] == [3, 1, 2]
    assert groups[0][0].id == 106
    assert groups[2][0].id == 102


async def test_collect_post_groups_skips_service_messages() -> None:
    messages = [
        _message(105, grouped_id=9),
        _message(104, action=object()),
        _message(103, grouped_id=9),
        _message(102, text="single"),
        _message(101, action=object()),
        _message(100, text="older"),
    ]
    groups = await posts.collect_post_groups(_iterator(messages), limit=2)
    assert [[m.id for m in group] for group in groups] == [[105, 103], [102]]


def test_build_posts_album_metadata_and_links() -> None:
    edited = datetime(2026, 1, 3, tzinfo=UTC)
    groups = [
        [
            _message(105, grouped_id=9, views=30, forwards=2),
            _message(104, text="caption", grouped_id=9, views=20),
            _message(103, grouped_id=9, edit_date=edited),
        ],
        [_message(102, text="hi", views=10)],
    ]
    built = posts.build_posts(groups, username="chan", channel_id=777)
    assert built[0]["id"] == 103
    assert built[0]["message_ids"] == [103, 104, 105]
    assert built[0]["album"] is True
    assert built[0]["text_html"] == "caption"
    assert built[0]["views"] == 20
    assert built[0]["forwards"] == 2
    assert built[0]["edited"] is True
    assert built[0]["url"] == "https://t.me/chan/103"
    assert built[0]["order_links"] == ["https://t.me/chan/103"]
    assert built[0]["date"] == int(
        datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC).timestamp()
    )
    assert built[1]["album"] is False
    assert built[1]["url"] == "https://t.me/chan/102"
    assert built[1]["order_links"] == ["https://t.me/chan/102"]


def test_build_posts_album_order_links_first_and_last() -> None:
    photo = types.MessageMediaPhoto(
        photo=types.Photo(
            id=1,
            access_hash=2,
            file_reference=b"",
            date=None,
            sizes=[types.PhotoSize(type="m", w=320, h=180, size=1000)],
            dc_id=2,
        )
    )
    groups = [
        [
            _message(105, media=photo, grouped_id=9),
            _message(104, media=photo, grouped_id=9),
            _message(103, media=photo, grouped_id=9),
        ]
    ]
    built = posts.build_posts(groups, username="chan", channel_id=777)
    assert built[0]["url"] == "https://t.me/chan/103"
    assert built[0]["order_links"] == [
        "https://t.me/chan/103",
        "https://t.me/chan/105",
    ]


def test_build_posts_private_album_order_links() -> None:
    photo = types.MessageMediaPhoto(
        photo=types.Photo(
            id=1,
            access_hash=2,
            file_reference=b"",
            date=None,
            sizes=[types.PhotoSize(type="m", w=320, h=180, size=1000)],
            dc_id=2,
        )
    )
    built = posts.build_posts(
        [[
            _message(11, media=photo, grouped_id=4),
            _message(10, media=photo, grouped_id=4),
        ]],
        username=None,
        channel_id=123456,
    )
    assert built[0]["order_links"] == [
        "https://t.me/c/123456/10",
        "https://t.me/c/123456/11",
    ]


def test_build_posts_private_channel_link_and_empty_text() -> None:
    built = posts.build_posts(
        [[_message(50)]], username=None, channel_id=123456
    )
    assert built[0]["url"] == "https://t.me/c/123456/50"
    assert built[0]["text_html"] == ""
    assert built[0]["views"] is None


def test_render_post_html_escapes_and_formats() -> None:
    html = posts.render_post_html(
        "<script>alert(1)</script> bold",
        [types.MessageEntityBold(offset=26, length=4)],
    )
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<strong>bold</strong>" in html

    linked = posts.render_post_html(
        "click",
        [types.MessageEntityTextUrl(offset=0, length=5, url="https://e.com/x")],
    )
    assert '<a href="https://e.com/x">click</a>' == linked


def test_render_post_html_drops_unsafe_entities() -> None:
    javascript = posts.render_post_html(
        "click",
        [
            types.MessageEntityTextUrl(
                offset=0, length=5, url="javascript:alert(1)"
            )
        ],
    )
    assert "<a" not in javascript
    assert "click" in javascript

    quoted_url = 'https://x/" onmouseover="alert(1)'
    url_entity = posts.render_post_html(
        quoted_url,
        [types.MessageEntityUrl(offset=0, length=len(quoted_url))],
    )
    assert "<a" not in url_entity
    assert 'href="' not in url_entity

    email = 'a" onmouseover="x@b.c'
    email_html = posts.render_post_html(
        email,
        [types.MessageEntityEmail(offset=0, length=len(email))],
    )
    assert "<a" not in email_html

    pre_html = posts.render_post_html(
        "x",
        [
            types.MessageEntityPre(
                offset=0,
                length=1,
                language="py' onmouseover='alert(1)",
            )
        ],
    )
    assert "onmouseover" not in pre_html
    assert '<pre>' in pre_html

    emoji_html = posts.render_post_html(
        "🙂", [types.MessageEntityCustomEmoji(offset=0, length=2, document_id=1)]
    )
    assert "tg-emoji" not in emoji_html
    assert "🙂" in emoji_html

    out_of_range = posts.render_post_html(
        "hi", [types.MessageEntityBold(offset=1, length=10)]
    )
    assert "<strong>" not in out_of_range


def test_render_post_html_handles_emoji_offsets() -> None:
    text = "🙂 link"
    html = posts.render_post_html(
        text, [types.MessageEntityUrl(offset=3, length=4)]
    )
    assert '<a href="link">link</a>' not in html
    assert "link" in html
    # Offsets are UTF-16 code units, so the anchor must cover only "link".
    safe = posts.render_post_html(
        text,
        [types.MessageEntityTextUrl(offset=3, length=4, url="https://e.com")],
    )
    assert '<a href="https://e.com">link</a>' in safe
    assert safe.startswith("🙂 ")


def test_describe_media_photo_and_documents() -> None:
    photo = types.Photo(
        id=1,
        access_hash=2,
        file_reference=b"",
        date=None,
        sizes=[
            types.PhotoSize(type="m", w=320, h=180, size=1000),
            types.PhotoSizeProgressive(type="y", w=1280, h=720, sizes=[2000]),
        ],
        dc_id=2,
    )
    described = posts.describe_media(
        _message(7, media=types.MessageMediaPhoto(photo=photo))
    )
    assert described is not None
    assert described["kind"] == "photo"
    assert described["width"] == 1280
    assert described["height"] == 720
    assert described["has_thumb"] is True
    assert posts.thumbnail_arg_for(
        _message(7, media=types.MessageMediaPhoto(photo=photo))
    ) == -1

    video_doc = types.Document(
        id=3,
        access_hash=4,
        file_reference=b"",
        date=None,
        mime_type="video/mp4",
        size=12345,
        dc_id=2,
        attributes=[
            types.DocumentAttributeVideo(duration=12.5, w=1280, h=720),
            types.DocumentAttributeFilename(file_name="clip.mp4"),
        ],
        thumbs=[types.PhotoSize(type="m", w=320, h=180, size=2000)],
    )
    video = posts.describe_media(
        _message(8, media=types.MessageMediaDocument(document=video_doc))
    )
    assert video is not None
    assert video["kind"] == "video"
    assert video["duration"] == 12.5
    assert video["file_name"] == "clip.mp4"
    assert video["mime_type"] == "video/mp4"
    assert video["has_thumb"] is True
    thumb = posts.thumbnail_arg_for(
        _message(8, media=types.MessageMediaDocument(document=video_doc))
    )
    assert isinstance(thumb, types.PhotoSize)

    sticker_doc = types.Document(
        id=5,
        access_hash=6,
        file_reference=b"",
        date=None,
        mime_type="application/x-tgsticker",
        size=500,
        dc_id=2,
        attributes=[
            types.DocumentAttributeSticker(
                alt="🙂", stickerset=types.InputStickerSetEmpty()
            )
        ],
        thumbs=[types.VideoSize(type="v", w=512, h=512, size=9000)],
    )
    sticker = posts.describe_media(
        _message(9, media=types.MessageMediaDocument(document=sticker_doc))
    )
    assert sticker is not None
    assert sticker["kind"] == "sticker"
    assert sticker["has_thumb"] is False
    assert posts.thumbnail_arg_for(
        _message(9, media=types.MessageMediaDocument(document=sticker_doc))
    ) is None


def test_describe_media_ignores_webpage_previews() -> None:
    assert posts.describe_media(_message(1, media=object())) is None
    assert posts.describe_media(_message(1)) is None
