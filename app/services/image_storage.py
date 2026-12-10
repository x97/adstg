from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SavedImage:
    storage_key: str
    path: Path
    content_hash: str
    size_bytes: int


class ImageStorage:
    """Local image storage for M2.  Production can swap in S3 later."""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir).expanduser().resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    async def save(
        self,
        *,
        channel_id: int | None,
        version_id: int,
        data: bytes,
    ) -> SavedImage:
        if not data:
            raise ValueError("empty image")
        digest = hashlib.sha256(data).hexdigest()
        extension = ".png" if data.startswith(b"\x89PNG\r\n\x1a\n") else ".jpg"
        filename = f"{digest[:16]}-{uuid.uuid4().hex[:8]}{extension}"
        scope = str(channel_id) if channel_id is not None else "themes"
        storage_key = f"images/{scope}/{version_id}/{filename}"
        path = self.base_dir / storage_key
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        return SavedImage(
            storage_key=storage_key,
            path=path,
            content_hash=digest,
            size_bytes=len(data),
        )

    def path_for(self, storage_key: str) -> Path:
        path = (self.base_dir / storage_key).resolve()
        if self.base_dir not in path.parents:
            raise ValueError("storage key escapes base directory")
        return path
