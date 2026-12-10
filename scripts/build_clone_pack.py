"""Build text-only theme packs for clone bots.

Usage:
    python scripts/build_clone_pack.py

Reads content/v2/{theme}/{theme}.json + draft.json and writes
content/clone/{theme}.json.  Clone bots never need images or the database.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.services.clone_catalog import THEME_KEYS


def main() -> int:
    root = Path("content/v2")
    out_dir = Path("content/clone")
    out_dir.mkdir(parents=True, exist_ok=True)
    total = 0
    for key in THEME_KEYS:
        theme_dir = root / key
        final_path = theme_dir / f"{key}.json"
        draft_path = theme_dir / "draft.json"
        if not final_path.is_file():
            print(f"⚠️ 跳过 {key}：缺少 {final_path}")
            continue
        payload = json.loads(final_path.read_text(encoding="utf-8"))
        drafts = (
            json.loads(draft_path.read_text(encoding="utf-8"))["posts"]
            if draft_path.is_file()
            else []
        )
        posts = []
        for index, post in enumerate(payload.get("posts") or []):
            draft = drafts[index] if index < len(drafts) else {}
            posts.append(
                {
                    "text": post["text"],
                    "hashtags": post.get("hashtags") or [],
                    "subtopic": draft.get("subtopic") or "全部",
                }
            )
        pack = {
            "topic": payload["topic"],
            "description": payload.get("description") or "",
            "hashtags": payload.get("hashtags") or [],
            "posts": posts,
        }
        out_path = out_dir / f"{key}.json"
        out_path.write_text(
            json.dumps(pack, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        total += len(posts)
        print(f"✅ {key}: {len(posts)} 条 → {out_path}")
    print(f"完成：{total} 条文字，目录 {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
