"""Download on-theme photos from the Pexels API into per-theme image pools.

Usage:
    export PEXELS_API_KEY=...
    python scripts/fetch_pexels_images.py
    python scripts/fetch_pexels_images.py --themes car tea --per-theme 150
    python scripts/fetch_pexels_images.py --dry-run

Output layout:
    content/v2/{theme}/images/pexels-{id}.jpg
    content/v2/{theme}/manifest.json

The manifest is consumed by scripts/build_content_package.py.  Each image is
tagged with the Chinese subtopic label it was searched for, so posts can get
semantically close photos instead of random theme images.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

PEXELS_API = "https://api.pexels.com/v1/search"
JINA_READER = "https://r.jina.ai/"
PEXELS_LICENSE_URL = "https://www.pexels.com/license/"
PEXELS_CDN_SIZE = 1600
MAX_IMAGE_BYTES = 10 * 1024 * 1024
DOWNLOAD_WORKERS = 6

PHOTO_LINK_RE = re.compile(r"(https://www\.pexels\.com/photo/[^\s)\"'<>]+?-(\d+)/)")


@dataclass(frozen=True, slots=True)
class ThemePlan:
    topic: str
    hashtags: tuple[str, ...]
    description: str
    queries: dict[str, tuple[str, ...]]


THEMES: dict[str, ThemePlan] = {
    "car": ThemePlan(
        topic="修车/汽车",
        hashtags=("#汽车", "#修车"),
        description="汽车维修保养、最新汽车行业动态、车型与车辆信息科普。",
        queries={
            "发动机/机油": ("car engine", "engine oil"),
            "轮胎": ("car tire", "tire change"),
            "刹车": ("brake disc", "car brakes"),
            "电瓶/充电": ("car battery", "electric car charging"),
            "保养/洗车": ("car wash", "car detailing"),
            "内饰/仪表": ("car interior", "car dashboard"),
            "维修工具": ("mechanic tools", "auto repair"),
            "车身/外观": ("car exterior", "sports car"),
            "新能源汽车": ("electric car", "ev charging"),
            "驾驶/道路": ("driving car", "road trip"),
        },
    ),
    "tea": ThemePlan(
        topic="茶艺",
        hashtags=("#茶艺", "#茶文化"),
        description="茶叶分类与产地、品茶方法、茶具选择与使用。",
        queries={
            "绿茶": ("green tea",),
            "红茶": ("black tea",),
            "乌龙茶": ("oolong tea",),
            "白茶/黄茶": ("white tea", "tea leaves"),
            "普洱": ("pu erh tea", "tea cake"),
            "茶具": ("teapot", "tea set"),
            "功夫茶": ("tea ceremony", "gongfu tea"),
            "抹茶": ("matcha",),
            "花草茶": ("herbal tea",),
            "茶园": ("tea plantation", "tea garden"),
        },
    ),
    "flowers": ThemePlan(
        topic="花艺",
        hashtags=("#花艺", "#插花"),
        description="插花技巧与花艺设计、鲜花种类与养护知识。",
        queries={
            "花束": ("flower bouquet",),
            "玫瑰": ("roses",),
            "插花": ("flower arrangement",),
            "花瓶": ("flower vase",),
            "花店": ("flower shop", "florist"),
            "婚礼花艺": ("wedding flowers",),
            "干花": ("dried flowers",),
            "绿植": ("indoor plants",),
            "郁金香": ("tulips",),
            "向日葵": ("sunflowers",),
        },
    ),
    "clubs": ThemePlan(
        topic="会所",
        hashtags=("#会所", "#SPA"),
        description="高端会所与高端建筑，包括水疗 SPA、会所内部装修与空间设计。",
        queries={
            "水疗SPA": ("spa", "massage spa"),
            "泳池": ("luxury pool", "swimming pool"),
            "大堂": ("hotel lobby",),
            "客房": ("luxury hotel room",),
            "餐厅/酒吧": ("hotel bar", "restaurant interior"),
            "茶室/休息区": ("lounge interior", "hotel lounge"),
            "建筑外观": ("luxury resort", "modern architecture"),
            "桑拿": ("sauna",),
            "灯光/氛围": ("interior lighting",),
            "园林/庭院": ("courtyard", "garden"),
        },
    ),
    "cosplay": ThemePlan(
        topic="cosplay",
        hashtags=("#cosplay", "#二次元"),
        description="二次元角色扮演、Cosplay 服装道具、角色还原与拍摄。",
        queries={
            "角色扮演": ("cosplay",),
            "漫展": ("comic con", "anime convention"),
            "服装": ("costume", "anime costume"),
            "假发": ("wig",),
            "妆容": ("cosplay makeup",),
            "道具": ("cosplay props",),
            "摄影": ("cosplay photography",),
            "游戏角色": ("video game cosplay",),
            "动漫": ("anime", "anime figure"),
            "舞台": ("stage performance",),
        },
    ),
    "chess": ThemePlan(
        topic="国际象棋",
        hashtags=("#国际象棋", "#chess"),
        description="国际象棋规则、开局、战术、残局、比赛与训练科普。",
        queries={
            "棋盘与棋子": ("chess board", "chess pieces"),
            "走法规则": ("chess pieces", "chess game"),
            "开局": ("chess opening", "chess strategy"),
            "中局": ("chess strategy", "chess player"),
            "残局": ("chess endgame", "chess board"),
            "战术": ("chess tactics", "chess pieces"),
            "棋谱/复盘": ("chess notation", "chess book"),
            "比赛": ("chess tournament", "chess competition"),
            "棋手/历史": ("chess player", "chess grandmaster"),
            "学棋/训练": ("chess lesson", "chess training"),
        },
    ),
    "crypto": ThemePlan(
        topic="虚拟货币",
        hashtags=("#虚拟货币", "#区块链"),
        description="区块链与虚拟货币、钱包安全、交易所与常见骗局科普；不构成投资建议。",
        queries={
            "区块链基础": ("blockchain", "blockchain technology"),
            "比特币": ("bitcoin", "bitcoin coin"),
            "以太坊": ("ethereum", "ethereum coin"),
            "钱包/私钥": ("crypto wallet", "hardware wallet"),
            "交易所": ("crypto exchange", "trading app"),
            "稳定币": ("stablecoin", "digital currency"),
            "DeFi": ("defi", "decentralized finance"),
            "NFT": ("nft", "digital art"),
            "挖矿/共识": ("crypto mining", "mining rig"),
            "风险/防骗": ("cyber security", "online scam"),
        },
    ),
    "amusement": ThemePlan(
        topic="游乐园",
        hashtags=("#游乐园", "#主题公园"),
        description="游乐园与主题公园科普：过山车、摩天轮、水上乐园、巡游演出与游玩攻略。",
        queries={
            "过山车": ("roller coaster", "rollercoaster ride"),
            "摩天轮": ("ferris wheel",),
            "旋转木马": ("carousel", "merry go round"),
            "水上乐园": ("water park", "water slide"),
            "大摆锤/跳楼机": ("fairground ride", "amusement park ride"),
            "鬼屋": ("haunted house",),
            "游乐园夜景": ("amusement park night", "carnival lights"),
            "游行/表演": ("carnival parade", "parade float"),
            "亲子/儿童区": ("kids amusement park", "children carousel"),
            "园区/小吃": ("carnival food", "fairground"),
        },
    ),
}


@dataclass(slots=True)
class Candidate:
    pexels_id: int
    label: str
    query: str
    page_url: str
    photographer: str
    download_url: str
    alt: str
    width: int
    height: int


@dataclass(slots=True)
class ThemeResult:
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    label_counts: dict[str, int] = field(default_factory=dict)


def _search_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": api_key, "User-Agent": "AutoTgPost/0.1"}


def _photo_to_candidate(photo: dict[str, Any], label: str, query: str) -> Candidate | None:
    src = photo.get("src") or {}
    download_url = src.get("large2x") or src.get("large") or src.get("original")
    if not download_url:
        return None
    return Candidate(
        pexels_id=int(photo["id"]),
        label=label,
        query=query,
        page_url=str(photo.get("url") or ""),
        photographer=str(photo.get("photographer") or ""),
        download_url=str(download_url),
        alt=str(photo.get("alt") or ""),
        width=int(photo.get("width") or 0),
        height=int(photo.get("height") or 0),
    )


async def search_theme(
    client: httpx.AsyncClient,
    api_key: str,
    theme: str,
    plan: ThemePlan,
    per_page: int,
    delay: float,
    calls: list[int],
) -> list[Candidate]:
    candidates: list[Candidate] = []
    seen_ids: set[int] = set()
    for label, queries in plan.queries.items():
        for query in queries:
            try:
                response = await client.get(
                    PEXELS_API,
                    params={"query": query, "per_page": per_page, "page": 1},
                    headers=_search_headers(api_key),
                    timeout=30,
                )
                calls[0] += 1
            except httpx.HTTPError as exc:
                print(f"  ⚠️ 搜索失败 [{theme}/{query}]：{exc}")
                continue
            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", "60"))
                print(f"  ⏳ Pexels 限流，等待 {retry_after}s")
                await asyncio.sleep(retry_after)
                response = await client.get(
                    PEXELS_API,
                    params={"query": query, "per_page": per_page, "page": 1},
                    headers=_search_headers(api_key),
                    timeout=30,
                )
                calls[0] += 1
            if response.status_code != 200:
                print(f"  ⚠️ 搜索失败 [{theme}/{query}]：HTTP {response.status_code}")
                continue
            for photo in response.json().get("photos", []):
                candidate = _photo_to_candidate(photo, label, query)
                if candidate is None or candidate.pexels_id in seen_ids:
                    continue
                seen_ids.add(candidate.pexels_id)
                candidates.append(candidate)
            print(f"  🔎 {theme}/{label} ← “{query}”：累计 {len(candidates)} 张候选")
            await asyncio.sleep(delay)
    return candidates


def _cdn_url_for_id(markdown: str, pexels_id: int) -> str:
    pattern = re.compile(
        rf"https://images\.pexels\.com/photos/{pexels_id}/[^\s)\"'?]+?\.(?:jpe?g|png)"
    )
    match = pattern.search(markdown)
    base = (
        match.group(0)
        if match
        else f"https://images.pexels.com/photos/{pexels_id}/pexels-photo-{pexels_id}.jpeg"
    )
    return f"{base}?auto=compress&cs=tinysrgb&w={PEXELS_CDN_SIZE}"


def parse_jina_search(markdown: str, label: str, query: str) -> list[Candidate]:
    """Extract photo-page links and their CDN URLs from Jina's markdown."""
    candidates: list[Candidate] = []
    seen: set[int] = set()
    for page_url, raw_id in PHOTO_LINK_RE.findall(markdown):
        pexels_id = int(raw_id)
        if pexels_id in seen:
            continue
        seen.add(pexels_id)
        candidates.append(
            Candidate(
                pexels_id=pexels_id,
                label=label,
                query=query,
                page_url=page_url,
                photographer="",
                download_url=_cdn_url_for_id(markdown, pexels_id),
                alt="",
                width=0,
                height=0,
            )
        )
    return candidates


