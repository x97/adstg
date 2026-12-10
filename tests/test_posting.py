from __future__ import annotations

import pytest
from telethon.errors import ChatAdminRequiredError, FloodWaitError

from app.channel_tool.bridge import to_pg_chat_id, to_tool_channel_id
from app.channel_tool.poster import map_posting_exception, map_tool_error
from app.channel_tool.service import ToolError
from app.services.posting import (
    PostingAuthExpired,
    PostingPermissionDenied,
    PostingRetryAfter,
    PostingTransient,
    PostingUnknown,
)


def test_channel_id_round_trip() -> None:
    for tool_id in (1, 1001, 1234567890, 9999999999):
        marked = to_pg_chat_id(tool_id)
        assert marked == -(10**12 + tool_id)
        assert to_tool_channel_id(marked) == tool_id


def test_channel_id_rejects_non_channel_ids() -> None:
    assert to_tool_channel_id(-123) is None
    assert to_tool_channel_id(-1001001) is None
    assert to_tool_channel_id(-(10**12)) is None
    with pytest.raises(ValueError):
        to_pg_chat_id(0)


def test_map_tool_errors() -> None:
    retry = map_tool_error(
        ToolError("FLOOD_WAIT", "wait", wait_seconds=7)
    )
    assert isinstance(retry, PostingRetryAfter)
    assert retry.seconds == 7
    assert isinstance(
        map_tool_error(ToolError("PERMISSION_MISSING", "no")),
        PostingPermissionDenied,
    )
    assert isinstance(
        map_tool_error(ToolError("SESSION_EXPIRED", "login")),
        PostingAuthExpired,
    )
    assert isinstance(
        map_tool_error(ToolError("TIMEOUT", "slow")),
        PostingTransient,
    )
    assert isinstance(
        map_tool_error(ToolError("WEIRD", "unknown")),
        PostingUnknown,
    )


def test_map_telethon_errors() -> None:
    flood = FloodWaitError(request=None)
    flood.seconds = 9
    mapped = map_posting_exception(flood)
    assert isinstance(mapped, PostingRetryAfter)
    assert mapped.seconds == 9

    assert isinstance(
        map_posting_exception(ChatAdminRequiredError(request=None)),
        PostingPermissionDenied,
    )
    assert isinstance(map_posting_exception(OSError("offline")), PostingTransient)
    assert isinstance(map_posting_exception(ValueError("bad")), PostingUnknown)
