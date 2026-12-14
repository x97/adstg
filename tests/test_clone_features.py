from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.domain.enums import CloneStatus
from app.domain.errors import ValidationError
from app.services.clone_catalog import ContentCatalog
from app.services.clone_runtime import CloneRuntime
from app.services.clone_tokens import CloneTokenCipher
from app.services.clones import CloneService


def test_clone_token_cipher_roundtrip() -> None:
    cipher = CloneTokenCipher("unit-test-secret")
    token = "123456789:AAFakeTokenForUnitTest_1234567890"
    ciphertext = cipher.encrypt(token)
    assert ciphertext != token
    assert cipher.decrypt(ciphertext) == token
    assert cipher.fingerprint(token) == cipher.fingerprint(token)
    assert len(cipher.fingerprint(token)) == 64


def test_clone_token_cipher_requires_key() -> None:
    cipher = CloneTokenCipher("")
    assert not cipher.enabled
    with pytest.raises(ValueError, match="CLONE_TOKEN_KEY"):
        cipher.encrypt("x")


def test_clone_token_format_validation() -> None:
    token = "123456789:AAFakeTokenForUnitTest_1234567890"
    assert CloneService.validate_token_format(f"  {token}  ") == token
    with pytest.raises(ValidationError):
        CloneService.validate_token_format("not-a-token")


def test_content_catalog_loads_theme_and_subtopics(tmp_path: Path) -> None:
    theme_dir = tmp_path / "tea"
    theme_dir.mkdir()
    payload = {
        "topic": "茶艺",
        "description": "测试主题",
        "hashtags": ["#茶艺"],
        "posts": [
            {"text": "第一条文案", "hashtags": ["#绿茶"]},
            {"text": "第二条文案", "hashtags": ["#红茶"]},
        ],
    }
    draft = {
        "posts": [
            {"text": "第一条文案", "hashtags": ["#绿茶"], "subtopic": "绿茶"},
            {"text": "第二条文案", "hashtags": ["#红茶"], "subtopic": "红茶"},
        ]
    }
    (theme_dir / "tea.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    (theme_dir / "draft.json").write_text(
        json.dumps(draft, ensure_ascii=False), encoding="utf-8"
    )
    catalog = ContentCatalog.load(tmp_path)
    assert catalog.keys() == ["tea"]
    theme = catalog.get("tea")
    assert theme is not None
    assert theme.title == "茶艺"
    assert theme.post_count == 2
    assert list(theme.subtopics) == ["绿茶", "红茶"]
    assert catalog.random_post("tea", "绿茶") is not None


def test_content_catalog_loads_flat_text_pack(tmp_path: Path) -> None:
    pack = {
        "topic": "国际象棋",
        "description": "测试",
        "hashtags": ["#国际象棋"],
        "posts": [
            {"text": "开局先争中心。", "hashtags": ["#开局"], "subtopic": "开局"},
            {"text": "残局王要活跃。", "hashtags": ["#残局"], "subtopic": "残局"},
        ],
    }
    (tmp_path / "chess.json").write_text(
        json.dumps(pack, ensure_ascii=False), encoding="utf-8"
    )
    catalog = ContentCatalog.load(tmp_path)
    theme = catalog.get("chess")
    assert theme is not None
    assert theme.title == "国际象棋"
    assert list(theme.subtopics) == ["开局", "残局"]
    assert theme.post_count == 2


def test_clone_main_menu_has_no_about_button(tmp_path: Path) -> None:
    pack = {
        "topic": "游乐园",
        "description": "测试主题",
        "hashtags": ["#游乐园"],
        "posts": [
            {"text": "过山车要贴紧靠背。", "hashtags": ["#过山车"], "subtopic": "过山车"}
        ],
    }
    (tmp_path / "amusement.json").write_text(
        json.dumps(pack, ensure_ascii=False), encoding="utf-8"
    )

    async def on_status(status: CloneStatus, error: str | None) -> None:
        return None

    runtime = CloneRuntime(
        clone_id=1,
        token="123456:test-token",
        bot_name="游乐园机器人",
        theme_keys=["amusement"],
        catalog=ContentCatalog.load(tmp_path),
        proxy="",
        on_status=on_status,
    )
    labels = [
        button.text
        for row in runtime._main_keyboard().inline_keyboard
        for button in row
    ]
    assert labels == ["🎡 游乐园"]
