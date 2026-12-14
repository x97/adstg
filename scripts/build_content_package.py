"""Merge draft posts with the Pexels image pool into import-ready theme JSON.

Usage:
    python scripts/build_content_package.py
    python scripts/build_content_package.py --themes car tea
    python scripts/build_content_package.py --check-only

Input:
    content/v2/{theme}/parts/part*.json   100 draft posts (written by content agents)
    content/v2/{theme}/manifest.json      Pexels image pool

Output:
    content/v2/{theme}/draft.json         merged + validated drafts (audit)
    content/v2/{theme}/{theme}.json       import-ready JSON for import_content.py
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from app.services.content import compose_html_text, normalize_text, telegram_length

THEME_KEYS = ("car", "tea", "flowers", "clubs", "cosplay", "chess", "crypto", "amusement")
IMAGE_COUNT_PATTERN = (1, 6, 4, 6, 6, 4, 6, 6, 4, 6)
EXPECTED_IMAGE_COUNTS = {1: 10, 4: 30, 6: 60}
EXPECTED_POSTS = 100
MIN_TEXT_CHARS = 300
MAX_TEXT_CHARS = 600
MAX_CAPTION = 1024
MIN_UNIQUE_IMAGES = 6


def _load_parts(theme_dir: Path) -> list[dict[str, Any]]:
    parts = sorted((theme_dir / "parts").glob("part*.json"))
    if not parts:
        raise SystemExit(f"❌ {theme_dir}/parts 下没有 part*.json")
    posts: list[dict[str, Any]] = []
    for part in parts:
        try:
            raw = json.loads(part.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"❌ JSON 解析失败 {part}：{exc}") from exc
        if not isinstance(raw, list):
            raise SystemExit(f"❌ {part} 顶层必须是数组")
        posts.extend(raw)
    return posts


def _validate_posts(
    theme: str,
    posts: list[dict[str, Any]],
    subtopics: set[str],
) -> list[str]:
    errors: list[str] = []
    if len(posts) != EXPECTED_POSTS:
        errors.append(f"{theme}: 期望 {EXPECTED_POSTS} 篇，实际 {len(posts)} 篇")
        return errors

    counts = Counter(post.get("image_count") for post in posts)
    if counts != Counter(EXPECTED_IMAGE_COUNTS):
        errors.append(f"{theme}: image_count 分布 {dict(counts)}，期望 {EXPECTED_IMAGE_COUNTS}")

    seen: set[str] = set()
    for index, post in enumerate(posts, start=1):
        where = f"{theme} 第 {index} 篇"
        text = post.get("text")
        if not isinstance(text, str) or not text.strip():
            errors.append(f"{where}: text 为空")
            continue
        if not MIN_TEXT_CHARS <= len(text) <= MAX_TEXT_CHARS:
            errors.append(f"{where}: 文案 {len(text)} 字，不在 {MIN_TEXT_CHARS}–{MAX_TEXT_CHARS}")
        tags = post.get("hashtags")
        if not isinstance(tags, list) or not 1 <= len(tags) <= 3:
            errors.append(f"{where}: hashtags 必须是 1–3 个")
        elif any(not isinstance(tag, str) or not tag.startswith("#") for tag in tags):
            errors.append(f"{where}: hashtags 格式错误")
        subtopic = post.get("subtopic")
        if subtopic not in subtopics:
            errors.append(f"{where}: subtopic {subtopic!r} 不在图片池标签里")
        expected_count = IMAGE_COUNT_PATTERN[(index - 1) % len(IMAGE_COUNT_PATTERN)]
        if post.get("image_count") != expected_count:
            errors.append(
                f"{where}: image_count={post.get('image_count')}，模式要求 {expected_count}"
            )
        normalized = normalize_text(text)
        if normalized in seen:
            errors.append(f"{where}: 与其他帖子正文重复")
        seen.add(normalized)
    return errors


def _assign_images(
    posts: list[dict[str, Any]],
    images: list[dict[str, Any]],
    seed: str,
) -> list[list[dict[str, Any]]]:
    if len(images) < MIN_UNIQUE_IMAGES:
        raise SystemExit(f"❌ 图片池只有 {len(images)} 张，至少需要 {MIN_UNIQUE_IMAGES} 张")

    rng = random.Random(seed)
    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for image in images:
        by_label[image["label"]].append(image)
    for items in by_label.values():
        rng.shuffle(items)
    all_images = list(images)
    rng.shuffle(all_images)

    label_cursor: dict[str, int] = defaultdict(int)
    global_cursor = 0
    assigned: list[list[dict[str, Any]]] = []
    for post in posts:
        need = int(post["image_count"])
        chosen: list[dict[str, Any]] = []
        chosen_files: set[str] = set()

        label_items = by_label.get(post["subtopic"], [])
        # Small label pools (e.g. a sparse chess/crypto query) repeat too visibly if
        # every album is filled from them; mix in theme images for variety.
        label_limit = (
            need
            if len(label_items) >= 12
            else min(need, max(1, len(label_items) // 2))
        )
        for _ in range(len(label_items)):
            image = label_items[label_cursor[post["subtopic"]] % len(label_items)]
            label_cursor[post["subtopic"]] += 1
            if image["file"] not in chosen_files:
                chosen.append(image)
                chosen_files.add(image["file"])
            if len(chosen) >= label_limit:
                break

        attempts = 0
        while len(chosen) < need:
            if attempts > len(all_images) * 2:
                raise SystemExit(f"❌ 图片池不足以给帖子分配 {need} 张不同图片")
            image = all_images[global_cursor % len(all_images)]
            global_cursor += 1
            attempts += 1
            if image["file"] in chosen_files:
                continue
            chosen.append(image)
            chosen_files.add(image["file"])
        assigned.append(chosen)
    return assigned


def _build_theme(theme: str, root: Path, check_only: bool) -> dict[str, Any]:
    theme_dir = root / theme
    manifest_path = theme_dir / "manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"❌ 缺少 {manifest_path}，请先运行 fetch_pexels_images.py")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    images = manifest.get("images") or []
    if len(images) < 100:
        print(f"  ⚠️ {theme}: 图片池只有 {len(images)} 张，建议至少 100 张以降低重复感")

    posts = _load_parts(theme_dir)
    labels = set(manifest.get("labels") or []) or {image["label"] for image in images}
    errors = _validate_posts(theme, posts, labels)
    if errors:
        for error in errors[:40]:
            print(f"  ❌ {error}")
        if len(errors) > 40:
            print(f"  … 另有 {len(errors) - 40} 个错误")
        raise SystemExit(f"❌ {theme}: 草稿校验失败（{len(errors)} 个错误）")

    merged = {
        "theme": theme,
        "topic": manifest["topic"],
        "description": manifest["description"],
        "version": "V2",
        "language": "zh-CN",
        "hashtags": manifest["hashtags"],
        "posts": posts,
    }
    (theme_dir / "draft.json").write_text(
        json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    assigned = _assign_images(posts, images, seed=theme)
    final_posts: list[dict[str, Any]] = []
    max_caption = 0
    lengths: list[int] = []
    for post, post_images in zip(posts, assigned, strict=True):
        caption = compose_html_text(post["text"], post["hashtags"])
        caption_len = telegram_length(caption)
        max_caption = max(max_caption, caption_len)
        if caption_len > MAX_CAPTION:
            raise SystemExit(f"❌ {theme}: 有帖子 caption {caption_len} 字符，超过 {MAX_CAPTION}")
        lengths.append(len(post["text"]))
        final_posts.append(
            {
                "text": post["text"],
                "hashtags": post["hashtags"],
                "images": [
                    {
                        "path": image["file"],
                        "source": "stock",
                        "source_url": image["source_url"],
                        "author": image["author"],
                        "license": image["license"],
                        "license_url": image["license_url"],
                    }
                    for image in post_images
                ],
            }
        )

    payload = {
        "topic": merged["topic"],
        "description": merged["description"],
        "version": "V2",
        "language": "zh-CN",
        "hashtags": merged["hashtags"],
        "posts": final_posts,
    }
    stats = {
        "theme": theme,
        "topic": payload["topic"],
        "posts": len(final_posts),
        "image_slots": sum(len(post["images"]) for post in final_posts),
        "unique_images": len({image["path"] for post in final_posts for image in post["images"]}),
        "min_text": min(lengths),
        "max_text": max(lengths),
        "avg_text": round(sum(lengths) / len(lengths), 1),
        "max_caption": max_caption,
    }
    if check_only:
        return stats
    out_path = theme_dir / f"{theme}.json"
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    clone_dir = root.parent / "clone"
    clone_dir.mkdir(parents=True, exist_ok=True)
    clone_pack = {
        "topic": payload["topic"],
        "description": payload["description"],
        "hashtags": payload["hashtags"],
        "posts": [
            {
                "text": post["text"],
                "hashtags": post["hashtags"],
                "subtopic": post["subtopic"],
            }
            for post in posts
        ],
    }
    (clone_dir / f"{theme}.json").write_text(
        json.dumps(clone_pack, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    stats["out"] = str(out_path)
    return stats


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="打包草稿与 Pexels 图片为可导入 JSON")
    parser.add_argument("--themes", nargs="+", choices=THEME_KEYS, default=list(THEME_KEYS))
    parser.add_argument("--root", type=Path, default=Path("content/v2"))
    parser.add_argument("--check-only", action="store_true", help="只校验并统计，不写最终 JSON")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    failures = 0
    for theme in args.themes:
        try:
            stats = _build_theme(theme, args.root, args.check_only)
        except SystemExit as exc:
            print(exc)
            failures += 1
            continue
        print(
            f"✅ {stats['theme']} / {stats['topic']}：{stats['posts']} 篇，"
            f"{stats['image_slots']} 个图片位，{stats['unique_images']} 张不重复图，"
            f"文案 {stats['min_text']}–{stats['max_text']} 字（均 {stats['avg_text']}），"
            f"最长 caption {stats['max_caption']} 字符"
        )
        if stats.get("out"):
            print(f"   → {stats['out']}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
