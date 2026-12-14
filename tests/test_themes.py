from __future__ import annotations

from app.domain.themes import DEFAULT_THEMES


def test_default_themes_are_the_eight_requested() -> None:
    assert [theme.name for theme in DEFAULT_THEMES] == [
        "修车/汽车",
        "茶艺",
        "花艺",
        "会所",
        "cosplay",
        "国际象棋",
        "虚拟货币",
        "游乐园",
    ]


def test_default_theme_metadata_is_complete() -> None:
    for theme in DEFAULT_THEMES:
        assert theme.description.strip()
        assert theme.language == "zh-CN"
        assert theme.hashtags
        assert len(set(theme.hashtags)) == len(theme.hashtags)
