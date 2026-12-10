"""Import locally generated theme content from JSON files.

Usage:
    python scripts/import_content.py content/tea.json
    python scripts/import_content.py content/
    python scripts/import_content.py content/ --dry-run

JSON format is documented in docs/CONTENT_IMPORT.md.  Imports are append-only
and idempotent: duplicate text inside the same version is skipped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.session import build_engine, build_session_factory
from app.domain.errors import ValidationError
from app.services.image_storage import ImageStorage
from app.services.importer import (
    ThemeImportSpec,
    import_theme,
    parse_import_payload,
    prepare_theme_import,
    require_global_theme_schema,
)


def expand_paths(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(sorted(path.rglob("*.json")))
        elif path.is_file():
            files.append(path)
        else:
            raise SystemExit(f"路径不存在：{path}")
    return files


def load_specs(files: list[Path]) -> list[tuple[Path, ThemeImportSpec]]:
    specs: list[tuple[Path, ThemeImportSpec]] = []
    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            payloads = parse_import_payload(raw)
            for payload in payloads:
                specs.append((path, prepare_theme_import(payload, path.parent)))
        except (
            OSError,
            json.JSONDecodeError,
            PydanticValidationError,
            ValidationError,
            ValueError,
        ) as exc:
            raise SystemExit(f"校验失败 {path}：{exc}") from exc
    return specs


async def run_import(
    specs: list[tuple[Path, ThemeImportSpec]],
    session_factory: async_sessionmaker[AsyncSession],
    storage: ImageStorage,
) -> int:
    try:
        async with session_factory() as session:
            await require_global_theme_schema(session)
    except RuntimeError as exc:
        print(f"❌ {exc}")
        return 2

    failures = 0
    for path, spec in specs:
        async with session_factory() as session:
            try:
                result = await import_theme(session, storage, spec)
                await session.commit()
            except Exception as exc:  # noqa: BLE001 - report per file and continue
                await session.rollback()
                failures += 1
                print(f"❌ {path}：{exc}")
                continue
        notes = []
        if result.topic_created:
            notes.append("新建主题")
        if result.version_created:
            notes.append("新建版本")
        suffix = f"（{'，'.join(notes)}）" if notes else ""
        print(
            f"✅ {path} [{result.topic}/{result.version}] "
            f"新增 {result.created}，跳过 {result.skipped}，"
            f"新图片 {result.images}{suffix}"
        )
    return 1 if failures else 0


async def main_async(specs: list[tuple[Path, ThemeImportSpec]], database_url: str | None) -> int:
    settings = Settings() if database_url is None else Settings(database_url=database_url)
    engine = build_engine(settings.database_url)
    try:
        return await run_import(
            specs,
            build_session_factory(engine),
            ImageStorage(settings.image_storage_dir),
        )
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="导入本地生成的主题内容 JSON")
    parser.add_argument("paths", nargs="+", help="JSON 文件或包含 JSON 的目录")
    parser.add_argument("--dry-run", action="store_true", help="只校验，不写数据库")
    parser.add_argument("--database-url", help="覆盖 DATABASE_URL")
    args = parser.parse_args()

    files = expand_paths(args.paths)
    if not files:
        raise SystemExit("没有找到 JSON 文件。")
    specs = load_specs(files)

    if args.dry_run:
        for path, spec in specs:
            images = sum(len(post.images) for post in spec.posts)
            print(
                f"🔎 {path} [{spec.payload.topic}/{spec.payload.version}] "
                f"待导入 {len(spec.posts)} 条，图片 {images} 张"
            )
        return 0

    return asyncio.run(main_async(specs, args.database_url))


if __name__ == "__main__":
    raise SystemExit(main())
