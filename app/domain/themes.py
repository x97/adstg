from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ThemeSeed:
    name: str
    description: str
    hashtags: tuple[str, ...] = ()
    language: str = "zh-CN"


DEFAULT_THEMES: tuple[ThemeSeed, ...] = (
    ThemeSeed(
        name="修车/汽车",
        description="汽车维修保养、最新汽车行业动态、车型与车辆信息科普。",
        hashtags=("#汽车", "#修车"),
    ),
    ThemeSeed(
        name="茶艺",
        description="茶叶分类与产地、品茶方法、茶具选择与使用。",
        hashtags=("#茶艺", "#茶文化"),
    ),
    ThemeSeed(
        name="花艺",
        description="插花技巧与花艺设计、鲜花种类与养护知识。",
        hashtags=("#花艺", "#插花"),
    ),
    ThemeSeed(
        name="会所",
        description="高端会所与高端建筑，包括水疗 SPA、会所内部装修与空间设计。",
        hashtags=("#会所", "#SPA"),
    ),
    ThemeSeed(
        name="cosplay",
        description="二次元角色扮演、Cosplay 服装道具、角色还原与拍摄。",
        hashtags=("#cosplay", "#二次元"),
    ),
    ThemeSeed(
        name="国际象棋",
        description="国际象棋规则、开局、战术、残局、比赛与训练科普。",
        hashtags=("#国际象棋", "#chess"),
    ),
    ThemeSeed(
        name="虚拟货币",
        description="区块链与虚拟货币、钱包安全、交易所与常见骗局科普；不构成投资建议。",
        hashtags=("#虚拟货币", "#区块链"),
    ),
    ThemeSeed(
        name="游乐园",
        description="游乐园与主题公园科普：过山车、摩天轮、水上乐园、巡游演出与游玩攻略。",
        hashtags=("#游乐园", "#主题公园"),
    ),
)