async def _fetch_jina(
    client: httpx.AsyncClient,
    target_url: str,
    calls: list[int],
    retries: int = 2,
) -> str | None:
    reader_url = JINA_READER + target_url
    for attempt in range(retries):
        try:
            response = await client.get(
                reader_url,
                headers={"Accept": "text/plain", "User-Agent": "Mozilla/5.0 AutoTgPost/0.1"},
                timeout=45,
            )
        except httpx.HTTPError as exc:
            print(f"  ⚠️ Jina 请求失败（{attempt + 1}/{retries}）：{exc}")
            await asyncio.sleep(5)
            continue
        calls[0] += 1
        if response.status_code == 200:
            return response.text
        if response.status_code in (429, 503):
            wait = int(response.headers.get("Retry-After", "15"))
            print(f"  ⏳ Jina 限流（HTTP {response.status_code}），等待 {wait}s")
            await asyncio.sleep(wait)
            continue
        print(f"  ⚠️ Jina 返回 HTTP {response.status_code}：{target_url}")
        return None
    return None


async def search_theme_jina(
    client: httpx.AsyncClient,
    theme: str,
    plan: ThemePlan,
    pages: int,
    delay: float,
    calls: list[int],
) -> list[Candidate]:
    """Scrape Pexels search pages through the Jina reader (no API key)."""
    candidates: list[Candidate] = []
    for label, queries in plan.queries.items():
        for query in queries:
            for page in range(1, pages + 1):
                suffix = "" if page == 1 else f"?page={page}"
                target = f"https://www.pexels.com/search/{quote(query)}/{suffix}"
                markdown = await _fetch_jina(client, target, calls)
                if markdown is None:
                    continue
                found = parse_jina_search(markdown, label, query)
                candidates.extend(found)
                print(
                    f"  🔎 {theme}/{label} ← “{query}” 第 {page} 页："
                    f"{len(found)} 张（累计 {len(candidates)}）"
                )
                if not found:
                    print("     ⚠️ 没有解析到图片，页面可能被拦截或结构变化")
                await asyncio.sleep(delay)
    unique: dict[int, Candidate] = {}
    for candidate in candidates:
        unique.setdefault(candidate.pexels_id, candidate)
    return list(unique.values())


