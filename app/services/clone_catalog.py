from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

THEME_KEYS = ("car", "tea", "flowers", "clubs", "cosplay", "chess", "crypto", "amusement")


@dataclass(frozen=True, slots=True)
class CatalogPost:
    text: str
    hashtags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CatalogTheme:
    key: str
    title: str
    description: str
    hashtags: tuple[str, ...]
    subtopics: dict[str, tuple[CatalogPost, ...]] = field(default_factory=dict)

    @property
    def post_count(self) -> int:
        return sum(len(posts) for posts in self.subtopics.values())

    def all_posts(self) -> tuple[CatalogPost, ...]:
        return tuple(post for posts in self.subtopics.values() for post in posts)


class ContentCatalog:
    """Load import-ready theme JSON into immutable, in-memory packs."""

    def __init__(self, themes: dict[str, CatalogTheme]) -> None:
        self._themes = themes

    @classmethod
    def load(cls, root: str | Path) -> ContentCatalog:
        root_path = Path(root)
        themes: dict[str, CatalogTheme] = {}
        for key in THEME_KEYS:
            theme_dir = root_path / key
            nested_final = theme_dir / f"{key}.json"
            flat_final = root_path / f"{key}.json"
            final_path = nested_final if nested_final.is_file() else flat_final
            draft_path = theme_dir / "draft.json"
            if not final_path.is_file():
                logger.warning("clone_theme_missing", theme=key, path=str(final_path))
                continue
            try:
                payload = json.loads(final_path.read_text(encoding="utf-8"))
                drafts = (
                    json.loads(draft_path.read_text(encoding="utf-8"))["posts"]
                    if draft_path.is_file()
                    else []
                )
            except (OSError, json.JSONDecodeError, KeyError) as exc:
                logger.warning("clone_theme_unreadable", theme=key, error=str(exc))
                continue

            posts = payload.get("posts") or []
            subtopics: dict[str, list[CatalogPost]] = {}
            for index, post in enumerate(posts):
                draft = drafts[index] if index < len(drafts) else {}
                subtopic = str(
                    draft.get("subtopic") or post.get("subtopic") or "全部"
                )
                text = str(post.get("text") or "").strip()
                if not text:
                    continue
                hashtags = tuple(str(tag).strip() for tag in post.get("hashtags") or [])
                subtopics.setdefault(subtopic, []).append(
                    CatalogPost(text=text, hashtags=hashtags)
                )
            if not subtopics:
                logger.warning("clone_theme_empty", theme=key)
                continue
            themes[key] = CatalogTheme(
                key=key,
                title=str(payload.get("topic") or key),
                description=str(payload.get("description") or ""),
                hashtags=tuple(str(tag) for tag in payload.get("hashtags") or []),
                subtopics={
                    name: tuple(items) for name, items in subtopics.items()
                },
            )
        logger.info("clone_catalog_loaded", themes=len(themes))
        return cls(themes=themes)

    def keys(self) -> list[str]:
        return [key for key in THEME_KEYS if key in self._themes]

    def get(self, key: str) -> CatalogTheme | None:
        return self._themes.get(key)

    def available(self, key: str) -> bool:
        return key in self._themes

    def random_post(
        self,
        theme_key: str,
        subtopic: str | None = None,
        rng: random.Random | None = None,
    ) -> CatalogPost | None:
        theme = self._themes.get(theme_key)
        if theme is None:
            return None
        if subtopic is not None:
            posts = theme.subtopics.get(subtopic, ())
        else:
            posts = theme.all_posts()
        if not posts:
            return None
        return (rng or random).choice(posts)

    def validate_keys(self, keys: list[str]) -> list[str]:
        return [key for key in keys if key in self._themes]

    @staticmethod
    def theme_summary(payload: dict[str, Any]) -> str:
        return str(payload.get("topic") or "")
