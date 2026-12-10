from __future__ import annotations

from pathlib import Path

from app.services.image_storage import ImageStorage

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"0" * 64


async def test_global_image_uses_theme_scope_and_keeps_png_suffix(tmp_path: Path) -> None:
    storage = ImageStorage(tmp_path)
    saved = await storage.save(channel_id=None, version_id=42, data=PNG_BYTES)
    assert saved.storage_key.startswith("images/themes/42/")
    assert saved.storage_key.endswith(".png")
    assert saved.path.is_file()


async def test_channel_image_uses_channel_scope(tmp_path: Path) -> None:
    storage = ImageStorage(tmp_path)
    saved = await storage.save(channel_id=7, version_id=42, data=JPEG_BYTES)
    assert saved.storage_key.startswith("images/7/42/")
    assert saved.storage_key.endswith(".jpg")
    assert saved.path.is_file()