def select_candidates(candidates: list[Candidate], target: int, seed: str) -> list[Candidate]:
    """Round-robin across labels so every subtopic gets pool coverage."""
    by_label: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        by_label.setdefault(candidate.label, []).append(candidate)
    rng = random.Random(seed)
    for items in by_label.values():
        rng.shuffle(items)

    labels = list(by_label)
    selected: list[Candidate] = []
    cursor = 0
    while len(selected) < target and labels:
        advanced = False
        for offset in range(len(labels)):
            label = labels[(cursor + offset) % len(labels)]
            items = by_label[label]
            if not items:
                continue
            selected.append(items.pop())
            advanced = True
            if len(selected) >= target:
                break
        if not advanced:
            break
        cursor = (cursor + 1) % len(labels)
    return selected


def _looks_like_image(data: bytes) -> bool:
    return data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n")


async def download_one(
    client: httpx.AsyncClient,
    candidate: Candidate,
    theme_dir: Path,
    semaphore: asyncio.Semaphore,
) -> tuple[Candidate, Path] | None:
    images_dir = theme_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    target = images_dir / f"pexels-{candidate.pexels_id}.jpg"
    if target.is_file() and target.stat().st_size > 0:
        return candidate, target

    async with semaphore:
        try:
            response = await client.get(candidate.download_url, timeout=60)
        except httpx.HTTPError as exc:
            print(f"  ⚠️ 下载失败 {candidate.pexels_id}：{exc}")
            return None
    if response.status_code != 200:
        print(f"  ⚠️ 下载失败 {candidate.pexels_id}：HTTP {response.status_code}")
        return None
    data = response.content
    if not _looks_like_image(data):
        print(f"  ⚠️ 跳过非图片内容 {candidate.pexels_id}")
        return None
    if len(data) > MAX_IMAGE_BYTES:
        print(f"  ⚠️ 图片超过 10 MB，跳过 {candidate.pexels_id}")
        return None
    tmp = target.with_suffix(".jpg.tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return candidate, target


async def process_theme(
    client: httpx.AsyncClient,
    api_key: str,
    source: str,
    theme: str,
    plan: ThemePlan,
    root: Path,
    per_theme: int,
    per_page: int,
    pages: int,
    delay: float,
    calls: list[int],
) -> ThemeResult:
    print(f"\n=== {theme} / {plan.topic} ===")
    if source == "jina":
        candidates = await search_theme_jina(client, theme, plan, pages, delay, calls)
    else:
        candidates = await search_theme(client, api_key, theme, plan, per_page, delay, calls)
    selected = select_candidates(candidates, per_theme, seed=theme)
    print(f"  ✅ 去重后候选 {len(candidates)} 张，选中 {len(selected)} 张")

    theme_dir = root / theme
    manifest_images: list[dict[str, Any]] = []
    semaphore = asyncio.Semaphore(DOWNLOAD_WORKERS)
    tasks = [download_one(client, candidate, theme_dir, semaphore) for candidate in selected]
    result = ThemeResult()
    for done in await asyncio.gather(*tasks):
        if done is None:
            result.failed += 1
            continue
        candidate, path = done
        if path.stat().st_size == 0:
            result.failed += 1
            continue
        result.downloaded += 1
        result.label_counts[candidate.label] = result.label_counts.get(candidate.label, 0) + 1
        manifest_images.append(
            {
                "file": f"images/{path.name}",
                "pexels_id": candidate.pexels_id,
                "label": candidate.label,
                "query": candidate.query,
                "alt": candidate.alt,
                "width": candidate.width,
                "height": candidate.height,
                "source_url": candidate.page_url,
                "author": candidate.photographer,
                "license": "Pexels License",
                "license_url": PEXELS_LICENSE_URL,
            }
        )

    manifest_images.sort(key=lambda item: (item["label"], item["pexels_id"]))
    manifest = {
        "theme": theme,
        "topic": plan.topic,
        "description": plan.description,
        "hashtags": list(plan.hashtags),
        "labels": list(plan.queries),
        "fetched_at": datetime.now(UTC).isoformat(),
        "per_theme_target": per_theme,
        "images": manifest_images,
    }
    (theme_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    counts = "，".join(f"{label}:{count}" for label, count in sorted(result.label_counts.items()))
    print(f"  📦 {theme} 写入 {len(manifest_images)} 张（{counts}）")
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="从 Pexels 下载主题图片池（Jina 抓取或官方 API）")
    parser.add_argument(
        "--themes",
        nargs="+",
        choices=sorted(THEMES),
        default=sorted(THEMES),
        help="要抓取的主题 key（默认全部）",
    )
    parser.add_argument("--per-theme", type=int, default=150, help="每个主题下载图片数")
    parser.add_argument(
        "--source",
        choices=("jina", "api"),
        default="jina",
        help="jina = 无需 Key 的网页抓取；api = 官方 API（默认 jina）",
    )
    parser.add_argument("--pages", type=int, default=2, help="每个搜索词抓取结果页数")
    parser.add_argument("--per-page", type=int, default=40, help="API 模式每个搜索词取多少条")
    parser.add_argument("--delay", type=float, default=3.0, help="请求间隔秒数（Jina 建议 ≥3）")
    parser.add_argument("--output", type=Path, default=Path("content/v2"))
    parser.add_argument("--api-key", default=os.environ.get("PEXELS_API_KEY", ""))
    parser.add_argument(
        "--proxy",
        default=os.environ.get("JINA_PROXY", ""),
        help="HTTP 代理，例如 http://127.0.0.1:7897（访问 r.jina.ai 通常需要）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只展示查询计划，不发起请求")
    return parser.parse_args()


async def main_async(args: argparse.Namespace) -> int:
    root: Path = args.output
    if args.dry_run:
        for theme in args.themes:
            plan = THEMES[theme]
            request_count = sum(len(queries) for queries in plan.queries.values())
            print(
                f"{theme} / {plan.topic}：{len(plan.queries)} 个子话题，"
                f"约 {request_count * args.pages} 次 Jina/API 搜索"
            )
            for label, queries in plan.queries.items():
                print(f"  - {label}: {', '.join(queries)}")
        return 0

    if args.source == "api" and not args.api_key:
        print("❌ API 模式缺少 Pexels Key：请设置 PEXELS_API_KEY 或传 --api-key")
        return 2
    if not 1 <= args.per_theme <= 2000:
        print("❌ --per-theme 必须在 1–2000 之间")
        return 2
    if args.source == "api" and not 10 <= args.per_page <= 80:
        print("❌ --per-page 必须在 10–80 之间")
        return 2
    if not 1 <= args.pages <= 5:
        print("❌ --pages 必须在 1–5 之间")
        return 2
    if args.source == "jina" and not args.proxy:
        print("⚠️ 未设置 --proxy：r.jina.ai 在当前网络通常无法直连，可能全部失败")

    calls = [0]
    async with httpx.AsyncClient(
        follow_redirects=True,
        proxy=args.proxy or None,
    ) as client:
        for theme in args.themes:
            await process_theme(
                client,
                args.api_key,
                args.source,
                theme,
                THEMES[theme],
                root,
                args.per_theme,
                args.per_page,
                args.pages,
                args.delay,
                calls,
            )
    print(f"\n完成：共 {calls[0]} 次 Pexels API 搜索请求。")
    return 0


def main() -> int:
    args = parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
