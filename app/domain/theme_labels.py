from __future__ import annotations

THEME_LABELS: dict[str, str] = {
    "car": "🚗 修车/汽车",
    "tea": "🍵 茶艺",
    "flowers": "💐 花艺",
    "clubs": "🏛 会所",
    "cosplay": "🎭 cosplay",
    "chess": "♟ 国际象棋",
    "crypto": "🪙 虚拟货币",
    "amusement": "🎡 游乐园",
}

THEME_SHORT_LABELS: dict[str, str] = {
    "car": "修车/汽车",
    "tea": "茶艺",
    "flowers": "花艺",
    "clubs": "会所",
    "cosplay": "cosplay",
    "chess": "国际象棋",
    "crypto": "虚拟货币",
    "amusement": "游乐园",
}


def theme_label(key: str) -> str:
    return THEME_LABELS.get(key, key)


def theme_short_label(key: str) -> str:
    return THEME_SHORT_LABELS.get(key, key)


def theme_list_text(keys: list[str]) -> str:
    return "、".join(theme_short_label(key) for key in keys)
