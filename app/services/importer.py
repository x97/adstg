from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ImageAsset, PostItem, PostItemImage, Topic, Version
from app.domain.enums import (
    ImageSourceType,
    ImageStatus,
    ItemStatus,
    ReviewMode,
    RiskLevel,
    TopicStatus,
    VersionStatus,
)
from app.domain.errors import ValidationError
from app.services.content import (
    clean_text,
    compose_html_text,
    merge_hashtags,
    text_hash,
    validate_visible_length,
)
from app.services.image_storage import ImageStorage

MAX_POSTS_PER_VERSION = 500
MAX_IMAGE_BYTES = 10 * 1024 * 1024
IMPORT_ADVISORY_LOCK = "autotg:content_import"


def _clean_hashtags(values: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        tag = str(raw).strip()
        if not tag:
            continue
        if "\x00" in tag:
            raise ValueError("hashtag 不能包含 NUL 字符")
        if len(tag) > 64:
            raise ValueError("单个 hashtag 不能超过 64 个字符")
        if tag in seen:
            continue
        seen.add(tag)
        cleaned.append(tag)
    return cleaned


class ImportButton(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    url: str

    @field_validator("label")
    @classmethod
    def _clean_label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("button.label 不能为空")
        if len(value) > 64:
            raise ValueError("button.label 不能超过 64 个字符")
        if "\x00" in value:
            raise ValueError("button.label 不能包含 NUL 字符")
        return value

    @field_validator("url")
    @classmethod
    def _clean_url(cls, value: str) -> str:
        value = value.strip()
        if len(value) > 512:
            raise ValueError("button.url 不能超过 512 个字符")
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("button.url 必须是 http/https URL")
        return value


class ImportImage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    source: str = "stock"
    source_url: str | None = None
    author: str | None = None
    license: str | None = None
    license_url: str | None = None

    @field_validator("path")
    @classmethod
    def _clean_path(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("image.path 不能为空")
        return value

    @field_validator("source")
    @classmethod
    def _clean_source(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in ("ai", "stock", "upload"):
            raise ValueError("image.source 必须是 ai / stock / upload")
        return value

    @field_validator("source_url", "author", "license", "license_url")
    @classmethod
    def _clean_optional_metadata(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("source_url", "license_url")
    @classmethod
    def _validate_metadata_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("图片来源/许可证 URL 必须是 http/https URL")
        if len(value) > 1024:
            raise ValueError("图片来源/许可证 URL 不能超过 1024 个字符")
        return value


class ImportPost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    hashtags: list[str] = Field(default_factory=list)
    button: ImportButton | None = None
    image: str | None = None
    images: list[ImportImage] = Field(default_factory=list)
    image_source: str = "ai"
    image_source_url: str | None = None
    image_author: str | None = None
    image_license: str | None = None
    image_license_url: str | None = None

    @field_validator("text")
    @classmethod
    def _clean_post_text(cls, value: str) -> str:
        value = clean_text(value)
        if not value:
            raise ValueError("text 不能为空")
        if "\x00" in value:
            raise ValueError("text 不能包含 NUL 字符")
        if len(value) > 1024:
            raise ValueError("text 不能超过 1024 个字符（数据库上限）")
        return value

    @field_validator("hashtags")
    @classmethod
    def _clean_post_hashtags(cls, values: list[str]) -> list[str]:
        return _clean_hashtags(values)

    @field_validator("image")
    @classmethod
    def _clean_image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("image_source")
    @classmethod
    def _clean_image_source(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in ("ai", "stock", "upload"):
            raise ValueError("image_source 必须是 ai / stock / upload")
        return value

    @field_validator(
        "image_source_url",
        "image_author",
        "image_license",
        "image_license_url",
    )
    @classmethod
    def _clean_optional_metadata(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("image_source_url", "image_license_url")
    @classmethod
    def _validate_metadata_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("图片来源/许可证 URL 必须是 http/https URL")
        if len(value) > 1024:
            raise ValueError("图片来源/许可证 URL 不能超过 1024 个字符")
        return value

    @model_validator(mode="after")
    def _check_images(self) -> ImportPost:
        if self.image is not None and self.images:
            raise ValueError("image 与 images 不能同时使用")
        if len(self.images) > 10:
            raise ValueError("一个帖子最多 10 张图片（Telegram 相册上限）")
        if len(self.images) > 1 and self.button is not None:
            raise ValueError("多图相册帖子不支持 button")
        paths = [image.path for image in self.images]
        if len(set(paths)) != len(paths):
            raise ValueError("同一个帖子不能重复引用同一张图片")
        return self


class ThemeImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str
    description: str = ""
    version: str = "V1"
    language: str = "zh-CN"
    hashtags: list[str] = Field(default_factory=list)
    posts: list[ImportPost]

    @field_validator("topic")
    @classmethod
    def _clean_topic(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("topic 不能为空")
        if len(value) > 80:
            raise ValueError("topic 不能超过 80 个字符")
        if "\x00" in value:
            raise ValueError("topic 不能包含 NUL 字符")
        return value

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str) -> str:
        value = value.strip()
        if len(value) > 2000:
            raise ValueError("description 不能超过 2000 个字符")
        return value

    @field_validator("version")
    @classmethod
    def _clean_version(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("version 不能为空")
        if len(value) > 64:
            raise ValueError("version 不能超过 64 个字符")
        return value

    @field_validator("language")
    @classmethod
    def _clean_language(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("language 不能为空")
        if len(value) > 16:
            raise ValueError("language 不能超过 16 个字符")
        return value

    @field_validator("hashtags")
    @classmethod
    def _clean_theme_hashtags(cls, values: list[str]) -> list[str]:
        return _clean_hashtags(values)

    @field_validator("posts")
    @classmethod
    def _check_posts(cls, value: list[ImportPost]) -> list[ImportPost]:
        if not 1 <= len(value) <= MAX_POSTS_PER_VERSION:
            raise ValueError(f"posts 数量必须在 1–{MAX_POSTS_PER_VERSION} 之间")
        return value


@dataclass(frozen=True, slots=True)
class ImportImageSpec:
    path: Path
    source: str
    source_url: str | None
    author: str | None
    license: str | None
    license_url: str | None


@dataclass(frozen=True, slots=True)
class ImportPostSpec:
    text: str
    hashtags: tuple[str, ...]
    button: dict[str, str] | None
    images: tuple[ImportImageSpec, ...]

    @property
    def image_path(self) -> Path | None:
        """First image, kept for single-image callers and dry-run counts."""
        return self.images[0].path if self.images else None


@dataclass(frozen=True, slots=True)
class ThemeImportSpec:
    payload: ThemeImport
    posts: tuple[ImportPostSpec, ...]


@dataclass(frozen=True, slots=True)
class ImportResult:
    topic: str
    version: str
    topic_created: bool
    version_created: bool
    created: int
    skipped: int
    images: int


def parse_import_payload(raw: Any) -> list[ThemeImport]:
    if isinstance(raw, list):
        if not raw:
            raise ValueError("JSON 数组不能为空")
        return [ThemeImport.model_validate(item) for item in raw]
    if isinstance(raw, dict):
        return [ThemeImport.model_validate(raw)]
    raise ValueError("JSON 顶层必须是主题对象或主题对象数组")


def _resolve_image_path(raw: str, base_dir: Path) -> Path:
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path.resolve()
    resolved = (base_dir / path).resolve()
    if resolved != base_dir and not resolved.is_relative_to(base_dir):
        raise ValidationError(f"image 路径必须位于 JSON 文件所在目录内：{raw}")
    return resolved


def _looks_like_supported_image(header: bytes) -> bool:
    return header.startswith(b"\xff\xd8\xff") or header.startswith(b"\x89PNG\r\n\x1a\n")


def _validate_image_file(path: Path) -> None:
    if not path.is_file():
        raise ValidationError(f"图片不存在：{path}")
    size = path.stat().st_size
    if size <= 0:
        raise ValidationError(f"图片为空：{path}")
    if size > MAX_IMAGE_BYTES:
        raise ValidationError(f"图片超过 10 MB：{path}")
    with path.open("rb") as handle:
        header = handle.read(16)
    if not _looks_like_supported_image(header):
        raise ValidationError(f"不支持的图片格式（仅 JPEG/PNG）：{path}")


def prepare_theme_import(payload: ThemeImport, base_dir: Path) -> ThemeImportSpec:
    base = base_dir.resolve()
    specs: list[ImportPostSpec] = []
    for post in payload.posts:
        image_specs: list[ImportImageSpec] = []
        if post.image is not None:
            image_path = _resolve_image_path(post.image, base)
            _validate_image_file(image_path)
            image_specs.append(
                ImportImageSpec(
                    path=image_path,
                    source=post.image_source,
                    source_url=post.image_source_url,
                    author=post.image_author,
                    license=post.image_license,
                    license_url=post.image_license_url,
                )
            )
        for image in post.images:
            image_path = _resolve_image_path(image.path, base)
            _validate_image_file(image_path)
            image_specs.append(
                ImportImageSpec(
                    path=image_path,
                    source=image.source,
                    source_url=image.source_url,
                    author=image.author,
                    license=image.license,
                    license_url=image.license_url,
                )
            )
        if len({image.path for image in image_specs}) != len(image_specs):
            raise ValidationError("同一个帖子不能重复使用同一张图片")
        tags = merge_hashtags(payload.hashtags, post.hashtags)
        validate_visible_length(
            compose_html_text(post.text, tags),
            has_photo=bool(image_specs),
        )
        button = post.button.model_dump() if post.button is not None else None
        specs.append(
            ImportPostSpec(
                text=post.text,
                hashtags=tuple(post.hashtags),
                button=button,
                images=tuple(image_specs),
            )
        )
    return ThemeImportSpec(payload=payload, posts=tuple(specs))


async def require_global_theme_schema(session: AsyncSession) -> None:
    nullable = await session.scalar(
        text(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'topics' "
            "AND column_name = 'channel_id'"
        )
    )
    if nullable != "YES":
        raise RuntimeError(
            "数据库尚未迁移：topics.channel_id 仍为 NOT NULL。"
            "请先运行 python scripts/apply_migrations.py"
        )


async def import_theme(
    session: AsyncSession,
    storage: ImageStorage,
    spec: ThemeImportSpec,
) -> ImportResult:
    """Import one theme/version bundle. The caller owns the transaction."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": IMPORT_ADVISORY_LOCK},
    )

    payload = spec.payload
    topic = await session.scalar(
        select(Topic).where(
            Topic.channel_id.is_(None),
            func.lower(Topic.name) == payload.topic.lower(),
        )
    )
    topic_created = False
    default_tags = list(payload.hashtags)
    if topic is None:
        topic = Topic(
            channel_id=None,
            name=payload.topic,
            description=payload.description,
            language=payload.language,
            hashtags=list(default_tags),
            banned_words=[],
            image_source=ImageSourceType.AI,
            image_config={},
            auto_publish=True,
            status=TopicStatus.ACTIVE,
            created_by_user_id=None,
        )
        session.add(topic)
        await session.flush()
        topic_created = True
    else:
        if payload.description:
            topic.description = payload.description
        if payload.hashtags:
            topic.hashtags = list(payload.hashtags)
        else:
            default_tags = list(topic.hashtags or [])
        topic.status = TopicStatus.ACTIVE

    final_hashtags: list[list[str]] = []
    for post_spec in spec.posts:
        tags = merge_hashtags(default_tags, post_spec.hashtags)
        validate_visible_length(
            compose_html_text(post_spec.text, tags),
            has_photo=bool(post_spec.images),
        )
        final_hashtags.append(tags)

    version = await session.scalar(
        select(Version).where(
            Version.topic_id == topic.id,
            Version.name == payload.version,
        )
    )
    version_created = False
    if version is None:
        version = Version(
            topic_id=topic.id,
            name=payload.version,
            target_count=min(MAX_POSTS_PER_VERSION, max(10, len(spec.posts))),
            status=VersionStatus.READY,
            review_mode=ReviewMode.AUTO,
            generation_config={"source": "local_import"},
            created_by_user_id=None,
        )
        session.add(version)
        await session.flush()
        version_created = True
    elif version.status == VersionStatus.ARCHIVED:
        raise ValidationError("目标版本已归档，请使用新的 version 名称")

    existing_hashes = set(
        (
            await session.scalars(
                select(PostItem.content_hash).where(PostItem.version_id == version.id)
            )
        ).all()
    )
    existing_count = int(
        await session.scalar(
            select(func.count(PostItem.id)).where(PostItem.version_id == version.id)
        )
        or 0
    )
    max_seq = int(
        await session.scalar(
            select(func.max(PostItem.seq)).where(PostItem.version_id == version.id)
        )
        or 0
    )

    skipped = 0
    pending: list[tuple[ImportPostSpec, list[str], str]] = []
    seen_in_batch: set[str] = set()
    for post_spec, tags in zip(spec.posts, final_hashtags, strict=True):
        digest = text_hash(post_spec.text)
        if digest in existing_hashes or digest in seen_in_batch:
            skipped += 1
            continue
        seen_in_batch.add(digest)
        pending.append((post_spec, tags, digest))

    if existing_count + len(pending) > MAX_POSTS_PER_VERSION:
        raise ValidationError(f"版本内容不能超过 {MAX_POSTS_PER_VERSION} 条")

    next_seq = max_seq + 1
    created = 0
    images = 0
    now = datetime.now(UTC)
    for post_spec, tags, digest in pending:
        image_asset_ids: list[int] = []
        for image_spec in post_spec.images:
            data = await asyncio.to_thread(image_spec.path.read_bytes)
            image_hash = hashlib.sha256(data).hexdigest()
            asset = await session.scalar(
                select(ImageAsset)
                .where(
                    ImageAsset.version_id == version.id,
                    ImageAsset.content_hash == image_hash,
                )
                .limit(1)
            )
            if asset is None:
                saved = await storage.save(
                    channel_id=None,
                    version_id=version.id,
                    data=data,
                )
                asset = ImageAsset(
                    channel_id=None,
                    version_id=version.id,
                    source_type=ImageSourceType(image_spec.source),
                    status=ImageStatus.READY,
                    source_url=image_spec.source_url,
                    author=image_spec.author,
                    license=image_spec.license or "locally_generated",
                    license_url=image_spec.license_url,
                    fetched_at=now,
                    storage_key=saved.storage_key,
                    thumbnail_key=None,
                    content_hash=saved.content_hash,
                    width=None,
                    height=None,
                    size_bytes=saved.size_bytes,
                    telegram_file_id=None,
                    error=None,
                )
                session.add(asset)
                await session.flush()
                images += 1
            image_asset_ids.append(asset.id)

        if len(set(image_asset_ids)) != len(image_asset_ids):
            raise ValidationError("同一个帖子不能重复使用同一张图片")

        item = PostItem(
            version_id=version.id,
            seq=next_seq,
            text=post_spec.text,
            hashtags=tags,
            button=post_spec.button,
            image_asset_id=image_asset_ids[0] if image_asset_ids else None,
            status=ItemStatus.APPROVED,
            risk_level=RiskLevel.LOW,
            risk_flags=[],
            content_hash=digest,
            approved_at=now,
        )
        session.add(item)
        await session.flush()
        for position, asset_id in enumerate(image_asset_ids, start=1):
            session.add(
                PostItemImage(
                    post_item_id=item.id,
                    image_asset_id=asset_id,
                    position=position,
                )
            )
        next_seq += 1
        created += 1

    await session.flush()
    version.generated_count = int(
        await session.scalar(
            select(func.count(PostItem.id)).where(PostItem.version_id == version.id)
        )
        or 0
    )
    version.approved_count = int(
        await session.scalar(
            select(func.count(PostItem.id)).where(
                PostItem.version_id == version.id,
                PostItem.status == ItemStatus.APPROVED,
            )
        )
        or 0
    )

    return ImportResult(
        topic=topic.name,
        version=version.name,
        topic_created=topic_created,
        version_created=version_created,
        created=created,
        skipped=skipped,
        images=images,
    )
